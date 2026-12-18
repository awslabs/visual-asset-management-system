# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A capability added to a database's `defaultAssetCapabilities` also needs the Tier 1 governing route of its
registry entry, judged on the editor's own roles, exactly like an asset's capability toggle. Driven by
synthetic probe capabilities: probeAlpha is governed (`POST /probe/database/{databaseId}/assets/{assetId}/run`),
probeBeta is not.

Only an id newly added to the default list is probed. Allowing without defaulting, removals, an unchanged
list, a bucket move and an implicit create (default list `[]`) are not. A denial is a generic 403, audited
with the route, and nothing is written.
"""

import json
from unittest.mock import MagicMock

import pytest

from backend.backend.handlers.databases import createDatabase as create_handler
from backend.backend.handlers.databases import databaseService as svc
from backend.tests.handlers.databases.test_databaseService_targeted_update import (  # noqa: F401 - fixtures
    AUTHENTICATED,
    DATABASE_ID,
    FakeDatabaseTable,
    _stored_database,
    allow_all,
    wire,
)
from backend.tests.handlers.databases.test_database_capabilities import (  # noqa: F401 - fixtures
    BUCKET_OK,
    BUCKET_ROWS,
    _model,
    _post,
    create_world,
)
from tests.assetCapabilityProbes import ALPHA, ALPHA_ROUTE, BETA, DELTA, GAMMA, eligibility, install, probe

REGISTRY_ROUTE = {"method": "POST", "pathTemplate": ALPHA_ROUTE}
PROBED_PATH = ALPHA_ROUTE.replace("{databaseId}", DATABASE_ID).replace("{assetId}", "vams:any")
NEW_DB_PATH = ALPHA_ROUTE.replace("{databaseId}", "new-db").replace("{assetId}", "vams:any")


@pytest.fixture
def governed(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    registry = [
        probe(ALPHA, eligibility=eligibility(), governingRoute=REGISTRY_ROUTE),
        probe(BETA, eligibility=eligibility()),
        probe(GAMMA, retired=True, eligibility=eligibility(), governingRoute=REGISTRY_ROUTE),
        probe(DELTA, eligibility=eligibility(), governingRoute=REGISTRY_ROUTE),
    ]
    logger = None
    for fn in (svc.validate_database_capabilities, create_handler.resolve_new_database_capabilities,
               svc.denied_governing_route_for_database):
        logger = install(monkeypatch, registry=registry, available=(ALPHA, BETA), namespace=fn.__globals__)
    return logger


def _holder(enforcer, held_paths):
    """enforceAPIPath allows only the listed paths and records every probe."""
    enforcer.return_value.enforceAPIPath.side_effect = lambda path, method, audit=None: path in held_paths


def _update(wire, allow_all, stored, **fields):  # noqa: F811
    table = FakeDatabaseTable(_stored_database(**stored))
    wire(table, bucket_items=[BUCKET_ROWS[BUCKET_OK]])
    return table, lambda: svc.update_database(DATABASE_ID, dict(fields), AUTHENTICATED, event={"e": 1})


@pytest.mark.unit
class TestUpdate:
    def test_adding_a_governed_default_by_a_non_holder_is_denied_and_writes_nothing(self, wire, allow_all, governed):  # noqa: F811
        _holder(allow_all, set())
        table, run = _update(wire, allow_all, {"allowedAssetCapabilities": [ALPHA]},
                             defaultAssetCapabilities=[ALPHA])
        with pytest.raises(svc.DatabaseAccessDeniedError):
            run()
        assert table.update_item_calls == []
        probe_call = allow_all.return_value.enforceAPIPath.call_args
        assert probe_call.args[:2] == (PROBED_PATH, "POST") and probe_call.args[2] == {"e": 1}

    def test_the_handler_answers_a_generic_403(self, wire, allow_all, governed):  # noqa: F811
        _holder(allow_all, set())
        _update(wire, allow_all, {"allowedAssetCapabilities": [ALPHA]})
        response = svc.update_database_handler({}, {"databaseId": DATABASE_ID},
                                               {"defaultAssetCapabilities": [ALPHA]}, AUTHENTICATED)
        assert response["statusCode"] == 403
        assert "code" not in json.loads(response["body"])
        assert ALPHA not in response["body"]

    def test_the_denial_is_audited_through_the_probe_with_the_route_only(self, wire, allow_all, governed):  # noqa: F811
        _holder(allow_all, set())
        _, run = _update(wire, allow_all, {"allowedAssetCapabilities": [ALPHA]}, defaultAssetCapabilities=[ALPHA])
        with pytest.raises(svc.DatabaseAccessDeniedError):
            run()
        audit_event = allow_all.return_value.enforceAPIPath.call_args.args[2]
        assert audit_event == {"e": 1}  # enforceAPIPath writes the API authorization record for it

    def test_a_holder_adds_the_default(self, wire, allow_all, governed):  # noqa: F811
        _holder(allow_all, {PROBED_PATH})
        table, run = _update(wire, allow_all, {"allowedAssetCapabilities": [ALPHA]},
                             defaultAssetCapabilities=[ALPHA])
        run()
        assert table.updated_attributes == [{"defaultAssetCapabilities": [ALPHA]}]

    def test_an_ungoverned_default_needs_no_route(self, wire, allow_all, governed):  # noqa: F811
        _holder(allow_all, set())
        table, run = _update(wire, allow_all, {"allowedAssetCapabilities": [BETA]},
                             defaultAssetCapabilities=[BETA])
        run()
        allow_all.return_value.enforceAPIPath.assert_not_called()
        assert table.updated_attributes == [{"defaultAssetCapabilities": [BETA]}]

    def test_allowing_without_defaulting_stays_permissive(self, wire, allow_all, governed):  # noqa: F811
        _holder(allow_all, set())
        table, run = _update(wire, allow_all, {}, allowedAssetCapabilities=[ALPHA, BETA])
        run()
        allow_all.return_value.enforceAPIPath.assert_not_called()
        assert table.updated_attributes == [{"allowedAssetCapabilities": [ALPHA, BETA]}]

    def test_an_unchanged_default_list_and_a_removal_are_not_probed(self, wire, allow_all, governed):  # noqa: F811
        _holder(allow_all, set())
        stored = {"allowedAssetCapabilities": [ALPHA, BETA], "defaultAssetCapabilities": [ALPHA, BETA]}
        table, run = _update(wire, allow_all, stored, defaultAssetCapabilities=[ALPHA, BETA],
                             description="after")
        run()
        table, run = _update(wire, allow_all, stored, defaultAssetCapabilities=[BETA])
        run()
        allow_all.return_value.enforceAPIPath.assert_not_called()
        assert table.updated_attributes == [{"defaultAssetCapabilities": [BETA]}]

    def test_only_the_newly_added_id_is_probed(self, wire, allow_all, governed):  # noqa: F811
        _holder(allow_all, set())
        stored = {"allowedAssetCapabilities": [ALPHA, BETA], "defaultAssetCapabilities": [ALPHA]}
        table, run = _update(wire, allow_all, stored, defaultAssetCapabilities=[ALPHA, BETA])
        run()  # BETA is added and ungoverned; ALPHA is stored and not probed again
        allow_all.return_value.enforceAPIPath.assert_not_called()

    def test_a_bucket_move_alone_is_not_probed(self, wire, allow_all, governed):  # noqa: F811
        _holder(allow_all, set())
        stored = {"allowedAssetCapabilities": [ALPHA], "defaultAssetCapabilities": [ALPHA],
                  "defaultBucketId": "cc33dd44-c092-475f-978a-d39e5d5a2657"}
        table, run = _update(wire, allow_all, stored, defaultBucketId=BUCKET_OK)
        run()
        allow_all.return_value.enforceAPIPath.assert_not_called()

    def test_tier_2_and_bucket_answers_come_before_the_probe(self, wire, allow_all, governed):  # noqa: F811
        _holder(allow_all, set())
        allow_all.return_value.enforce.return_value = False
        table, run = _update(wire, allow_all, {}, defaultAssetCapabilities=[ALPHA])
        with pytest.raises(svc.DatabaseAccessDeniedError):
            run()
        allow_all.return_value.enforceAPIPath.assert_not_called()

    def test_an_admin_with_every_route_passes(self, wire, allow_all, governed):  # noqa: F811
        allow_all.return_value.enforceAPIPath.return_value = True
        table, run = _update(wire, allow_all, {"allowedAssetCapabilities": [ALPHA, BETA]},
                             defaultAssetCapabilities=[ALPHA, BETA])
        run()
        assert table.updated_attributes == [{"defaultAssetCapabilities": [ALPHA, BETA]}]


@pytest.mark.unit
class TestAvailabilityAnswersBeforeTheProbe:
    """A caller without the route cannot tell a retired or switched-off id from an unknown one: all three
    answer the generic 400, and the probe is not reached."""

    @pytest.mark.parametrize("capability_id", ["unknownCap", GAMMA, DELTA])
    def test_update_answers_400_not_403(self, wire, allow_all, governed, capability_id):  # noqa: F811
        _holder(allow_all, set())
        table, run = _update(wire, allow_all, {"allowedAssetCapabilities": [capability_id]},
                             defaultAssetCapabilities=[capability_id])
        with pytest.raises(svc.CapabilityNotAvailableError) as caught:
            run()
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE"
        allow_all.return_value.enforceAPIPath.assert_not_called()
        assert table.update_item_calls == []

    def test_update_default_not_allowed_answers_400_before_the_probe(self, wire, allow_all, governed):  # noqa: F811
        _holder(allow_all, set())
        _, run = _update(wire, allow_all, {}, defaultAssetCapabilities=[ALPHA])
        with pytest.raises(svc.CapabilityNotAvailableError) as caught:
            run()
        assert caught.value.error_code == "CAPABILITY_DEFAULT_NOT_ALLOWED"
        allow_all.return_value.enforceAPIPath.assert_not_called()

    @pytest.mark.parametrize("capability_id", ["unknownCap", GAMMA, DELTA])
    def test_create_answers_400_not_403(self, governed, create_world, capability_id):  # noqa: F811
        create_handler.CasbinEnforcer.return_value.enforceAPIPath.side_effect = lambda *a, **k: False
        response = _post({"databaseId": "new-db", "description": "new database", "defaultBucketId": BUCKET_OK,
                          "allowedAssetCapabilities": [capability_id], "defaultAssetCapabilities": [capability_id]})
        assert response["statusCode"] == 400
        assert json.loads(response["body"])["code"] == "CAPABILITY_NOT_AVAILABLE"
        create_handler.CasbinEnforcer.return_value.enforceAPIPath.assert_not_called()
        create_world.put_item.assert_not_called()


@pytest.mark.unit
class TestCreate:
    def _body(self, **extra):
        return {"databaseId": "new-db", "description": "new database", "defaultBucketId": BUCKET_OK, **extra}

    def test_a_named_governed_default_by_a_non_holder_is_a_403_and_writes_nothing(self, governed, create_world):  # noqa: F811
        create_handler.CasbinEnforcer.return_value.enforceAPIPath.side_effect = lambda *a, **k: False
        response = _post(self._body(allowedAssetCapabilities=[ALPHA], defaultAssetCapabilities=[ALPHA]))
        assert response["statusCode"] == 403
        assert ALPHA not in response["body"]
        create_world.put_item.assert_not_called()
        probe_call = create_handler.CasbinEnforcer.return_value.enforceAPIPath.call_args
        assert probe_call.args[:2] == (NEW_DB_PATH, "POST")

    def test_a_holder_creates_with_the_governed_default(self, governed, create_world):  # noqa: F811
        create_handler.CasbinEnforcer.return_value.enforceAPIPath.side_effect = (
            lambda path, method, audit=None: path == NEW_DB_PATH)
        response = _post(self._body(allowedAssetCapabilities=[ALPHA], defaultAssetCapabilities=[ALPHA]))
        assert response["statusCode"] == 200
        assert create_world.put_item.call_args.kwargs["Item"]["defaultAssetCapabilities"] == [ALPHA]

    def test_allowing_a_governed_capability_without_a_default_stays_permissive(self, governed, create_world):  # noqa: F811
        create_handler.CasbinEnforcer.return_value.enforceAPIPath.side_effect = lambda *a, **k: False
        response = _post(self._body(allowedAssetCapabilities=[ALPHA]))
        assert response["statusCode"] == 200
        create_handler.CasbinEnforcer.return_value.enforceAPIPath.assert_not_called()

    def test_an_ungoverned_named_default_needs_no_route(self, governed, create_world):  # noqa: F811
        create_handler.CasbinEnforcer.return_value.enforceAPIPath.side_effect = lambda *a, **k: False
        response = _post(self._body(allowedAssetCapabilities=[BETA], defaultAssetCapabilities=[BETA]))
        assert response["statusCode"] == 200

    def test_an_implicit_create_names_no_default_and_probes_nothing(self, governed, create_world):  # noqa: F811
        create_handler.CasbinEnforcer.return_value.enforceAPIPath.side_effect = lambda *a, **k: False
        assert _post(self._body())["statusCode"] == 200
        create_handler.CasbinEnforcer.return_value.enforceAPIPath.assert_not_called()

    def test_bucket_sync_style_create_database_never_consults_an_enforcer(self, governed, create_world):  # noqa: F811
        """bucket sync and SYSTEM_USER call create_database() directly with a model that names no list; the
        probe lives in the handler, so no enforcer is built or asked, whatever the roles are."""
        create_handler.CasbinEnforcer.reset_mock()
        create_handler.create_database(_model())
        create_handler.CasbinEnforcer.assert_not_called()
        assert create_world.put_item.call_args.kwargs["Item"]["defaultAssetCapabilities"] == []

    def test_the_bucket_answer_comes_before_the_probe(self, governed, create_world):  # noqa: F811
        create_handler.CasbinEnforcer.return_value.enforceAPIPath.side_effect = lambda *a, **k: False
        create_handler.CasbinEnforcer.return_value.enforce.side_effect = (
            lambda obj, action: obj.get("object__type") != "bucket")
        response = _post(self._body(allowedAssetCapabilities=[ALPHA], defaultAssetCapabilities=[ALPHA]))
        assert response["statusCode"] == 400
        create_handler.CasbinEnforcer.return_value.enforceAPIPath.assert_not_called()


@pytest.mark.unit
def test_the_probe_segment_is_the_one_the_route_listing_uses():
    """The /auth/routes listing imports the constant from the module the database probe shares."""
    from pathlib import Path
    from common.apiRouteTypes import API_ROUTE_PROBE_SEGMENT
    routes_source = (Path(__file__).resolve().parents[3] / "backend" / "handlers" / "auth" / "routes.py").read_text()
    assert "from common.apiRouteTypes import API_ROUTE_PROBE_SEGMENT" in routes_source
    assert API_ROUTE_PROBE_SEGMENT == "vams:any"
