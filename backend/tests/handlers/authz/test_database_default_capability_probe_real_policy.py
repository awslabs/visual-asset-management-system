# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The `vams:any` placeholder probe of a database's default capability, run against a REAL Casbin policy.

A governed capability's route template (`POST /probe/database/{databaseId}/assets/{assetId}/run`) is probed
with the real database id and the placeholder asset segment, because a default applies to every new asset:

* a role allowed the route by a prefix passes;
* a role allowed it for one concrete asset only is refused (it may not switch the capability on for all);
* a deny on one concrete asset id says nothing about new assets, so the probe passes;
* the seeded admin passes;
* the residual, pinned here: an allow `starts_with` a prefix of the placeholder (`.../assets/va`) matches it.
"""

import pytest

from backend.tests.handlers.authz.test_bucket_object_type import _constraint, build_enforcer  # noqa: F401
from tests.assetCapabilityProbes import ALPHA, ALPHA_ROUTE, BETA, eligibility, install, probe
from tests.handlers.authz import shipped_constraints
import backend.backend.common.assetCapabilities as caps_module  # noqa: F401  (loaded for the namespace)

DB = "db-a"
ROUTE = ALPHA_ROUTE.replace("{databaseId}", DB)  # still holds {assetId}
BASE = f"/probe/database/{DB}/assets/"


def _api(name, operator, value, permission="POST", permission_type="allow"):
    constraint = _constraint(name, [{"field": "route__path", "operator": operator, "value": value}],
                             [permission], object_type="api")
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


def _denied(module, enforcer, ids=(ALPHA,)):
    return module.denied_governing_route_for_database(enforcer, list(ids), DB)


@pytest.mark.unit
class TestPlaceholderAgainstRealPolicy:
    def test_a_prefix_allow_passes(self, build_enforcer, probe_registry):
        enforcer = build_enforcer({"custom": [_api("prefix", "starts_with", BASE)]})
        assert _denied(probe_registry, enforcer) is None
        # Control: the same role is refused on another database's route.
        assert enforcer.enforceAPIPath("/probe/database/other/assets/a1/run", "POST") is False

    def test_a_broad_prefix_allow_passes(self, build_enforcer, probe_registry):
        enforcer = build_enforcer({"custom": [_api("broad", "starts_with", "/probe/")]})
        assert _denied(probe_registry, enforcer) is None

    def test_a_role_allowed_for_one_concrete_asset_only_is_refused(self, build_enforcer, probe_registry):
        enforcer = build_enforcer({"custom": [_api("one-asset", "equals", f"{BASE}a1/run")]})
        # Control: the role does hold the route for that one asset.
        assert enforcer.enforceAPIPath(f"{BASE}a1/run", "POST") is True
        assert _denied(probe_registry, enforcer) == ALPHA

    def test_a_role_with_no_api_constraint_is_refused(self, build_enforcer, probe_registry):
        enforcer = build_enforcer({"custom": [_constraint(
            "db", [{"field": "databaseId", "operator": "contains", "value": ".*"}], ["POST"],
            object_type="database")]})
        assert _denied(probe_registry, enforcer) == ALPHA

    def test_a_wrong_method_is_refused(self, build_enforcer, probe_registry):
        enforcer = build_enforcer({"custom": [_api("get-only", "starts_with", BASE, permission="GET")]})
        assert _denied(probe_registry, enforcer) == ALPHA

    def test_a_deny_on_one_concrete_asset_does_not_refuse_the_probe(self, build_enforcer, probe_registry):
        enforcer = build_enforcer({"custom": [
            _api("prefix", "starts_with", BASE),
            _api("deny-one", "equals", f"{BASE}a1/run", permission_type="deny")]})
        assert enforcer.enforceAPIPath(f"{BASE}a1/run", "POST") is False  # control: the deny works
        assert _denied(probe_registry, enforcer) is None

    def test_the_seeded_admin_passes(self, build_enforcer, probe_registry):
        enforcer = build_enforcer({"admin": shipped_constraints.seeded_constraints("admin")})
        assert _denied(probe_registry, enforcer) is None

    def test_residual_a_prefix_of_the_placeholder_matches_it(self, build_enforcer, probe_registry):
        """Pinned, not endorsed: an allow `starts_with` a prefix that is itself a prefix of `vams:any` also
        matches the probe, although the role holds the route only for ids that begin with that prefix."""
        enforcer = build_enforcer({"custom": [_api("prefix-of-token", "starts_with", f"{BASE}va")]})
        assert enforcer.enforceAPIPath(f"{BASE}vb/run", "POST") is False  # control: not a blanket allow
        assert _denied(probe_registry, enforcer) is None

    def test_an_ungoverned_capability_is_never_probed(self, build_enforcer, probe_registry):
        enforcer = build_enforcer({"custom": [_constraint(
            "db", [{"field": "databaseId", "operator": "contains", "value": ".*"}], ["POST"],
            object_type="database")]})
        assert _denied(probe_registry, enforcer, ids=(BETA,)) is None
