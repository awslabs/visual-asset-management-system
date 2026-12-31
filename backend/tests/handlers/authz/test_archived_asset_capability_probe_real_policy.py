# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The governing-route probe of a capability edit on an ARCHIVED asset, run against a REAL Casbin policy.

An archived asset is stored under the partition key `<databaseId>#deleted`, and the asset update handler passes that
stored id on. The probe must be rendered with the database the asset belongs to, so a route deny written on the live
database id applies to the archived asset exactly as it does to a live one.
"""

import pytest

from backend.tests.handlers.authz.test_bucket_object_type import _constraint, build_enforcer  # noqa: F401
from tests.assetCapabilityProbes import ALPHA, ALPHA_ROUTE, BETA, eligibility, install, probe
import backend.backend.common.assetCapabilities as caps_module  # noqa: F401  (loaded for the namespace)

DB = "db-a"
BASE = f"/probe/database/{DB}/"


def _api(name, operator, value, permission_type="allow"):
    constraint = _constraint(name, [{"field": "route__path", "operator": operator, "value": value}],
                             ["POST"], object_type="api")
    for entry in constraint["groupPermissions"]:
        entry["permissionType"] = permission_type
    return constraint


@pytest.fixture
def probe_registry(monkeypatch):
    import sys
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    registry = [probe(ALPHA, eligibility=eligibility(), governingRoute={"method": "POST", "pathTemplate": ALPHA_ROUTE}),
                probe(BETA, eligibility=eligibility())]
    namespace = vars(sys.modules["common.assetCapabilities"])
    install(monkeypatch, registry=registry, available=(ALPHA, BETA), namespace=namespace)
    return sys.modules["common.assetCapabilities"]


def _policy(build_enforcer):
    return build_enforcer({"custom": [_api("broad", "starts_with", "/probe/"),
                                      _api("deny-db", "starts_with", BASE, permission_type="deny")]})


@pytest.mark.unit
class TestArchivedAssetProbeUsesTheLiveDatabaseId:
    def test_control_a_live_asset_is_refused_by_the_database_deny(self, build_enforcer, probe_registry):
        assert probe_registry.denied_governing_route(_policy(build_enforcer), [ALPHA], DB, "a1") == ALPHA

    def test_an_archived_asset_is_refused_by_the_same_deny(self, build_enforcer, probe_registry):
        assert probe_registry.denied_governing_route(_policy(build_enforcer), [ALPHA], f"{DB}#deleted", "a1") == ALPHA

    def test_a_repeated_suffix_is_decided_on_the_same_database(self, build_enforcer, probe_registry):
        assert probe_registry.denied_governing_route(
            _policy(build_enforcer), [ALPHA], f"{DB}#deleted#deleted", "a1") == ALPHA

    def test_the_rendered_route_never_carries_the_suffix(self, probe_registry):
        method, path = probe_registry.render_governing_route(ALPHA, f"{DB}#deleted", "a1")
        assert "#deleted" not in path and f"/database/{DB}/" in path

    def test_an_allow_on_the_live_database_still_passes_for_an_archived_asset(self, build_enforcer, probe_registry):
        enforcer = build_enforcer({"custom": [_api("prefix", "starts_with", BASE)]})
        assert probe_registry.denied_governing_route(enforcer, [ALPHA], f"{DB}#deleted", "a1") is None
