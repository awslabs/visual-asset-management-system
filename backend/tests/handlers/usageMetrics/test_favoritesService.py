# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The favorites API: PUT and DELETE .../favorite and GET /favorites."""

import importlib.util
import json
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

from backend.tests import usageMetricsHarness

usageMetricsHarness.load_common()

os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("USER_FAVORITES_STORAGE_TABLE_NAME", "favorites-table")
os.environ.setdefault("USAGE_METRICS_STORAGE_TABLE_NAME", "usageMetricsStorageTable")

_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "handlers", "usageMetrics",
                     "favoritesService.py")
DB, ASSET = "db1", "asset1"
ASSET_ROW = {"databaseId": DB, "assetId": ASSET, "assetName": "Pump", "assetType": ".glb", "tags": []}
FAVORITE = f"/database/{DB}/assets/{ASSET}/favorite"
LIST = "/favorites"
_cached = None


def _load():
    global _cached
    if _cached is not None:
        return _cached
    names = ("handlers.authz", "handlers.auth")
    saved = {name: sys.modules.get(name) for name in names}
    authz = types.ModuleType("handlers.authz")
    authz.CasbinEnforcer = MagicMock()
    sys.modules["handlers.authz"] = authz
    auth = types.ModuleType("handlers.auth")
    auth.request_to_claims = MagicMock(return_value={"tokens": ["test-user"], "roles": []})
    sys.modules["handlers.auth"] = auth
    try:
        with patch("boto3.client", return_value=MagicMock()), patch("boto3.resource", return_value=MagicMock()):
            spec = importlib.util.spec_from_file_location("favoritesService_under_test", os.path.abspath(_PATH))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
    finally:
        for name, mod in saved.items():
            if mod is not None:
                sys.modules[name] = mod
            else:
                sys.modules.pop(name, None)
    _cached = module
    return module


def _event(path, query=None, method="GET", asset=True):
    return {
        "resource": path, "path": path, "httpMethod": method, "headers": {},
        "pathParameters": {"databaseId": DB, "assetId": ASSET} if asset else {},
        "queryStringParameters": query,
        "requestContext": {"http": {"path": path, "method": method},
                           "identity": {"sourceIp": "10.0.0.7"}, "path": path, "httpMethod": method},
        "body": None,
    }


@pytest.fixture
def wired():
    m = _load()
    enforcer = MagicMock()
    enforcer.return_value.enforceAPI.return_value = True
    enforcer.return_value.enforce.return_value = True
    favorites_table = MagicMock()
    favorites_table.query.return_value = {"Items": []}
    state = types.SimpleNamespace(m=m, enforcer=enforcer, asset=dict(ASSET_ROW), table=favorites_table,
                                  assets={}, user="test-user")
    m.CasbinEnforcer = enforcer
    m.request_to_claims = MagicMock(side_effect=lambda event: {"tokens": [state.user], "roles": []})
    m.bind_request = MagicMock()
    m._get_asset = MagicMock(side_effect=lambda db, asset: state.asset)
    m.add_favorite = MagicMock(return_value=True)
    m.remove_favorite = MagicMock(return_value=True)
    m.max_favorites_per_user = MagicMock(return_value=5000)
    m.usage_metrics_enabled = MagicMock(return_value=True)
    m.favorites_table = MagicMock(return_value=favorites_table)
    m.log_action = MagicMock()
    m.issue_token = MagicMock(side_effect=lambda cursor, purpose="list": f"{purpose}|{json.dumps(cursor)}")

    def read_token(token, purpose="list"):
        label, _, payload = token.partition("|")
        if label != purpose:
            raise m.InvalidPagingTokenError()
        return json.loads(payload)
    m.read_token = read_token

    def batch_get(RequestItems):
        name = next(iter(RequestItems))
        keys = RequestItems[name]["Keys"]
        rows = [state.assets[(k["databaseId"], k["assetId"])] for k in keys if (k["databaseId"], k["assetId"]) in state.assets]
        return {"Responses": {name: rows}}
    m.dynamodb = MagicMock()
    m.dynamodb.batch_get_item = MagicMock(side_effect=batch_get)
    m.asset_metrics_for = MagicMock(side_effect=lambda pairs: {p: {"fav": {"count": 2}} for p in pairs})
    return state


def _call(state, path, query=None, method="GET", asset=True):
    response = state.m.lambda_handler(_event(path, query, method, asset), None)
    return response, (json.loads(response["body"]) if response.get("body") else {})


def _deny_asset(state):
    state.enforcer.return_value.enforce.return_value = False


def _fav_row(db, asset, added="2026-12-26T00:00:00.000Z"):
    return {"userId": "test-user", "fav": f"A#{db}#{asset}", "addedAt": added}


def _asset_row(db, asset, name=None):
    return {"databaseId": db, "assetId": asset, "assetName": name or asset}


@pytest.mark.unit
class TestAdd:
    def test_adds_for_the_authenticated_caller_only(self, wired):
        response, body = _call(wired, FAVORITE, method="PUT")
        assert response["statusCode"] == 200
        assert body == {"databaseId": DB, "assetId": ASSET, "entityType": "asset", "isFavorite": True,
                        "changed": True, "message": "Favorite added"}
        assert wired.m.add_favorite.call_args.args[:3] == ("test-user", DB, ASSET)

    def test_a_request_cannot_name_another_user(self, wired):
        event = _event(FAVORITE, {"userId": "mallory"}, "PUT")
        event["body"] = json.dumps({"userId": "mallory", "user": "mallory"})
        wired.m.lambda_handler(event, None)
        assert wired.m.add_favorite.call_args.args[0] == "test-user"

    def test_a_repeat_is_success_and_says_nothing_changed(self, wired):
        wired.m.add_favorite.return_value = False
        response, body = _call(wired, FAVORITE, method="PUT")
        assert response["statusCode"] == 200
        assert body["isFavorite"] is True and body["changed"] is False and body["message"] == "Already a favorite"

    def test_the_cap_is_409_with_a_plain_message(self, wired):
        wired.m.max_favorites_per_user.return_value = 12
        wired.m.add_favorite.side_effect = wired.m.FavoriteCapReached()
        response, body = _call(wired, FAVORITE, method="PUT")
        assert response["statusCode"] == 409
        assert body == {"message": "You have reached the limit of 12 favorites. Remove a favorite to add another."}
        wired.m.log_action.assert_not_called()

    def test_a_missing_and_an_unreadable_asset_get_the_same_404(self, wired):
        wired.asset = None
        missing, missing_body = _call(wired, FAVORITE, method="PUT")
        wired.asset = dict(ASSET_ROW)
        _deny_asset(wired)
        unreadable, unreadable_body = _call(wired, FAVORITE, method="PUT")
        assert missing["statusCode"] == unreadable["statusCode"] == 404
        assert missing_body == unreadable_body == {"message": "Asset not found"}
        wired.m.add_favorite.assert_not_called()

    def test_an_archived_asset_cannot_be_added_and_answers_like_a_missing_one(self, wired):
        """An archived asset has no live row (it moved to `<db>#deleted`): adding it is the same 404."""
        wired.asset = None
        response, body = _call(wired, FAVORITE, method="PUT")
        assert response["statusCode"] == 404 and body == {"message": "Asset not found"}
        wired.m.add_favorite.assert_not_called()

    def test_the_verdict_is_reached_before_existence_for_a_missing_asset(self, wired):
        wired.asset = None
        _call(wired, FAVORITE, method="PUT")
        assert wired.enforcer.return_value.enforce.call_count == 1
        assert wired.enforcer.return_value.enforce.call_args.args[1] == "GET"

    def test_tier_one_denial_is_403_and_reads_nothing(self, wired):
        wired.enforcer.return_value.enforceAPI.return_value = False
        response, _body = _call(wired, FAVORITE, method="PUT")
        assert response["statusCode"] == 403
        wired.m._get_asset.assert_not_called()
        wired.m.add_favorite.assert_not_called()

    def test_a_failed_write_is_a_500_and_not_audited(self, wired):
        wired.m.add_favorite.side_effect = wired.m.FavoriteWriteError("conflict")
        response, _body = _call(wired, FAVORITE, method="PUT")
        assert response["statusCode"] == 500
        wired.m.log_action.assert_not_called()

    def test_the_add_is_audited_as_favoriteAdd(self, wired):
        _call(wired, FAVORITE, method="PUT")
        assert wired.m.log_action.call_args.args[1] == "favoriteAdd"
        assert wired.m.log_action.call_args.kwargs["asset_id"] == ASSET

    def test_bad_ids_are_a_400(self, wired):
        event = _event(FAVORITE, None, "PUT")
        event["pathParameters"]["assetId"] = "a#b"
        response = wired.m.lambda_handler(event, None)
        assert response["statusCode"] == 400
        wired.m.add_favorite.assert_not_called()

    def test_a_method_the_route_does_not_have_is_refused(self, wired):
        response, _body = _call(wired, FAVORITE, method="POST")
        assert response["statusCode"] == 400


@pytest.mark.unit
class TestRemove:
    def test_removes_for_the_authenticated_caller(self, wired):
        response, body = _call(wired, FAVORITE, method="DELETE")
        assert response["statusCode"] == 200
        assert body["isFavorite"] is False and body["changed"] is True and body["message"] == "Favorite removed"
        assert wired.m.remove_favorite.call_args.args == ("test-user", DB, ASSET)

    def test_a_repeat_is_success(self, wired):
        wired.m.remove_favorite.return_value = False
        response, body = _call(wired, FAVORITE, method="DELETE")
        assert response["statusCode"] == 200 and body["changed"] is False and body["message"] == "Not a favorite"

    def test_a_caller_who_lost_read_access_can_still_remove_their_own_favorite(self, wired):
        _deny_asset(wired)
        response, body = _call(wired, FAVORITE, method="DELETE")
        assert response["statusCode"] == 200 and body["isFavorite"] is False and body["changed"] is True
        assert wired.m.remove_favorite.call_args.args == ("test-user", DB, ASSET)

    def test_a_remove_reads_nothing_of_the_asset_and_makes_no_tier_two_check(self, wired):
        _call(wired, FAVORITE, method="DELETE")
        wired.m._get_asset.assert_not_called()
        wired.enforcer.return_value.enforce.assert_not_called()

    def test_the_answer_does_not_depend_on_the_asset_existing_or_being_readable(self, wired):
        answers = []
        for asset, readable in ((dict(ASSET_ROW), True), (dict(ASSET_ROW), False), (None, True)):
            wired.asset = asset
            wired.enforcer.return_value.enforce.return_value = readable
            wired.m.remove_favorite.return_value = False
            response, body = _call(wired, FAVORITE, method="DELETE")
            answers.append((response["statusCode"], body))
        assert answers[0] == answers[1] == answers[2] and answers[0][0] == 200

    def test_only_the_callers_own_row_is_named(self, wired):
        wired.user = "carol"
        _call(wired, FAVORITE, method="DELETE")
        assert wired.m.remove_favorite.call_args.args[0] == "carol"

    def test_a_favorite_of_an_archived_or_deleted_asset_can_be_removed(self, wired):
        wired.asset = None  # no live row, the verdict (allowed on the request's ids) still applies
        response, body = _call(wired, FAVORITE, method="DELETE")
        assert response["statusCode"] == 200 and body["changed"] is True
        assert wired.m.remove_favorite.call_args.args == ("test-user", DB, ASSET)

    def test_the_remove_is_audited_as_favoriteRemove(self, wired):
        _call(wired, FAVORITE, method="DELETE")
        assert wired.m.log_action.call_args.args[1] == "favoriteRemove"


@pytest.mark.unit
class TestList:
    def _setup(self, state, pairs, readable=None):
        state.table.query.return_value = {"Items": [_fav_row(*p) for p in pairs]}
        state.assets = {p: _asset_row(*p, name=f"name-{p[1]}") for p in (readable if readable is not None else pairs)}

    def test_lists_the_callers_favorites_joined_with_the_asset(self, wired):
        self._setup(wired, [("db1", "asset1"), ("db1", "asset2"), ("db2", "asset3")])
        response, body = _call(wired, LIST, asset=False)
        assert response["statusCode"] == 200
        assert [(i["databaseId"], i["assetId"], i["assetName"]) for i in body["Items"]] == [
            ("db1", "asset1", "name-asset1"), ("db1", "asset2", "name-asset2"), ("db2", "asset3", "name-asset3")]
        assert all(i["entityType"] == "asset" and i["addedAt"] for i in body["Items"])
        assert "metrics" not in body["Items"][0] and "NextToken" not in body

    def test_assets_with_a_dot_or_a_space_in_the_id_are_listed_and_paged(self, wired):
        pairs = [("db1", "c8.dot.1"), ("db1", "c8 sp 1"), ("db1", "plain1")]
        self._setup(wired, pairs)
        wired.table.query.return_value["LastEvaluatedKey"] = {"userId": "test-user", "fav": "A#db1#plain1"}
        _r, body = _call(wired, LIST, asset=False)
        assert [i["assetId"] for i in body["Items"]] == ["c8.dot.1", "c8 sp 1", "plain1"]
        self._setup(wired, [("db1", "c8 sp 2")])
        _call(wired, LIST, {"startingToken": body["NextToken"]}, asset=False)
        assert wired.table.query.call_args.kwargs["ExclusiveStartKey"] == {"userId": "test-user", "fav": "A#db1#plain1"}

    def test_a_really_malformed_key_is_still_skipped(self, wired):
        wired.table.query.return_value = {"Items": [
            {"userId": "test-user", "fav": "A#d b#asset1", "addedAt": "x"}, _fav_row("db1", "c8.dot.1")]}
        wired.assets = {("db1", "c8.dot.1"): _asset_row("db1", "c8.dot.1")}
        _r, body = _call(wired, LIST, asset=False)
        assert [i["assetId"] for i in body["Items"]] == ["c8.dot.1"]

    def test_the_query_is_the_callers_own_partition_and_asset_keys(self, wired):
        self._setup(wired, [])
        wired.user = "carol"
        _call(wired, LIST, {"maxItems": "25"}, asset=False)
        kwargs = wired.table.query.call_args.kwargs
        condition = kwargs["KeyConditionExpression"].get_expression()
        assert condition["operator"] == "AND"
        left, right = condition["values"]
        assert left.get_expression()["values"][1] == "carol"
        assert right.get_expression()["operator"] == "begins_with" and right.get_expression()["values"][1] == "A#"
        assert kwargs["Limit"] == 25

    def test_a_database_filter_narrows_the_key_prefix(self, wired):
        self._setup(wired, [])
        _call(wired, LIST, {"databaseId": "db2"}, asset=False)
        condition = wired.table.query.call_args.kwargs["KeyConditionExpression"].get_expression()
        assert condition["values"][1].get_expression()["values"][1] == "A#db2#"

    def test_archived_deleted_and_unreadable_rows_are_omitted_without_a_trace(self, wired):
        pairs = [("db1", "asset1"), ("db1", "asset2"), ("db1", "asset3"), ("db1", "asset4")]
        self._setup(wired, pairs, readable=[("db1", "asset1"), ("db1", "asset3"), ("db1", "asset4")])
        wired.enforcer.return_value.enforce.side_effect = lambda obj, action: obj.get("assetId") != "asset3"
        response, body = _call(wired, LIST, asset=False)
        assert [i["assetId"] for i in body["Items"]] == ["asset1", "asset4"]
        assert "asset2" not in response["body"] and "asset3" not in response["body"]

    def test_every_row_passes_the_asset_read_check(self, wired):
        self._setup(wired, [("db1", "asset1"), ("db1", "asset2")])
        _call(wired, LIST, asset=False)
        calls = wired.enforcer.return_value.enforce.call_args_list
        assert len(calls) == 2
        first, second = calls
        assert (first.args[1], second.args[1]) == ("GET", "GET")
        assert (first.args[0]["assetId"], second.args[0]["assetId"]) == ("asset1", "asset2")
        assert first.args[0]["object__type"] == "asset" and second.args[0]["object__type"] == "asset"

    def test_a_short_page_with_a_token_is_allowed(self, wired):
        self._setup(wired, [("db1", "asset1")], readable=[])
        wired.table.query.return_value["LastEvaluatedKey"] = {"userId": "test-user", "fav": "A#db1#asset1"}
        response, body = _call(wired, LIST, asset=False)
        assert response["statusCode"] == 200 and body["Items"] == [] and body["NextToken"]

    def test_the_token_resumes_the_same_users_listing(self, wired):
        self._setup(wired, [("db1", "asset1")])
        wired.table.query.return_value["LastEvaluatedKey"] = {"userId": "test-user", "fav": "A#db1#asset1"}
        _r, first = _call(wired, LIST, asset=False)
        self._setup(wired, [("db1", "asset2")])
        _call(wired, LIST, {"startingToken": first["NextToken"]}, asset=False)
        assert wired.table.query.call_args.kwargs["ExclusiveStartKey"] == {"userId": "test-user", "fav": "A#db1#asset1"}

    def test_a_token_of_another_user_or_out_of_scope_is_refused(self, wired):
        forged = wired.m.issue_token({"userId": "someone-else", "fav": "A#db1#asset1"}, purpose="favorites")
        response, body = _call(wired, LIST, {"startingToken": forged}, asset=False)
        assert response["statusCode"] == 400 and "Invalid pagination token" in body["message"]
        outside = wired.m.issue_token({"userId": "test-user", "fav": "F#db1#asset1#/x"}, purpose="favorites")
        response, _body = _call(wired, LIST, {"startingToken": outside}, asset=False)
        assert response["statusCode"] == 400
        wrong_purpose = wired.m.issue_token({"userId": "test-user", "fav": "A#db1#asset1"}, purpose="metricsFiles")
        response, _body = _call(wired, LIST, {"startingToken": wrong_purpose}, asset=False)
        assert response["statusCode"] == 400
        wired.table.query.assert_not_called()

    def test_a_token_for_a_database_filter_cannot_widen_it(self, wired):
        token = wired.m.issue_token({"userId": "test-user", "fav": "A#db1#asset1"}, purpose="favorites")
        response, _body = _call(wired, LIST, {"startingToken": token, "databaseId": "db2"}, asset=False)
        assert response["statusCode"] == 400

    def test_only_the_asset_entity_type_is_accepted(self, wired):
        for value in ("file", "all", "FAVORITE"):
            response, body = _call(wired, LIST, {"entityType": value}, asset=False)
            assert response["statusCode"] == 400, value
        response, _b = _call(wired, LIST, {"entityType": "asset"}, asset=False)
        assert response["statusCode"] == 200

    def test_the_page_size_is_bounded(self, wired):
        for value in ("0", "101", "-1", "x"):
            response, _b = _call(wired, LIST, {"maxItems": value}, asset=False)
            assert response["statusCode"] == 400, value
        self._setup(wired, [])
        response, _b = _call(wired, LIST, {"maxItems": "100"}, asset=False)
        assert response["statusCode"] == 200

    def test_a_malformed_database_filter_is_a_400(self, wired):
        response, _b = _call(wired, LIST, {"databaseId": "a#b"}, asset=False)
        assert response["statusCode"] == 400

    def test_metrics_are_included_only_when_asked(self, wired):
        self._setup(wired, [("db1", "asset1")])
        _r, without = _call(wired, LIST, asset=False)
        _r, with_metrics = _call(wired, LIST, {"includeMetrics": "true"}, asset=False)
        assert "metrics" not in without["Items"][0]
        assert with_metrics["Items"][0]["metrics"] == {"fav": {"count": 2}}
        wired.m.asset_metrics_for.assert_called_once_with([("db1", "asset1")])

    def test_a_failed_metrics_read_is_an_error_not_a_listing_without_metrics(self, wired):
        self._setup(wired, [("db1", "asset1")])
        wired.m.asset_metrics_for.side_effect = wired.m.UsageMetricsReadError("down")
        response, body = _call(wired, LIST, {"includeMetrics": "true"}, asset=False)
        assert response["statusCode"] == 500 and "Items" not in body

    def test_a_failed_favorites_read_is_an_error_not_an_empty_list(self, wired):
        wired.table.query.side_effect = RuntimeError("throttled")
        response, body = _call(wired, LIST, asset=False)
        assert response["statusCode"] == 500 and "Items" not in body

    def test_a_failed_asset_read_is_an_error_not_an_empty_list(self, wired):
        self._setup(wired, [("db1", "asset1")])
        wired.m.dynamodb.batch_get_item.side_effect = RuntimeError("throttled")
        response, body = _call(wired, LIST, asset=False)
        assert response["statusCode"] == 500 and "Items" not in body

    def test_asset_keys_left_unprocessed_are_retried_then_an_error(self, wired, monkeypatch):
        slept = []
        # monkeypatch restores it: the handler's `time` is the real time module, shared by every test in the worker.
        monkeypatch.setattr(wired.m.time, "sleep", lambda seconds: slept.append(MagicMock(args=(seconds,))))
        self._setup(wired, [("db1", "asset1")])
        name = wired.m.asset_table_name
        wired.m.dynamodb.batch_get_item.side_effect = None
        wired.m.dynamodb.batch_get_item.return_value = {
            "Responses": {name: []}, "UnprocessedKeys": {name: {"Keys": [{"databaseId": "db1", "assetId": "asset1"}]}}}
        response, _body = _call(wired, LIST, asset=False)
        assert response["statusCode"] == 500
        assert wired.m.dynamodb.batch_get_item.call_count == wired.m.BATCH_GET_RETRIES
        assert [c.args[0] for c in slept] == [wired.m.BATCH_RETRY_SLEEP_SECONDS, 2 * wired.m.BATCH_RETRY_SLEEP_SECONDS]

    def test_the_cost_is_one_query_and_one_batch_read_per_page(self, wired):
        self._setup(wired, [("db1", f"asset{n:03d}") for n in range(100)])
        _call(wired, LIST, {"maxItems": "100"}, asset=False)
        assert wired.table.query.call_count == 1 and wired.m.dynamodb.batch_get_item.call_count == 1

    def test_other_users_rows_are_never_read_or_named(self, wired):
        self._setup(wired, [("db1", "asset1")])
        response, _body = _call(wired, LIST, asset=False)
        assert "userId" not in response["body"] and "test-user" not in response["body"]

    def test_the_read_is_audited_without_names(self, wired):
        self._setup(wired, [("db1", "asset1")])
        _call(wired, LIST, {"maxItems": "10"}, asset=False)
        call = wired.m.log_action.call_args
        assert call.args[1] == "favoriteList" and call.kwargs["item_count"] == 1
        assert "assetName" not in json.dumps(call.kwargs, default=str)

    def test_tier_one_denial_is_403_and_reads_nothing(self, wired):
        wired.enforcer.return_value.enforceAPI.return_value = False
        response, _body = _call(wired, LIST, asset=False)
        assert response["statusCode"] == 403
        wired.table.query.assert_not_called()

    def test_another_method_is_refused(self, wired):
        response, _body = _call(wired, LIST, method="POST", asset=False)
        assert response["statusCode"] == 400


@pytest.mark.unit
class TestRealPagingToken:
    """The sealed token of common/pagingToken.py end to end: user, route and query bound, tamper evident."""

    @pytest.fixture
    def sealed(self, wired):
        from common import pagingToken
        wired.m.issue_token = pagingToken.issue_token
        wired.m.read_token = pagingToken.read_token
        wired.m.bind_request = pagingToken.bind_request
        wired.table.query.return_value = {
            "Items": [_fav_row("db1", "asset1")], "LastEvaluatedKey": {"userId": "test-user", "fav": "A#db1#asset1"}}
        wired.assets = {("db1", "asset1"): _asset_row("db1", "asset1")}
        return wired

    def _first(self, state, query=None):
        _r, body = _call(state, LIST, query, asset=False)
        return body["NextToken"]

    def test_a_token_resumes_for_the_same_user_and_query(self, sealed):
        token = self._first(sealed)
        sealed.table.query.return_value = {"Items": []}
        response, _body = _call(sealed, LIST, {"startingToken": token}, asset=False)
        assert response["statusCode"] == 200
        assert sealed.table.query.call_args.kwargs["ExclusiveStartKey"] == {"userId": "test-user", "fav": "A#db1#asset1"}

    def test_the_token_reveals_nothing(self, sealed):
        from tests.pagingTokenAssertions import assert_token_reveals_nothing
        assert_token_reveals_nothing(self._first(sealed), "test-user", "asset1", "db1")

    def test_a_tampered_token_is_refused(self, sealed):
        token = self._first(sealed)
        flipped = token[:-3] + ("A" if token[-3] != "A" else "B") + token[-2:]
        response, _body = _call(sealed, LIST, {"startingToken": flipped}, asset=False)
        assert response["statusCode"] == 400

    def test_a_token_of_another_user_is_refused(self, sealed):
        token = self._first(sealed)
        sealed.user = "mallory"
        response, _body = _call(sealed, LIST, {"startingToken": token}, asset=False)
        assert response["statusCode"] == 400

    def test_a_token_with_a_changed_database_filter_is_refused(self, sealed):
        token = self._first(sealed)
        response, _body = _call(sealed, LIST, {"startingToken": token, "databaseId": "db1"}, asset=False)
        assert response["statusCode"] == 400

    def test_a_token_from_the_metrics_listing_is_refused(self, sealed):
        from common import pagingToken
        with_binding = {"u": "test-user", "m": "GET", "p": LIST, "q": {}}
        pagingToken._state["binding"] = with_binding
        foreign = pagingToken.issue_token({"userId": "test-user", "fav": "A#db1#asset1"}, purpose="metricsFiles")
        response, _body = _call(sealed, LIST, {"startingToken": foreign}, asset=False)
        assert response["statusCode"] == 400


@pytest.mark.unit
class TestSwitchAndBusy:
    def test_with_the_switch_off_every_route_answers_404_and_reads_nothing(self, wired):
        wired.m.usage_metrics_enabled.return_value = False
        for path, method, asset in ((FAVORITE, "PUT", True), (FAVORITE, "DELETE", True), (LIST, "GET", False)):
            response, body = _call(wired, path, method=method, asset=asset)
            assert response["statusCode"] == 404 and body == {"message": "Not found"}, (path, method)
        wired.m.add_favorite.assert_not_called()
        wired.m.remove_favorite.assert_not_called()
        wired.table.query.assert_not_called()
        wired.enforcer.return_value.enforce.assert_not_called()

    def test_with_the_switch_off_a_denied_and_a_missing_asset_still_look_the_same(self, wired):
        wired.m.usage_metrics_enabled.return_value = False
        _deny_asset(wired)
        denied, _b = _call(wired, FAVORITE, method="PUT")
        wired.asset = None
        missing, _b = _call(wired, FAVORITE, method="PUT")
        assert denied["statusCode"] == missing["statusCode"] == 404

    def test_a_busy_add_is_429_with_retry_after_and_is_not_audited(self, wired):
        wired.m.add_favorite.side_effect = wired.m.FavoriteBusy("conflict")
        response, body = _call(wired, FAVORITE, method="PUT")
        assert response["statusCode"] == 429
        assert response["headers"]["Retry-After"] == wired.m.BUSY_RETRY_AFTER_SECONDS == "2"
        assert "Try again" in body["message"]
        wired.m.log_action.assert_not_called()

    def test_a_busy_remove_is_429_too(self, wired):
        wired.m.remove_favorite.side_effect = wired.m.FavoriteBusy("conflict")
        response, _body = _call(wired, FAVORITE, method="DELETE")
        assert response["statusCode"] == 429 and response["headers"]["Retry-After"] == "2"

    def test_a_failed_write_that_is_not_busy_stays_a_500(self, wired):
        wired.m.add_favorite.side_effect = wired.m.FavoriteWriteError("denied")
        response, _body = _call(wired, FAVORITE, method="PUT")
        assert response["statusCode"] == 500 and "Retry-After" not in response["headers"]
