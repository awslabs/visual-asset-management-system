# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Role validation on the permission-template import path must not report "cannot check" as "exists".

A template import names one role and every constraint it writes is bound to it. Since #432 the
import is refused with 400 when that role is absent, and fails with 500 when the lookup cannot be
completed. A check that answers True when the roles lookup is throttled, denied, or unavailable
would write role-bound (possibly DENY) constraints for a role nobody confirmed.

Two ways the answer could be manufactured rather than looked up: the lookup raising, and the roles
table not being resolvable at all. The second is unreachable in production because module load now
fails when the table name cannot resolve; it is asserted anyway so the fail-open is not
reintroduced as a defensive guard.
"""

import importlib.util
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.handlers.auth import authConstraintsTemplateService as svc  # noqa: E402

_MODULE_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "..",
    "backend", "handlers", "auth", "authConstraintsTemplateService.py")


def _roles_table_returning(item=None):
    table = MagicMock()
    table.get_item.return_value = {'Item': item} if item is not None else {}
    return table


def _exploding_roles_table():
    table = MagicMock()
    table.get_item.side_effect = Exception("ProvisionedThroughputExceeded")
    return table


def _load_module_with(get_table_name):
    """Execute the module from its own file with a substitute name resolver.

    Returns the loaded module; propagates whatever module load raises. The authz/auth
    packages are stubbed because the root conftest replaces them with mocks that do not
    carry the symbols this module imports by name.
    """
    resource_names = sys.modules['common.resourceNames']
    stub_names = ("handlers.authz", "handlers.auth")
    saved = {name: sys.modules.get(name) for name in stub_names}

    authz_stub = types.ModuleType("handlers.authz")
    authz_stub.CasbinEnforcer = MagicMock()
    sys.modules["handlers.authz"] = authz_stub

    auth_stub = types.ModuleType("handlers.auth")
    auth_stub.request_to_claims = MagicMock(return_value={"tokens": ["tester"]})
    sys.modules["handlers.auth"] = auth_stub

    spec = importlib.util.spec_from_file_location(
        "authConstraintsTemplateService_load_probe", os.path.abspath(_MODULE_PATH))
    module = importlib.util.module_from_spec(spec)
    try:
        with patch.object(resource_names, 'get_table_name', get_table_name), \
                patch("boto3.resource", return_value=MagicMock()), \
                patch("boto3.client", return_value=MagicMock()):
            spec.loader.exec_module(module)
    finally:
        for name, mod in saved.items():
            if mod is not None:
                sys.modules[name] = mod
            else:
                sys.modules.pop(name, None)
    return module


@pytest.mark.unit
class TestRoleLookupIsThreeState:
    """The lookup answers present, absent, or raises. "Cannot check" is never "exists" or "absent"."""

    def test_an_existing_role_is_reported_present(self, monkeypatch):
        """POSITIVE CONTROL: the tests below are satisfied by a lookup that never answers True."""
        monkeypatch.setattr(svc, 'roles_table', _roles_table_returning({'roleName': 'r1'}))

        assert svc.lookup_role_exists('r1') is True

    def test_an_absent_role_is_reported_missing(self, monkeypatch):
        monkeypatch.setattr(svc, 'roles_table', _roles_table_returning(None))

        assert svc.lookup_role_exists('ghost-role') is False

    def test_a_failed_lookup_raises(self, monkeypatch):
        table = _exploding_roles_table()
        monkeypatch.setattr(svc, 'roles_table', table)

        with pytest.raises(svc.RoleLookupError):
            svc.lookup_role_exists('r1')
        table.get_item.assert_any_call(Key={'roleName': 'r1'})

    def test_an_unresolvable_roles_table_raises(self, monkeypatch):
        monkeypatch.setattr(svc, 'roles_table', None)

        with pytest.raises(svc.RoleLookupError):
            svc.lookup_role_exists('r1')


def _template(role='ghost-role', n=2):
    return {'variableValues': {'ROLE_NAME': role},
            'constraints': [{'name': f'c{i}', 'description': 'd', 'objectType': 'asset',
                             'criteriaAnd': [{'field': 'databaseId', 'operator': 'equals', 'value': 'db1'}],
                             'criteriaOr': [],
                             'groupPermissions': [{'action': 'GET', 'type': 'allow'}]}
                            for i in range(n)],
            'template': {'name': 'probe'}}


@pytest.mark.unit
class TestTheImporterRefusesAMissingRole:
    """Issue #432: a template naming a role that does not exist is refused before any write."""

    @staticmethod
    def _wire(roles_table, monkeypatch):
        monkeypatch.setattr(svc, 'roles_table', roles_table)
        constraints = MagicMock()
        monkeypatch.setattr(svc, 'constraints_table', constraints)
        return constraints

    def test_a_missing_role_is_refused_and_nothing_is_written(self, monkeypatch):
        constraints = self._wire(_roles_table_returning(None), monkeypatch)

        with pytest.raises(svc.TemplateRoleNotFound) as exc:
            svc.import_template_constraints(_template(), {"tokens": ["u1"]})

        assert 'ghost-role' in str(exc.value)
        constraints.batch_writer.assert_not_called()
        constraints.put_item.assert_not_called()

    def test_the_refusal_names_no_other_role(self, monkeypatch):
        table = _roles_table_returning(None)
        self._wire(table, monkeypatch)

        with pytest.raises(svc.TemplateRoleNotFound):
            svc.import_template_constraints(_template(), {"tokens": ["u1"]})

        # a single keyed read: no scan or listing that could surface other roles
        table.scan.assert_not_called()
        table.query.assert_not_called()

    def test_a_failed_lookup_is_not_a_success_and_writes_nothing(self, monkeypatch):
        constraints = self._wire(_exploding_roles_table(), monkeypatch)

        with pytest.raises(svc.RoleLookupError):
            svc.import_template_constraints(_template(), {"tokens": ["u1"]})

        constraints.batch_writer.assert_not_called()

    def test_an_existing_role_imports_every_constraint(self, monkeypatch):
        """POSITIVE CONTROL: the refusal is conditional on the role, not unconditional."""
        constraints = self._wire(_roles_table_returning({'roleName': 'real'}), monkeypatch)

        response = svc.import_template_constraints(_template('real', n=2), {"tokens": ["u1"]})

        assert response.success is True
        assert response.constraintsCreated == 2
        assert constraints.batch_writer.call_count == 2


@pytest.mark.unit
class TestTheHandlerMapsTheRefusal:
    """Through lambda_handler: 400 for an absent role, 500 for an unknown one, no write either way."""

    @staticmethod
    def _event(role):
        import json as _json
        return {'requestContext': {'http': {'path': '/auth/constraintsTemplate/import', 'method': 'POST'},
                                   'requestId': 'r', 'authorizer': {}},
                'body': _json.dumps(_template(role)), 'headers': {}}

    def _call(self, roles_table, monkeypatch):
        constraints = MagicMock()
        monkeypatch.setattr(svc, 'roles_table', roles_table)
        monkeypatch.setattr(svc, 'constraints_table', constraints)
        monkeypatch.setattr(svc, 'request_to_claims', lambda e: {"tokens": ["u1"]})
        enforcer = MagicMock()
        enforcer.return_value.enforceAPI.return_value = True
        monkeypatch.setattr(svc, 'CasbinEnforcer', enforcer)
        return svc.lambda_handler(self._event('ghost-role'), MagicMock()), constraints

    def test_missing_role_is_400_with_the_role_in_the_message(self, monkeypatch):
        resp, constraints = self._call(_roles_table_returning(None), monkeypatch)

        assert resp['statusCode'] == 400
        assert 'ghost-role' in resp['body']
        constraints.batch_writer.assert_not_called()

    def test_failed_lookup_is_500(self, monkeypatch):
        resp, constraints = self._call(_exploding_roles_table(), monkeypatch)

        assert resp['statusCode'] == 500
        assert 'ProvisionedThroughput' not in resp['body']
        constraints.batch_writer.assert_not_called()

    def test_existing_role_is_200(self, monkeypatch):
        resp, constraints = self._call(_roles_table_returning({'roleName': 'ghost-role'}), monkeypatch)

        assert resp['statusCode'] == 200
        assert constraints.batch_writer.call_count == 2


@pytest.mark.unit
class TestModuleLoadDoesNotDegradeToAnUnusableTable:
    """A name that cannot resolve must fail the cold start, not leave a None table behind for the
    role check to interpret as "skip validation"."""

    def test_load_raises_when_the_roles_table_name_cannot_resolve(self):
        asked = []

        def resolver(key):
            param_key = getattr(key, 'param_key', key)
            asked.append(param_key)
            if param_key == svc.ResourceKeys.ROLES_STORAGE_TABLE.param_key:
                raise Exception("SSM parameter not found")
            return "resolved-table"

        with pytest.raises(Exception):
            _load_module_with(resolver)

        # Without this the assertion above is satisfied by a load that failed for some other
        # reason, or by a resolver that was never consulted.
        assert svc.ResourceKeys.ROLES_STORAGE_TABLE.param_key in asked, asked

    def test_load_succeeds_when_both_names_resolve(self):
        """POSITIVE CONTROL: the raise above is the name resolution, not an unrelated import
        failure in the probe loader."""
        module = _load_module_with(lambda key: "resolved-table")

        assert module.roles_table is not None
        assert module.constraints_table is not None
