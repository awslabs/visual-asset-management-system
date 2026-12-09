# Adversarial properties for CasbinEnforcer.classify (reviewer patch). Skipped where hypothesis is not
# installed; it joins the backend dev group with P2a.
import pytest

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import HealthCheck, given, settings, strategies as st  # noqa: E402

import backend.backend.handlers.authz as authz_module
from backend.tests.handlers.authz.search_authz_harness import CLAIMS, ROLE, OTHER_ROLE, USER_ID, constraint, crit, policies

DBS = ("db1", "db-2", "DB1", " db1", "db1\n", "d.b")
SCALAR = st.sampled_from(["db1", "db", ".*", "db1.*", "d.b", "db-2", "[a-z]+", "1", "(x", "a|b", "red", "[", "",
                          "\\.", "(?i)db1", "db1\\Z", "^db1$", "#deleted", "None", " db1"])
VALUE = st.one_of(SCALAR, st.lists(SCALAR, max_size=3))   # list values, including []
FIELDS = ("databaseId", "assetName", "assetType", "tags", "bogusField", "")
OPS = sorted(authz_module._RULE_OPERATORS) + ["not_an_operator"]
CRIT = st.builds(crit, st.sampled_from(FIELDS), st.sampled_from(OPS), VALUE)
GROUP = st.sampled_from([ROLE, OTHER_ROLE, None])
CONSTRAINT = st.builds(
    lambda i, a, o, e, g: constraint(f"c{i}", a, o, effect=e, group=g, users=(USER_ID,) if g is None else ()),
    st.integers(0, 99), st.lists(CRIT, max_size=3), st.lists(CRIT, max_size=2),
    st.sampled_from(["allow", "deny"]), GROUP)
ASSET = st.fixed_dictionaries({
    "assetName": st.sampled_from(["a", "db1", "red", "x\ny", "", None]),
    "assetType": st.sampled_from([".glb", ".csv", "", None]),
    "tags": st.one_of(st.none(), st.just(""), st.lists(st.sampled_from(["red", "blue", ""]), max_size=2)),
})


@pytest.mark.unit
@settings(max_examples=1500, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(constraints=st.lists(CONSTRAINT, max_size=5), assets=st.lists(ASSET, min_size=1, max_size=6),
       roles=st.sampled_from([(ROLE,), (ROLE, OTHER_ROLE)]))
def test_no_input_yields_full_when_an_asset_is_denied(constraints, assets, roles):
    with policies(constraints, roles):
        enforcer = authz_module.CasbinEnforcer(CLAIMS)
        classes = enforcer.classify("asset", "GET", list(DBS))
        for database_id in DBS:
            for asset in assets:
                try:
                    allowed = enforcer.enforce({"object__type": "asset", "databaseId": database_id, **asset}, "GET")
                except Exception:
                    allowed = False
                if classes[database_id] == "FULL":
                    assert allowed, (constraints, database_id, asset)
                    try:
                        archived_allowed = enforcer.enforce(
                            {"object__type": "asset", "databaseId": database_id + "#deleted", **asset}, "GET")
                    except Exception:
                        archived_allowed = False
                    assert archived_allowed, (constraints, database_id, asset)
                if classes[database_id] == "NONE":
                    assert not allowed, (constraints, database_id, asset)


@pytest.mark.unit
def test_archived_assets_are_not_covered_by_full_xfail():
    c = constraint("c", [crit("databaseId", "equals", "db1")])
    with policies([c], (ROLE,)):
        e = authz_module.CasbinEnforcer(CLAIMS)
        archived_allowed = e.enforce({"object__type": "asset", "databaseId": "db1#deleted"}, "GET")
        assert e.classify("asset", "GET", ["db1"])["db1"] != "FULL" or archived_allowed


@pytest.mark.unit
def test_archived_assets_are_not_covered_by_full():
    """Archived assets are enforced on '<db>#deleted' (searchAuthzFilter module docstring). FULL for db1 on
    'databaseId equals db1' is therefore not 'every asset of db1'. FULL needs the stored form allowed too, so this is PARTIAL (H1)."""
    c = constraint("c", [crit("databaseId", "equals", "db1")])
    with policies([c], (ROLE,)):
        e = authz_module.CasbinEnforcer(CLAIMS)
        assert e.classify("asset", "GET", ["db1"]) == {"db1": "PARTIAL"}
        assert e.enforce({"object__type": "asset", "databaseId": "db1", "assetName": "a"}, "GET")
        assert not e.enforce({"object__type": "asset", "databaseId": "db1#deleted", "assetName": "a"}, "GET")


@pytest.mark.unit
def test_an_archived_id_passed_to_classify_is_not_called_full_when_enforce_denies():
    """enforce() on '<db>#deleted' first requires the live form '<db>', so classify of such an id must not
    be decided on the stored form alone. """
    c = constraint("c", [], [crit("databaseId", "does_not_contain", "db1\\Z")])
    with policies([c], (ROLE,)):
        e = authz_module.CasbinEnforcer(CLAIMS)
        denied = not e.enforce({"object__type": "asset", "databaseId": "db1#deleted", "assetName": "a"}, "GET")
        assert denied and e.classify("asset", "GET", ["db1#deleted"])["db1#deleted"] != "FULL"
