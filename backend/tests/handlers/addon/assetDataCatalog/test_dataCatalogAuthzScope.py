# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Query scope and authorization: the scope each caller gets, the per-page filter and
the stored-scope re-check, against moto tables for the asset rows, the catalog state and the compliance state, a
fake enforcer that counts ``enforce`` calls, and the real ``CompileScope`` and compiler."""

import hashlib
import importlib.util
import os
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogAuthzScope as scope
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as cq
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import asset_key, db_key

from .dataCatalogDslStrategies import FI, make_request

pytestmark = pytest.mark.unit

REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
CAP = "dataCatalogued"
D = "d1"
CLAIMS = {"tokens": ["u1"], "roles": ["r"], "username": "u1"}


def _real_dynamodb_module():
    path = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "backend", "common", "dynamodb.py")
    spec = importlib.util.spec_from_file_location("p7a_real_common_dynamodb", os.path.abspath(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_REAL_ASSET_AUTHORIZATION_OBJECT = _real_dynamodb_module().asset_authorization_object


class FakeEnforcer:
    """Counts ``enforce`` calls, denies the asset ids it is given and answers ``policy_unavailable``."""

    def __init__(self, denied=(), lines=None, unavailable=False, deny_when=None):
        self.denied = set(denied)
        self.lines = lines
        self.unavailable = unavailable
        self.deny_when = deny_when
        self.calls = []
        self.unavailable_calls = 0

    def effective_object_policies(self, object_type, action):
        assert (object_type, action) == ("asset", "GET")
        return self.lines

    def enforce(self, obj, act):
        self.calls.append((obj, act))
        if obj.get("assetId") in self.denied:
            return False
        if self.deny_when is not None and self.deny_when(obj):
            return False
        return True

    def policy_unavailable(self):
        self.unavailable_calls += 1
        return self.unavailable


def _tables():
    ddb = boto3.resource("dynamodb", region_name=REGION)
    assets = ddb.create_table(
        TableName="t-assets", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"}, {"AttributeName": "assetId", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "databaseId", "AttributeType": "S"},
                              {"AttributeName": "assetId", "AttributeType": "S"}])
    catalog = ddb.create_table(
        TableName="t-catalog", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "databaseId:assetId", "KeyType": "HASH"},
                   {"AttributeName": "recordKey", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "databaseId:assetId", "AttributeType": "S"},
                              {"AttributeName": "recordKey", "AttributeType": "S"},
                              {"AttributeName": "catalogedDatabaseId", "AttributeType": "S"},
                              {"AttributeName": "assetId", "AttributeType": "S"}],
        GlobalSecondaryIndexes=[{"IndexName": "CatalogedAssetsByDatabaseGSI",
                                 "KeySchema": [{"AttributeName": "catalogedDatabaseId", "KeyType": "HASH"},
                                               {"AttributeName": "assetId", "KeyType": "RANGE"}],
                                 "Projection": {"ProjectionType": "ALL"}}])
    compliance = ddb.create_table(
        TableName="t-compliance", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"}, {"AttributeName": "assetId", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "databaseId", "AttributeType": "S"},
                              {"AttributeName": "assetId", "AttributeType": "S"},
                              {"AttributeName": "complianceState", "AttributeType": "S"}],
        GlobalSecondaryIndexes=[{"IndexName": "ComplianceStateIndex",
                                 "KeySchema": [{"AttributeName": "complianceState", "KeyType": "HASH"},
                                               {"AttributeName": "databaseId", "KeyType": "RANGE"}],
                                 "Projection": {"ProjectionType": "ALL"}}])
    return ddb, assets, catalog, compliance


class World:
    def __init__(self, ddb, assets, catalog, compliance):
        self.ddb, self.assets, self.catalog, self.compliance = ddb, assets, catalog, compliance

    def asset(self, asset_id, database_id=D, caps=(CAP,), status=None, catalogued=True, **fields):
        row = {"databaseId": database_id, "assetId": asset_id, "assetCapabilities": list(caps), "isDistributable": True,
               **fields}
        if status:
            row["status"] = status
        self.assets.put_item(Item=row)
        if catalogued:
            self.catalog_row(asset_id, database_id)
        return row

    def catalog_row(self, asset_id, database_id=D):
        self.catalog.put_item(Item={"databaseId:assetId": f"{database_id}:{asset_id}", "recordKey": "ASSET",
                                    "catalogedDatabaseId": database_id, "assetId": asset_id})

    def archive(self, asset_id, database_id=D):
        """What archive does: the row moves to the ``<databaseId>#deleted`` partition."""
        row = self.assets.get_item(Key={"databaseId": database_id, "assetId": asset_id})["Item"]
        self.assets.delete_item(Key={"databaseId": database_id, "assetId": asset_id})
        self.assets.put_item(Item={**row, "databaseId": database_id + "#deleted"})

    def quarantine(self, asset_id, database_id=D, state="quarantined", exception=False):
        item = {"databaseId": database_id, "assetId": asset_id, "complianceState": state}
        if exception:
            item["exceptionGranted"] = True
        self.compliance.put_item(Item=item)

    def build(self, enforcer, mode="rows", max_assets=5000, **kwargs):
        return scope.build_database_scope(
            CLAIMS, kwargs.pop("database_id", D), mode, max_assets=max_assets, catalog_table=self.catalog,
            asset_table_name="t-assets", dynamodb=self.ddb, enforcer=enforcer, **kwargs)

    def page(self, ids, scope_class, enforcer, database_id=D):
        """``scope_class`` is the caller's CURRENT class (FULL or PARTIAL); any other value is a STORED class that
        can only tighten a current FULL."""
        known = scope_class in ("FULL", "PARTIAL")
        self.classes["value"] = scope_class if known else "FULL"
        return scope.filter_page_assets(database_id, ids, CLAIMS, asset_table_name="t-assets", dynamodb=self.ddb,
                                        enforcer=enforcer, stored_scope_class=None if known else scope_class)


@pytest.fixture(autouse=True)
def _real_authorization_object(monkeypatch):
    # tests/conftest.py replaces common.dynamodb with a mock; the pure function is the real one here.
    monkeypatch.setattr(scope, "asset_authorization_object", _REAL_ASSET_AUTHORIZATION_OBJECT)


@pytest.fixture
def world(monkeypatch):
    with mock_aws():
        ddb, assets, catalog, compliance = _tables()
        monkeypatch.setattr(scope.DatabaseAccessManager, "get_accessible_database",
                            staticmethod(lambda database_id, claims: database_id))
        classes = {"value": scope.SCOPE_FULL}
        monkeypatch.setattr(scope, "classify_database_asset_access",
                            lambda enforcer, ids, act="GET": {i: classes["value"] for i in ids})
        monkeypatch.setenv(scope.QUARANTINE_SETTING_ENV, "false")
        monkeypatch.setattr(scope.quarantineGuard, "compliance_asset_state_table_name", "t-compliance")
        monkeypatch.setattr(scope.quarantineGuard, "dynamodb", ddb)
        w = World(ddb, assets, catalog, compliance)
        w.classes = classes
        yield w


def _keys(database_id, *asset_ids):
    return tuple(sorted(asset_key(database_id, a) for a in asset_ids))


# ---- single asset -------------------------------------------------------------------------------------------

def test_asset_scope_has_both_keys_and_digest():
    result = scope.build_asset_scope(D, "a1", generation=3)
    assert result.scope.kind == "asset"
    assert (result.scope.db_key, result.scope.asset_key) == (db_key(D), asset_key(D, "a1"))
    assert result.scope.generation == 3 and result.scope_class == "asset" and result.asset_count == 1
    assert result.scope_digest == scope.scope_digest(result.scope)
    assert len(result.scope_digest) == 64


def test_authorize_asset_denies_without_tokens():
    enforcer = FakeEnforcer()
    for claims in ({"tokens": []}, {}, None):
        assert scope.authorize_asset({"databaseId": D, "assetId": "a1"}, D, "a1", "GET", claims, enforcer=enforcer) is False
    assert enforcer.calls == []


@pytest.mark.parametrize("verdict", [True, False])
def test_authorize_asset_returns_the_enforce_verdict(world, verdict):
    enforcer = FakeEnforcer(denied=[] if verdict else ["a1"])
    row = world.asset("a1")
    assert scope.authorize_asset(row, D, "a1", "GET", CLAIMS, enforcer=enforcer) is verdict
    assert enforcer.calls[0][0]["object__type"] == "asset" and enforcer.calls[0][1] == "GET"


def test_authorize_asset_uses_stand_in_for_missing_row():
    enforcer = FakeEnforcer()
    scope.authorize_asset(None, D, "a1", "GET", CLAIMS, enforcer=enforcer)
    assert enforcer.calls[0][0] == {"databaseId": D, "assetId": "a1", "object__type": "asset"}


def test_a_missing_and_a_denied_asset_answer_alike(world):
    """No existence leak: the verdict is reached on the stand-in, so a missing asset and a denied asset are both
    refused by the same call, before the caller learns which."""
    world.asset("a1")
    denied = FakeEnforcer(denied=["a1", "ghost"])
    row = world.assets.get_item(Key={"databaseId": D, "assetId": "a1"})["Item"]
    assert scope.authorize_asset(row, D, "a1", "GET", CLAIMS, enforcer=denied) is False
    assert scope.authorize_asset(None, D, "ghost", "GET", CLAIMS, enforcer=denied) is False


# ---- database denial -----------------------------------------------------------------------------------------

def test_database_get_denied_raises_forbidden(world, monkeypatch):
    monkeypatch.setattr(scope.DatabaseAccessManager, "get_accessible_database", staticmethod(lambda d, c: None))
    with pytest.raises(scope.DataCatalogScopeForbidden):
        world.build(FakeEnforcer())


def test_none_class_raises_forbidden(world):
    world.classes["value"] = scope.SCOPE_NONE
    with pytest.raises(scope.DataCatalogScopeForbidden):
        world.build(FakeEnforcer())


def test_no_token_raises_forbidden_before_any_read(world, monkeypatch):
    reads = MagicMock()
    monkeypatch.setattr(scope.DatabaseAccessManager, "get_accessible_database", staticmethod(reads))
    with pytest.raises(scope.DataCatalogScopeForbidden):
        scope.build_database_scope({"tokens": []}, D, "rows", max_assets=5, catalog_table=world.catalog,
                                   asset_table_name="t-assets", dynamodb=world.ddb, enforcer=FakeEnforcer())
    reads.assert_not_called()


def test_an_unknown_class_is_decided_as_partial(world):
    world.classes["value"] = "SOMETHING_ELSE"
    world.asset("a1")
    enforcer = FakeEnforcer()
    result = world.build(enforcer)
    assert result.scope_class == "PARTIAL" and len(enforcer.calls) == 1


# ---- FULL ----------------------------------------------------------------------------------------------------

def _five_assets(world):
    world.asset("a1")
    world.catalog_row("a2")  # no asset row: missing
    world.asset("a3", status="archived")
    world.asset("a4", caps=())
    world.asset("a5")
    world.asset("a6")


def test_full_keeps_live_capability_bearing_candidates(world):
    _five_assets(world)
    enforcer = FakeEnforcer()
    result = world.build(enforcer)
    assert result.scope.asset_keys == _keys(D, "a1", "a5", "a6")
    assert result.scope_class == "FULL" and result.asset_count == 3 and enforcer.calls == []
    assert enforcer.unavailable_calls == 0


def test_an_archived_asset_under_the_deleted_partition_is_absent(world):
    world.asset("a1")
    world.asset("a2")
    world.archive("a2")
    result = world.build(FakeEnforcer())
    assert result.scope.asset_keys == _keys(D, "a1")


def test_full_cap_counts_live_candidates_only(world):
    world.asset("a1")
    world.asset("a2", status="archived")
    world.asset("a3", status="archived")
    world.asset("a4")
    result = world.build(FakeEnforcer(), max_assets=2)
    assert result.scope.asset_keys == _keys(D, "a1", "a4")
    assert result.warnings == () and not result.scope.all_assets_in_database


def test_capability_removed_hides_asset_before_deregistration(world):
    world.asset("a1")
    world.asset("a2")
    world.assets.update_item(Key={"databaseId": D, "assetId": "a2"}, UpdateExpression="SET assetCapabilities = :e",
                             ExpressionAttributeValues={":e": []})
    assert world.build(FakeEnforcer()).scope.asset_keys == _keys(D, "a1")


def test_full_over_cap(world):
    for i in range(4):
        world.asset(f"a{i}")
    with pytest.raises(cq.DataCatalogScopeTooLarge):
        world.build(FakeEnforcer(), mode="aggregate", max_assets=3)
    for mode in ("rows", "files"):
        result = world.build(FakeEnforcer(), mode=mode, max_assets=3)
        assert result.scope.all_assets_in_database is True and result.scope.asset_keys is None
        assert result.scope.db_key == db_key(D)
        assert result.asset_count == result.candidate_count == 4
        assert result.scope_digest == scope.scope_digest(result.scope)


def test_no_assets_is_an_empty_result_and_no_scope(world):
    result = world.build(FakeEnforcer())
    assert result.scope is None and result.asset_count == 0 and result.warnings == ()
    assert len(result.scope_digest) == 64


def test_all_candidates_unreadable_is_an_empty_result_not_a_whole_database_scope(world):
    world.asset("a1", status="archived")
    world.catalog_row("a2")
    result = world.build(FakeEnforcer())
    assert result.scope is None


# ---- PARTIAL -------------------------------------------------------------------------------------------------

def _tag_lines(field="tags"):
    return [{"effect": "allow", "criteriaAnd": [{"field": field, "operator": "contains", "value": "x"}],
             "criteriaOr": []}]


def test_partial_enforces_each_candidate_memoised_on_referenced_fields(world):
    world.classes["value"] = "PARTIAL"
    world.asset("a1", tags=["x"])
    world.asset("a2", tags=["x"])
    enforcer = FakeEnforcer(lines=_tag_lines())
    result = world.build(enforcer)
    assert len(enforcer.calls) == 1 and result.asset_count == 2
    world.asset("a3", tags=["y"])
    enforcer = FakeEnforcer(lines=_tag_lines())
    result = world.build(enforcer)
    assert len(enforcer.calls) == 2 and result.asset_count == 3
    assert result.metrics["enforceCount"] == 2.0


def test_partial_memo_does_not_share_a_verdict_across_unequal_fields(world):
    world.classes["value"] = "PARTIAL"
    world.asset("a1", tags=["x"])
    world.asset("a2", tags=["y"])
    enforcer = FakeEnforcer(lines=_tag_lines(), deny_when=lambda obj: obj.get("tags") == ["y"])
    assert world.build(enforcer).scope.asset_keys == _keys(D, "a1")


def test_partial_excludes_denied_candidates(world):
    world.classes["value"] = "PARTIAL"
    for a in ("a1", "a2", "a3"):
        world.asset(a)
    result = world.build(FakeEnforcer(denied=["a2"]))
    assert result.scope.asset_keys == _keys(D, "a1", "a3") and result.asset_count == 2
    assert asset_key(D, "a2") not in result.scope.asset_keys


def test_partial_without_structured_lines_enforces_every_candidate(world):
    world.classes["value"] = "PARTIAL"
    for a in ("a1", "a2", "a3"):
        world.asset(a, tags=["x"])
    enforcer = FakeEnforcer(lines=None)
    world.build(enforcer)
    assert len(enforcer.calls) == 3


def test_a_criterion_without_a_field_turns_the_memo_off(world):
    world.classes["value"] = "PARTIAL"
    for a in ("a1", "a2"):
        world.asset(a, tags=["x"])
    enforcer = FakeEnforcer(lines=[{"effect": "allow", "criteriaAnd": [{"operator": "x"}], "criteriaOr": []}])
    world.build(enforcer)
    assert len(enforcer.calls) == 2


def test_partial_over_cap(world):
    world.classes["value"] = "PARTIAL"
    for a in ("a1", "a2", "a3", "a4", "a5"):
        world.asset(a)
    for mode in ("rows", "files"):
        result = world.build(FakeEnforcer(denied=["a1"]), mode=mode, max_assets=2)
        assert result.scope.asset_keys == _keys(D, "a2", "a3")
        assert result.warnings == ("truncated:assets",) and result.asset_count == 2
        assert not result.scope.all_assets_in_database
    with pytest.raises(cq.DataCatalogScopeTooLarge):
        world.build(FakeEnforcer(), mode="aggregate", max_assets=2)


def test_denial_while_the_policy_is_unavailable_fails_closed(world):
    world.classes["value"] = "PARTIAL"
    for a in ("a1", "a2"):
        world.asset(a)
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        world.build(FakeEnforcer(denied=["a2"], unavailable=True))
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        world.page(["a1", "a2"], "PARTIAL", FakeEnforcer(denied=["a2"], unavailable=True))
    control = FakeEnforcer(denied=["a2"], unavailable=False)
    assert world.build(control).scope.asset_keys == _keys(D, "a1")
    assert control.unavailable_calls == 1  # asked once at the first denial, then held for the call


def test_no_denial_never_asks_whether_the_policy_is_unavailable(world):
    world.classes["value"] = "PARTIAL"
    world.asset("a1")
    enforcer = FakeEnforcer()
    world.build(enforcer)
    world.page(["a1"], "PARTIAL", enforcer)
    assert enforcer.unavailable_calls == 0


def test_a_user_whose_policy_fails_to_load_gets_no_scope_and_no_partial_answer(world):
    """The enforcer denies everything and says why: the build raises (503) and never returns a smaller scope."""
    world.classes["value"] = "PARTIAL"
    world.asset("a1")
    enforcer = FakeEnforcer(deny_when=lambda obj: True, unavailable=True)
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        world.build(enforcer)


def test_a_role_denied_on_some_assets_sees_only_the_others(world):
    world.classes["value"] = "PARTIAL"
    for a in ("a1", "a2", "a3", "a4"):
        world.asset(a, team="red" if a in ("a2", "a4") else "blue")
    enforcer = FakeEnforcer(lines=_tag_lines("team"), deny_when=lambda o: o.get("team") == "red")
    assert world.build(enforcer).scope.asset_keys == _keys(D, "a1", "a3")
    allowed, dropped, quarantined = world.page(["a1", "a2", "a3", "a4"], "PARTIAL", enforcer)
    assert allowed == {"a1", "a3"} and dropped is True and quarantined is False


# ---- budget, keys, logging --------------------------------------------------------------------------------------

class SteppingClock:
    def __init__(self, step_on_call=2, step=6.0):
        self.now, self.calls, self.step_on_call, self.step = 100.0, 0, step_on_call, step

    def __call__(self):
        self.calls += 1
        if self.calls >= self.step_on_call:
            self.now += self.step
            self.step = 0.0
        return self.now


def _two_gsi_pages(world, monkeypatch):
    """Two GSI pages of one asset each (the page limit forced to one)."""
    monkeypatch.setattr(scope, "ENUMERATION_PAGE_LIMIT", 1)
    for a in ("a1", "a2", "a3"):
        world.asset(a)


@pytest.mark.parametrize("cls", ["FULL", "PARTIAL"])
def test_over_budget(world, monkeypatch, cls):
    world.classes["value"] = cls
    _two_gsi_pages(world, monkeypatch)
    with pytest.raises(cq.DataCatalogScopeTooLarge):
        world.build(FakeEnforcer(), mode="aggregate", clock=SteppingClock())
    result = world.build(FakeEnforcer(), mode="rows", clock=SteppingClock())
    if cls == "FULL":
        assert result.scope.all_assets_in_database is True
    else:
        assert result.scope.asset_keys == _keys(D, "a1") and result.warnings == ("truncated:assets",)


def test_keys_sorted_deduplicated_and_digest_stable(world):
    for a in ("c", "a", "b", "é"):
        world.asset(a)
    first = world.build(FakeEnforcer())
    assert list(first.scope.asset_keys) == sorted(first.scope.asset_keys)
    assert len(set(first.scope.asset_keys)) == 4
    second = world.build(FakeEnforcer())
    assert first.scope_digest == second.scope_digest == scope.scope_digest(first.scope)
    world.asset("d")
    assert world.build(FakeEnforcer()).scope_digest != first.scope_digest


def test_unresolved_batch_keys_fail_closed(world, monkeypatch):
    world.asset("a1")
    world.asset("a2")
    monkeypatch.setattr(scope, "batch_get_items", lambda *a, **k: ([], [{"databaseId": D, "assetId": "a1"}]))
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        world.build(FakeEnforcer(), max_assets=1)
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        world.page(["a1"], "FULL", FakeEnforcer())


def test_a_real_unprocessed_key_is_retried_then_resolved_or_fails_closed(world, monkeypatch):
    """The real ``batch_get_items`` against a client that leaves a key unprocessed once, then forever."""
    world.asset("a1")
    world.asset("a2")
    client_calls = {"n": 0}
    real = world.ddb.batch_get_item

    def flaky(**kwargs):
        client_calls["n"] += 1
        response = real(**kwargs)
        if client_calls["n"] == 1:
            keys = kwargs["RequestItems"]["t-assets"]["Keys"]
            response["Responses"]["t-assets"] = [r for r in response["Responses"]["t-assets"] if r["assetId"] != "a2"]
            response["UnprocessedKeys"] = {"t-assets": {"Keys": [k for k in keys if k["assetId"] == "a2"]}}
        return response

    monkeypatch.setattr(world.ddb, "batch_get_item", flaky)
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert world.build(FakeEnforcer()).scope.asset_keys == _keys(D, "a1", "a2")

    def always(**kwargs):
        keys = kwargs["RequestItems"]["t-assets"]["Keys"]
        return {"Responses": {"t-assets": []}, "UnprocessedKeys": {"t-assets": {"Keys": keys}}}

    monkeypatch.setattr(world.ddb, "batch_get_item", always)
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        world.build(FakeEnforcer())


def test_a_failed_asset_read_is_unavailable_not_empty(world, monkeypatch):
    world.asset("a1")

    def boom(*a, **k):
        raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}}, "BatchGetItem")

    monkeypatch.setattr(scope, "batch_get_items", boom)
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        world.build(FakeEnforcer())


def test_a_failed_catalog_read_is_unavailable_not_empty(world):
    broken = MagicMock()
    broken.query.side_effect = ClientError({"Error": {"Code": "InternalServerError", "Message": "x"}}, "Query")
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        scope.build_database_scope(CLAIMS, D, "rows", max_assets=5, catalog_table=broken, asset_table_name="t-assets",
                                   dynamodb=world.ddb, enforcer=FakeEnforcer())


def test_one_log_line_with_counts_and_no_ids(world, monkeypatch):
    world.classes["value"] = "PARTIAL"
    for a in ("a1", "a2"):
        world.asset(a)
    spy = MagicMock()
    monkeypatch.setattr(scope, "logger", spy)
    world.build(FakeEnforcer())
    assert spy.info.call_count == 1
    extra = spy.info.call_args.kwargs["extra"]
    for name in ("enforceCount", "casbinMs", "enumerationMs", "candidateCount", "keptCount"):
        assert isinstance(extra[name], (int, float))
    text = str(spy.mock_calls)
    assert "a1" not in text and "a2" not in text and D + "'" not in text
    control = MagicMock()
    control.info("x", extra={"assetId": "a1"})
    assert "a1" in str(control.mock_calls)


def test_gsi_pages_are_bounded(world, monkeypatch):
    seen = []
    real = world.catalog.query

    class Spy:
        def query(self, **kwargs):
            seen.append(kwargs.get("Limit"))
            return real(**kwargs)

    for i in range(7):
        world.asset(f"a{i}")
    monkeypatch.setattr(scope, "ENUMERATION_PAGE_LIMIT", 3)
    scope.build_database_scope(CLAIMS, D, "rows", max_assets=100, catalog_table=Spy(), asset_table_name="t-assets",
                               dynamodb=world.ddb, enforcer=FakeEnforcer())
    assert seen and set(seen) == {3} and len(seen) == 3


# ---- page filter and stored scope -------------------------------------------------------------------------------

def test_filter_page_assets_full_drops_archived_missing_and_capability_removed(world):
    world.asset("a1")
    world.asset("a2", status="archived")
    world.asset("a3", caps=())
    world.asset("a4")
    world.archive("a4")
    enforcer = FakeEnforcer()
    allowed, dropped, quarantined = world.page(["a1", "a2", "a3", "a4", "ghost", "a1"], "FULL", enforcer)
    assert allowed == {"a1"} and dropped is True and quarantined is False and enforcer.calls == []


def test_filter_page_assets_partial_re_enforces(world):
    world.asset("a1")
    world.asset("a2")
    allowed, dropped, quarantined = world.page(["a1", "a2"], "PARTIAL", FakeEnforcer(denied=["a2"]))
    assert allowed == {"a1"} and dropped is True and quarantined is False


def test_filter_page_assets_with_an_unknown_class_enforces(world):
    world.asset("a1")
    enforcer = FakeEnforcer(denied=["a1"])
    assert world.page(["a1"], "WHATEVER", enforcer)[0] == set()
    assert len(enforcer.calls) == 1


def test_an_empty_page_reads_nothing(world, monkeypatch):
    reads = MagicMock()
    monkeypatch.setattr(scope, "batch_get_items", reads)
    assert world.page([], "FULL", FakeEnforcer()) == (set(), False, False)
    reads.assert_not_called()


def test_an_asset_that_moved_databases_between_pages_is_dropped(world):
    """A stale key: the page names ``a1`` of ``d1``, but the asset now lives in ``d2``."""
    world.asset("a1")
    world.assets.delete_item(Key={"databaseId": D, "assetId": "a1"})
    world.asset("a1", database_id="d2", catalogued=False)
    allowed, dropped, _ = world.page(["a1"], "FULL", FakeEnforcer())
    assert allowed == set() and dropped is True
    assert world.build(FakeEnforcer()).scope is None


def test_a_row_that_names_another_asset_is_never_kept(world, monkeypatch):
    world.asset("a1")
    monkeypatch.setattr(scope, "batch_get_items",
                        lambda *a, **k: ([{"databaseId": D, "assetId": "a1", "assetCapabilities": [CAP], "isDistributable": True},
                                          {"databaseId": "other", "assetId": "a2", "assetCapabilities": [CAP],
                                           "isDistributable": True}], []))
    assert world.page(["a1", "a2"], "FULL", FakeEnforcer())[0] == {"a1"}


def test_recheck_stored_scope_asset(world):
    world.asset("a1")
    record = {"databaseId": D, "assetId": "a1"}
    assert scope.recheck_stored_scope(record, CLAIMS, asset_table=world.assets, enforcer=FakeEnforcer()) in ("asset", "FULL")
    assert scope.recheck_stored_scope(record, CLAIMS, asset_table=world.assets, enforcer=FakeEnforcer(denied=["a1"])) is None
    assert scope.recheck_stored_scope(record, {"tokens": []}, asset_table=world.assets, enforcer=FakeEnforcer()) is None
    world.archive("a1")
    assert scope.recheck_stored_scope(record, CLAIMS, asset_table=world.assets, enforcer=FakeEnforcer()) is None
    gone = {"databaseId": D, "assetId": "ghost"}
    assert scope.recheck_stored_scope(gone, CLAIMS, asset_table=world.assets, enforcer=FakeEnforcer()) is None


def test_recheck_stored_scope_needs_the_capability_and_a_live_row(world):
    world.asset("a1", caps=())
    world.asset("a2", status="archived")
    for asset_id in ("a1", "a2"):
        record = {"databaseId": D, "assetId": asset_id}
        assert scope.recheck_stored_scope(record, CLAIMS, asset_table=world.assets, enforcer=FakeEnforcer()) is None


def test_recheck_stored_scope_database(world, monkeypatch):
    record = {"databaseId": D}
    assert scope.recheck_stored_scope(record, CLAIMS, asset_table=world.assets, enforcer=FakeEnforcer()) in ("asset", "FULL")
    world.classes["value"] = "NONE"
    assert scope.recheck_stored_scope(record, CLAIMS, asset_table=world.assets, enforcer=FakeEnforcer()) is None
    world.classes["value"] = "FULL"
    monkeypatch.setattr(scope.DatabaseAccessManager, "get_accessible_database", staticmethod(lambda d, c: None))
    assert scope.recheck_stored_scope(record, CLAIMS, asset_table=world.assets, enforcer=FakeEnforcer()) is None


def test_recheck_stored_scope_read_failure_is_unavailable(world):
    broken = MagicMock()
    broken.get_item.side_effect = ClientError({"Error": {"Code": "InternalServerError", "Message": "x"}}, "GetItem")
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        scope.recheck_stored_scope({"databaseId": D, "assetId": "a1"}, CLAIMS, asset_table=broken, enforcer=FakeEnforcer())


@pytest.mark.parametrize("record", [{}, {"databaseId": ""}, {"databaseId": 5}, {"databaseId": D, "assetId": 5}])
def test_recheck_stored_scope_malformed_record_is_denied(world, record):
    assert scope.recheck_stored_scope(record, CLAIMS, asset_table=world.assets, enforcer=FakeEnforcer()) is None


# ---- quarantine ---------------------------------------------------------------------------------------------------

@pytest.fixture
def quarantine(world, monkeypatch):
    monkeypatch.setenv(scope.QUARANTINE_SETTING_ENV, "true")
    world.quarantine("a1")
    world.quarantine("a2", exception=True)
    world.quarantine("a3", state="compliant")
    world.quarantine("a4", database_id="d2")
    for a in ("a1", "a2", "a3"):
        world.asset(a)
    return world


def test_quarantined_among_reads_exactly_the_given_ids(quarantine):
    assert scope.quarantined_among("d1", ["a1", "a2", "a3", "nope"]) == frozenset({"a1"})
    assert scope.quarantined_among("d2", ["a4", "a1"]) == frozenset({"a4"})
    assert scope.quarantined_among("d", ["a1"]) == frozenset()  # a similar database id is another partition


def test_the_page_read_is_sized_by_the_page_not_by_the_quarantined_set(quarantine, monkeypatch):
    """300 quarantined assets in the database; a page of two ids reads two keys, and no index is queried."""
    for i in range(300):
        quarantine.quarantine(f"q{i:03d}")
    seen = []
    real = scope.batch_get_items

    def spy(resource, table, keys, **kwargs):
        keys = list(keys)
        seen.append((table, len(keys)))
        return real(resource, table, keys, **kwargs)

    monkeypatch.setattr(scope, "batch_get_items", spy)
    monkeypatch.setattr(quarantine.compliance, "query", MagicMock(side_effect=AssertionError("no index query")),
                        raising=False)
    assert scope.quarantined_among("d1", ["a1", "a2"]) == frozenset({"a1"})
    assert seen == [("t-compliance", 2)]


def test_the_count_keeps_quarantined_assets_reads_no_compliance_state_and_the_builder_has_no_switch(quarantine, monkeypatch):
    """The database schema route counts what the caller may read among the catalogued assets. It is its own function, so no parameter of
    the scope builder skips the quarantine read: the count keeps the quarantined asset and makes no compliance
    read, and the builder still drops it."""
    import inspect
    for a in ("a1", "a2", "a3"):
        quarantine.catalog_row(a)

    def count():
        return scope.count_readable_cataloged_assets(
            CLAIMS, D, max_assets=5000, catalog_table=quarantine.catalog, asset_table_name="t-assets",
            dynamodb=quarantine.ddb, enforcer=FakeEnforcer())

    assert (count().count, count().truncated) == (3, False)
    built = quarantine.build(FakeEnforcer())
    assert (built.asset_count, built.warnings) == (2, (scope.QUARANTINE_EXCLUDED_WARNING,))
    reads = MagicMock()
    monkeypatch.setattr(scope, "quarantined_among", reads)
    count()
    reads.assert_not_called()
    assert not [name for name in inspect.signature(scope.build_database_scope).parameters if "quarantin" in name]


def test_the_count_is_never_larger_than_the_builders_scope_for_the_same_caller(world):
    for a in ("a1", "a2", "a3", "a4"):
        world.asset(a)
    world.asset("a5", status="archived")
    world.asset("a6", caps=())
    enforcer = FakeEnforcer(denied=["a2"])
    world.classes["value"] = "PARTIAL"
    counted = scope.count_readable_cataloged_assets(
        CLAIMS, D, max_assets=5000, catalog_table=world.catalog, asset_table_name="t-assets", dynamodb=world.ddb,
        enforcer=enforcer)
    built = world.build(FakeEnforcer(denied=["a2"]))
    assert counted.count == built.asset_count == 3
    capped = scope.count_readable_cataloged_assets(
        CLAIMS, D, max_assets=2, catalog_table=world.catalog, asset_table_name="t-assets", dynamodb=world.ddb,
        enforcer=FakeEnforcer(denied=["a2"]))
    assert (capped.count, capped.truncated) == (2, True)
    # Exactly the cap (3 readable, cap 3) is not cut: a query accepts that many.
    at_cap = scope.count_readable_cataloged_assets(
        CLAIMS, D, max_assets=3, catalog_table=world.catalog, asset_table_name="t-assets", dynamodb=world.ddb,
        enforcer=FakeEnforcer(denied=["a2"]))
    assert (at_cap.count, at_cap.truncated) == (3, False)


def test_the_count_refuses_without_a_token_or_a_database_right(world, monkeypatch):
    with pytest.raises(scope.DataCatalogScopeForbidden):
        scope.count_readable_cataloged_assets(
            {"tokens": []}, D, max_assets=5, catalog_table=world.catalog, asset_table_name="t-assets",
            dynamodb=world.ddb, enforcer=FakeEnforcer())
    world.classes["value"] = "NONE"
    with pytest.raises(scope.DataCatalogScopeForbidden):
        scope.count_readable_cataloged_assets(
            CLAIMS, D, max_assets=5, catalog_table=world.catalog, asset_table_name="t-assets",
            dynamodb=world.ddb, enforcer=FakeEnforcer())


def test_quarantined_among_reads_nothing_while_the_block_is_off_or_for_no_ids(quarantine, monkeypatch):
    reads = MagicMock()
    monkeypatch.setattr(scope, "batch_get_items", reads)
    assert scope.quarantined_among("d1", []) == frozenset()
    monkeypatch.setenv(scope.QUARANTINE_SETTING_ENV, "false")
    assert scope.quarantined_among("d1", ["a1"]) == frozenset()
    reads.assert_not_called()


@pytest.mark.parametrize("value", [None, "", "yes", "1", "maybe"])
def test_an_unset_or_invalid_quarantine_setting_fails_closed(world, monkeypatch, value):
    """The setting is never silently off."""
    world.asset("a1")
    if value is None:
        monkeypatch.delenv(scope.QUARANTINE_SETTING_ENV, raising=False)
    else:
        monkeypatch.setenv(scope.QUARANTINE_SETTING_ENV, value)
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        world.build(FakeEnforcer())
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        world.page(["a1"], "FULL", FakeEnforcer())
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        scope.quarantined_among(D, ["a1"])


def test_a_missing_compliance_table_name_while_on_fails_closed(quarantine, monkeypatch):
    monkeypatch.setattr(scope.quarantineGuard, "compliance_asset_state_table_name", None)
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        quarantine.build(FakeEnforcer())


def test_the_quarantine_setting_is_a_documented_name():
    assert scope.QUARANTINE_SETTING_ENV == "COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD"


@pytest.mark.parametrize("cls", ["FULL", "PARTIAL"])
def test_full_and_partial_leave_quarantined_assets_out_with_warning(quarantine, monkeypatch, cls):
    quarantine.classes["value"] = cls
    result = quarantine.build(FakeEnforcer())
    assert result.scope.asset_keys == _keys(D, "a2", "a3")
    assert result.asset_count == 2 and result.warnings.count("excluded:quarantined") == 1
    monkeypatch.setenv(scope.QUARANTINE_SETTING_ENV, "false")
    control = quarantine.build(FakeEnforcer())
    assert asset_key(D, "a1") in control.scope.asset_keys and "excluded:quarantined" not in control.warnings


def test_quarantined_assets_do_not_count_toward_the_cap(quarantine):
    quarantine.quarantine("a0")
    quarantine.asset("a0")
    result = quarantine.build(FakeEnforcer(), max_assets=2)
    assert result.scope.asset_keys == _keys(D, "a2", "a3") and not result.scope.all_assets_in_database


def test_filter_page_assets_drops_quarantined(quarantine):
    allowed, dropped, quarantined = quarantine.page(["a1", "a2", "a3"], "FULL", FakeEnforcer())
    assert allowed == {"a2", "a3"} and quarantined is True and dropped is False


def test_a_quarantine_warning_never_tells_a_caller_about_an_asset_they_are_denied(quarantine):
    """a1 is quarantined and denied to this caller: no warning, no flag (no existence leak)."""
    quarantine.classes["value"] = "PARTIAL"
    result = quarantine.build(FakeEnforcer(denied=["a1"]))
    assert result.warnings == () and result.scope.asset_keys == _keys(D, "a2", "a3")
    allowed, dropped, quarantined = quarantine.page(["a1", "a2"], "PARTIAL", FakeEnforcer(denied=["a1"]))
    assert allowed == {"a2"} and dropped is True and quarantined is False


def test_a_quarantined_archived_asset_is_not_a_quarantine_drop(quarantine):
    quarantine.archive("a1")
    result = quarantine.build(FakeEnforcer())
    assert result.warnings == ()


def test_quarantine_read_failure_fails_closed(quarantine, monkeypatch):
    def boom(*a, **k):
        raise ClientError({"Error": {"Code": "InternalServerError", "Message": "x"}}, "BatchGetItem")

    monkeypatch.setattr(scope.quarantineGuard, "dynamodb", MagicMock(batch_get_item=boom))
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        quarantine.build(FakeEnforcer())
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        quarantine.page(["a2"], "FULL", FakeEnforcer())


def test_unresolved_quarantine_keys_fail_closed(quarantine, monkeypatch):
    real = scope.batch_get_items

    def partial(resource, table, keys, **kwargs):
        if table == "t-compliance":
            return [], [{"databaseId": D, "assetId": "a2"}]
        return real(resource, table, keys, **kwargs)

    monkeypatch.setattr(scope, "batch_get_items", partial)
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        quarantine.build(FakeEnforcer())
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        quarantine.page(["a2"], "FULL", FakeEnforcer())


def test_query_block_message_names_the_refused_action():
    assert scope.QUARANTINE_QUERY_BLOCK_MESSAGE == "Asset is quarantined and cannot be queried"
    assert scope.QUARANTINE_QUERY_BLOCK_MESSAGE != scope.quarantineGuard.QUARANTINE_BLOCK_MESSAGE
    assert scope.ENUMERATION_BUDGET_SECONDS == 5.0


# ---- SYSTEM_USER and ids ------------------------------------------------------------------------------------------

def test_system_user_is_decided_like_any_other_caller(world):
    """SYSTEM_USER passes Tier 2 through the admin role; here the fake enforcer plays that role. The scope code
    gives it no shortcut: the same liveness, capability and quarantine rules apply."""
    system_claims = {"tokens": ["SYSTEM_USER"], "roles": ["admin"], "username": "SYSTEM_USER"}
    world.asset("a1")
    world.asset("a2", caps=())
    result = scope.build_database_scope(system_claims, D, "rows", max_assets=10, catalog_table=world.catalog,
                                        asset_table_name="t-assets", dynamodb=world.ddb, enforcer=FakeEnforcer())
    assert result.scope.asset_keys == _keys(D, "a1")


def test_two_databases_with_similar_ids_do_not_mix(world):
    world.asset("a1", database_id="db1")
    world.asset("a2", database_id="db10")
    world.asset("a3", database_id="db1-x")
    assert world.build(FakeEnforcer(), database_id="db1").scope.asset_keys == _keys("db1", "a1")
    assert world.build(FakeEnforcer(), database_id="db10").scope.asset_keys == _keys("db10", "a2")
    assert db_key("db1") != db_key("db10")


@pytest.mark.parametrize("asset_id", ["my asset", "a,b", "o'brien", "a b,c'd", "日本語-1", "é", "e\u0301", "a.b"])
def test_odd_asset_ids_scope_and_compile(world, asset_id):
    """Recorded behaviour (the hashed-id decision is open): ids with spaces, commas, apostrophes and non-ASCII
    characters are keyed by the hash of the UTF-8 text, never interpolated, so they compile like any other id."""
    world.asset(asset_id)
    result = world.build(FakeEnforcer())
    assert result.scope.asset_keys == (asset_key(D, asset_id),)
    compiled = cq.compile_query(make_request(table="file_index", select=[{"kind": "column", "ref": {"column": "size_bytes"}}]),
                                FI, result.scope, reuse_max_age_minutes=0)
    assert asset_id not in compiled.chunks[0].query_string
    allowed, dropped, _ = world.page([asset_id], "FULL", FakeEnforcer())
    assert allowed == {asset_id} and dropped is False


def test_composed_and_decomposed_ids_are_two_assets(world):
    world.asset("é")
    world.asset("e\u0301")
    result = world.build(FakeEnforcer())
    assert len(result.scope.asset_keys) == 2


def test_an_id_with_a_hash_is_never_kept(world):
    world.catalog_row("a#1")
    world.assets.put_item(Item={"databaseId": D, "assetId": "a#1", "assetCapabilities": [CAP], "isDistributable": True})
    world.asset("a2")
    assert world.build(FakeEnforcer()).scope.asset_keys == _keys(D, "a2")
    with pytest.raises(ValueError):
        scope.build_asset_scope(D, "a#1", generation=None)


# ---- the real compiler ----------------------------------------------------------------------------------------------

def _synthetic(monkeypatch, count, database_id=D):
    ids = [f"a{i:06d}" for i in range(count)]
    monkeypatch.setattr(scope, "_catalog_candidate_pages",
                        lambda table, d: iter([ids[i:i + 500] for i in range(0, len(ids), 500)]))
    monkeypatch.setattr(scope, "_read_rows",
                        lambda t, ddb, d, asset_ids: {a: {"databaseId": d, "assetId": a, "assetCapabilities": [CAP], "isDistributable": True}
                                                      for a in asset_ids})
    return ids


@pytest.mark.parametrize("count,chunks", [(1, 1), (5000, 1), (5001, 2), (12000, 3), (25000, 5)])
def test_authorised_keys_chunk_as_the_compiler_does(world, monkeypatch, count, chunks):
    _synthetic(monkeypatch, count)
    result = scope.build_database_scope(CLAIMS, D, "rows", max_assets=25001, catalog_table=None,
                                        asset_table_name="t-assets", dynamodb=None, enforcer=FakeEnforcer())
    assert len(result.scope.asset_keys) == count
    request = make_request(table="file_index", select=[{"kind": "column", "ref": {"column": "size_bytes"}}])
    compiled = cq.compile_query(request, FI, result.scope, reuse_max_age_minutes=0)
    assert len(compiled.chunks) == chunks


def test_25001_keys_are_too_large_for_the_compiler_and_the_scope_says_so(world, monkeypatch):
    _synthetic(monkeypatch, 25001)
    result = scope.build_database_scope(CLAIMS, D, "rows", max_assets=30000, catalog_table=None,
                                        asset_table_name="t-assets", dynamodb=None, enforcer=FakeEnforcer())
    request = make_request(table="file_index", select=[{"kind": "column", "ref": {"column": "size_bytes"}}])
    with pytest.raises(cq.DataCatalogScopeTooLarge):
        cq.compile_query(request, FI, result.scope, reuse_max_age_minutes=0)


def test_an_empty_key_list_is_never_a_scope_the_compiler_accepts(world):
    """The handler contract: no assets is an empty result before any scope is built. The module returns no scope
    for it, and the compiler refuses an empty key tuple, so a handler that skips the check cannot widen it."""
    result = world.build(FakeEnforcer())
    assert result.scope is None
    with pytest.raises(ValueError):
        cq.CompileScope(kind="database", db_key=db_key(D), asset_keys=())
    with pytest.raises(ValueError):
        cq.CompileScope(kind="database", db_key=db_key(D))


def test_the_whole_database_scope_is_only_ever_built_for_a_full_caller_over_the_cap(world):
    for a in ("a1", "a2", "a3"):
        world.asset(a)
    for cls in ("PARTIAL", "FULL"):
        world.classes["value"] = cls
        within = world.build(FakeEnforcer(), max_assets=10)
        assert within.scope.all_assets_in_database is False
        over = world.build(FakeEnforcer(), max_assets=2)
        assert over.scope.all_assets_in_database is (cls == "FULL")


def test_a_failure_never_falls_back_to_the_whole_database(world, monkeypatch):
    world.asset("a1")
    monkeypatch.setattr(scope, "batch_get_items", lambda *a, **k: ([], [{"databaseId": D, "assetId": "a1"}]))
    with pytest.raises(scope.DataCatalogScopeUnavailable):
        world.build(FakeEnforcer(), mode="rows", max_assets=1)


def test_the_digest_of_the_whole_database_scope_is_the_hash_of_the_db_key(world):
    for a in ("a1", "a2"):
        world.asset(a)
    over = world.build(FakeEnforcer(), max_assets=1)
    assert over.scope_digest == hashlib.sha256(db_key(D).encode()).hexdigest()


def test_no_other_system_literal_in_the_module():
    source = open(scope.__file__, encoding="utf-8").read()
    assert '"SYSTEM_' not in source and "analytic" not in source.lower()


def test_partial_over_budget_with_nothing_kept_is_no_scope_with_a_warning(world, monkeypatch):
    """The first page held nothing readable and the budget ran out: a smaller answer (no scope, flagged), and
    never an empty key list for the compiler or a whole-database scope."""
    world.classes["value"] = "PARTIAL"
    monkeypatch.setattr(scope, "ENUMERATION_PAGE_LIMIT", 1)
    world.asset("a1")
    world.asset("a2")
    result = world.build(FakeEnforcer(denied=["a1", "a2"]), mode="rows", clock=SteppingClock())
    assert result.scope is None and result.warnings == ("truncated:assets",)


# ---- the download rule: an asset that is not distributable is never queried ---------------------------------------

def test_a_database_scope_leaves_out_an_asset_that_is_not_distributable(world):
    world.asset("a1")
    world.asset("a2", isDistributable=False)
    world.asset("a3")
    world.assets.update_item(Key={"databaseId": D, "assetId": "a3"}, UpdateExpression="REMOVE isDistributable")
    assert world.build(FakeEnforcer()).scope.asset_keys == _keys(D, "a1")


def test_the_page_filter_drops_an_asset_that_is_not_distributable(world):
    world.asset("a1")
    world.asset("a2", isDistributable=False)
    allowed, dropped, quarantined = world.page(["a1", "a2"], "FULL", FakeEnforcer())
    assert allowed == {"a1"} and dropped is True and quarantined is False
    allowed, dropped, _ = world.page(["a1", "a2"], "PARTIAL", FakeEnforcer())
    assert allowed == {"a1"} and dropped is True


def test_a_stored_asset_scope_is_refused_once_the_asset_is_not_distributable(world):
    world.asset("a1")
    record = {"databaseId": D, "assetId": "a1"}
    assert scope.recheck_stored_scope(record, CLAIMS, asset_table=world.assets, enforcer=FakeEnforcer()) is not None
    world.assets.update_item(Key={"databaseId": D, "assetId": "a1"}, UpdateExpression="SET isDistributable = :f",
                             ExpressionAttributeValues={":f": False})
    assert scope.recheck_stored_scope(record, CLAIMS, asset_table=world.assets, enforcer=FakeEnforcer()) is None


def test_is_distributable_reads_a_missing_flag_as_false():
    assert scope.is_distributable({"isDistributable": True}) is True
    assert scope.is_distributable({"isDistributable": False}) is False
    assert scope.is_distributable({}) is False
    assert scope.is_distributable(None) is False
