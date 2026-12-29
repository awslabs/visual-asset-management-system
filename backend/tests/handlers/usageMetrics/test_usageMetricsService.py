# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The usage metrics read API: GET .../metrics and GET .../metrics/files."""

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
os.environ.setdefault("USAGE_METRICS_STORAGE_TABLE_NAME", "usageMetricsStorageTable")

_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "handlers", "usageMetrics",
                     "usageMetricsService.py")
DB, ASSET = "db1", "asset1"
ASSET_ROW = {"databaseId": DB, "assetId": ASSET, "assetName": "Pump", "assetType": ".glb", "tags": []}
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
            spec = importlib.util.spec_from_file_location("usageMetricsService_under_test", os.path.abspath(_PATH))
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


def _event(path, query=None, method="GET"):
    return {
        "resource": path, "path": path, "httpMethod": method, "headers": {},
        "pathParameters": {"databaseId": DB, "assetId": ASSET},
        "queryStringParameters": query,
        "requestContext": {"http": {"path": path, "method": method},
                           "identity": {"sourceIp": "10.0.0.7"}, "path": path, "httpMethod": method},
        "body": None,
    }


METRICS = f"/database/{DB}/assets/{ASSET}/metrics"
FILES = f"/database/{DB}/assets/{ASSET}/metrics/files"


@pytest.fixture
def wired(monkeypatch):
    monkeypatch.setenv("USAGE_METRICS_ENABLED", "true")
    m = _load()
    table = MagicMock()
    enforcer = MagicMock()
    enforcer.return_value.enforceAPI.return_value = True
    enforcer.return_value.enforce.return_value = True
    state = types.SimpleNamespace(m=m, table=table, enforcer=enforcer, asset=dict(ASSET_ROW))
    m.CasbinEnforcer = enforcer
    m.request_to_claims = MagicMock(return_value={"tokens": ["test-user"], "roles": []})
    m.bind_request = MagicMock()
    m.metrics_table = MagicMock(return_value=table)
    favorites = MagicMock()
    favorites.get_item.return_value = {}
    state.favorites = favorites
    m.favorites_table = MagicMock(return_value=favorites)
    m._get_asset = MagicMock(side_effect=lambda db, asset: state.asset)
    m.log_action = MagicMock()
    m.issue_token = MagicMock(side_effect=lambda cursor, purpose="list": f"{purpose}:{json.dumps(cursor)}")

    def read_token(token, purpose="list"):
        label, _, payload = token.partition(":")
        if label != purpose:
            raise m.InvalidPagingTokenError()
        return json.loads(payload)
    m.read_token = read_token
    return state


def _call(state, path, query=None, method="GET"):
    response = state.m.lambda_handler(_event(path, query, method), None)
    return response, (json.loads(response["body"]) if response.get("body") else {})


def _allow(state, tier2_get=True, put=True):
    def enforce(obj, action):
        return {"GET": tier2_get, "PUT": put}.get(action, False)
    state.enforcer.return_value.enforce.side_effect = enforce


@pytest.mark.unit
class TestSwitchOff:
    @pytest.mark.parametrize("path", [METRICS, FILES])
    @pytest.mark.parametrize("value", ["false", ""])
    def test_with_the_switch_off_both_routes_answer_404_and_read_nothing(self, wired, monkeypatch, path, value):
        monkeypatch.setenv("USAGE_METRICS_ENABLED", value)
        response, body = _call(wired, path)
        assert response["statusCode"] == 404
        assert body == {"message": "Not found"}
        wired.table.get_item.assert_not_called()
        wired.table.query.assert_not_called()


@pytest.mark.unit
class TestAssetMetrics:
    def test_an_asset_with_no_row_reads_zero_for_every_metric(self, wired):
        wired.table.get_item.return_value = {}
        response, body = _call(wired, METRICS)
        assert response["statusCode"] == 200
        assert set(body["metrics"]) == {"dl", "dlViewer", "ul", "wf", "fav"}
        assert body["metrics"]["dl"] == {"count": 0, "fileCount": 0}
        assert body["metrics"]["ul"] == {"count": 0}
        assert "lastAt" not in body["metrics"]["dl"]

    def test_the_stored_counters_are_returned_by_metric_id(self, wired):
        wired.table.get_item.return_value = {"Item": {
            "dlCount": 7, "dlFileCount": 31, "lastDlAt": "2026-12-26T00:00:00.000Z", "lastDlBy": "alice",
            "ulCount": 2, "wfCount": 3, "favCount": 4}}
        _response, body = _call(wired, METRICS)
        metrics = body["metrics"]
        assert metrics["dl"]["count"] == 7 and metrics["dl"]["fileCount"] == 31
        assert metrics["dl"]["lastAt"] == "2026-12-26T00:00:00.000Z"
        assert metrics["ul"]["count"] == 2 and metrics["wf"]["count"] == 3 and metrics["fav"]["count"] == 4

    def test_the_actor_is_shown_to_a_caller_who_can_edit_the_asset(self, wired):
        wired.table.get_item.return_value = {"Item": {"dlCount": 1, "lastDlAt": "2026-12-26T00:00:00.000Z",
                                                      "lastDlBy": "alice"}}
        _allow(wired, put=True)
        _r, body = _call(wired, METRICS)
        assert body["metrics"]["dl"]["lastBy"] == "alice"

    def test_the_actor_is_left_out_for_a_read_only_caller(self, wired):
        wired.table.get_item.return_value = {"Item": {"dlCount": 1, "lastDlAt": "2026-12-26T00:00:00.000Z",
                                                      "lastDlBy": "alice"}}
        _allow(wired, put=False)
        response, body = _call(wired, METRICS)
        assert response["statusCode"] == 200
        assert "lastBy" not in body["metrics"]["dl"] and "alice" not in response["body"]

    def test_tier_one_denial_is_403_and_reads_nothing(self, wired):
        wired.enforcer.return_value.enforceAPI.return_value = False
        response, body = _call(wired, METRICS)
        assert response["statusCode"] == 403
        wired.table.get_item.assert_not_called()

    def test_a_missing_and_an_unreadable_asset_get_the_same_404(self, wired):
        wired.asset = None
        missing, missing_body = _call(wired, METRICS)
        wired.asset = dict(ASSET_ROW)
        _allow(wired, tier2_get=False)
        unreadable, unreadable_body = _call(wired, METRICS)
        assert missing["statusCode"] == unreadable["statusCode"] == 404
        assert missing_body == unreadable_body == {"message": "Asset not found"}
        wired.table.get_item.assert_not_called()

    def test_the_read_is_audited_as_metricsRead(self, wired):
        wired.table.get_item.return_value = {}
        _call(wired, METRICS)
        assert wired.m.log_action.call_args.args[1] == "metricsRead"

    def test_a_failed_counter_read_is_an_error_not_zeros(self, wired):
        wired.table.get_item.side_effect = RuntimeError("table unavailable")
        response, body = _call(wired, METRICS)
        assert response["statusCode"] == 500
        assert "metrics" not in body

    def test_another_method_is_refused(self, wired):
        response, _b = _call(wired, METRICS, method="POST")
        assert response["statusCode"] == 400

    def test_is_favorite_is_false_without_a_row_of_the_caller(self, wired):
        wired.table.get_item.return_value = {}
        _r, body = _call(wired, METRICS)
        assert body["isFavorite"] is False

    def test_is_favorite_is_true_for_the_callers_own_row_only(self, wired):
        wired.table.get_item.return_value = {}
        wired.favorites.get_item.return_value = {"Item": {"userId": "test-user", "fav": "A#db1#asset1"}}
        _r, body = _call(wired, METRICS)
        assert body["isFavorite"] is True
        # One read, keyed by the caller's own id and this asset: another user's row is never read.
        assert wired.favorites.get_item.call_count == 1
        assert wired.favorites.get_item.call_args.kwargs["Key"] == {"userId": "test-user", "fav": "A#db1#asset1"}
        wired.favorites.query.assert_not_called()

    def test_the_flag_never_names_another_user_or_the_favorite_count_source(self, wired):
        wired.table.get_item.return_value = {"Item": {"favCount": 9}}
        wired.favorites.get_item.return_value = {"Item": {"userId": "test-user", "fav": "A#db1#asset1"}}
        response, body = _call(wired, METRICS)
        assert set(body) == {"databaseId", "assetId", "metrics", "isFavorite"}
        assert body["metrics"]["fav"]["count"] == 9

    def test_an_unreadable_asset_reads_no_favorite_and_has_the_same_404(self, wired):
        wired.asset = dict(ASSET_ROW)
        _allow(wired, tier2_get=False)
        response, body = _call(wired, METRICS)
        assert response["statusCode"] == 404 and body == {"message": "Asset not found"}
        wired.favorites.get_item.assert_not_called()

    def test_a_failed_favorite_read_is_unknown_not_false_and_keeps_the_counters(self, wired):
        wired.table.get_item.return_value = {"Item": {"dlCount": 7}}
        wired.favorites.get_item.side_effect = RuntimeError("favorites unavailable")
        response, body = _call(wired, METRICS)
        assert response["statusCode"] == 200
        assert body["isFavorite"] is None
        assert body["metrics"]["dl"]["count"] == 7

    def test_a_failed_favorite_read_is_logged_without_its_text(self, wired):
        wired.table.get_item.return_value = {}
        wired.favorites.get_item.side_effect = RuntimeError("secret detail")
        with patch.object(wired.m.logger, "warning") as warning:
            _call(wired, METRICS)
        assert warning.called
        assert "secret detail" not in warning.call_args.args[0]

    def test_a_failed_counter_read_is_still_an_error_with_a_working_favorite_read(self, wired):
        wired.table.get_item.side_effect = RuntimeError("table unavailable")
        wired.favorites.get_item.return_value = {"Item": {"userId": "test-user", "fav": "A#db1#asset1"}}
        response, body = _call(wired, METRICS)
        assert response["statusCode"] == 500
        assert "metrics" not in body and "isFavorite" not in body

    def test_the_asset_row_key_is_the_one_the_aggregator_writes(self, wired):
        wired.table.get_item.return_value = {}
        _call(wired, METRICS)
        assert wired.table.get_item.call_args.kwargs["Key"] == {"pk": "A#db1#asset1", "sk": "#A"}


@pytest.mark.unit
class TestArchivedAsset:
    """An archived asset has no live row (it moved to `<db>#deleted`): both metrics routes answer the same 404
    as for a missing asset and read no counters; its rows stay and show again after unarchive."""

    @pytest.mark.parametrize("path", [METRICS, FILES])
    def test_an_archived_asset_answers_404_and_reads_no_counters(self, wired, path):
        wired.asset = None
        response, body = _call(wired, path)
        assert response["statusCode"] == 404 and body == {"message": "Asset not found"}
        wired.table.get_item.assert_not_called()
        wired.table.query.assert_not_called()


@pytest.mark.unit
class TestFileMetrics:
    def _rows(self):
        return [
            {"pk": "A#db1#asset1", "sk": "F#/a.glb", "dlCount": 3, "lastDlAt": "2026-12-26T00:00:00.000Z",
             "lastDlBy": "alice"},
            {"pk": "A#db1#asset1", "sk": "F#sha256:" + "ab" * 32, "dlViewerCount": 1},
        ]

    def test_rows_are_listed_with_their_path_and_metrics(self, wired):
        wired.table.query.return_value = {"Items": self._rows()}
        _allow(wired, put=False)
        response, body = _call(wired, FILES)
        assert response["statusCode"] == 200
        first, second = body["Items"]
        assert first["filePath"] == "/a.glb" and first["metrics"]["dl"]["count"] == 3
        assert "lastBy" not in first["metrics"]["dl"]
        assert second["filePath"] is None and second["pathHash"] == "ab" * 32
        assert second["metrics"]["dlViewer"]["count"] == 1
        assert "NextToken" not in body or body["NextToken"] is None

    def test_the_query_is_this_assets_file_rows_only(self, wired):
        wired.table.query.return_value = {"Items": []}
        _call(wired, FILES, {"prefix": "scans/", "maxItems": "25"})
        kwargs = wired.table.query.call_args.kwargs
        assert kwargs["Limit"] == 25
        equals, begins = kwargs["KeyConditionExpression"].get_expression()["values"]
        assert equals.get_expression()["values"][1] == "A#db1#asset1"
        assert begins.get_expression()["values"][1] == "F#/scans/"

    def test_the_actor_is_shown_on_rows_to_an_editor(self, wired):
        wired.table.query.return_value = {"Items": self._rows()}
        _allow(wired, put=True)
        _r, body = _call(wired, FILES)
        assert body["Items"][0]["metrics"]["dl"]["lastBy"] == "alice"

    def test_rows_without_a_file_are_listed_as_recorded(self, wired):
        """The handler reads only the counters table (never the bucket): a row is listed as recorded. A
        permanent delete removes its rows and a move re-keys them (common/usageMetricsLifecycle.py);
        only a row from before that change can name a file that is gone, until the reconcile tool
        removes it."""
        wired.table.query.return_value = {"Items": [
            {"pk": "A#db1#asset1", "sk": "F#/deleted/old.glb", "dlCount": 2}]}
        response, body = _call(wired, FILES)
        assert response["statusCode"] == 200
        assert [item["filePath"] for item in body["Items"]] == ["/deleted/old.glb"]
        assert body["Items"][0]["metrics"]["dl"]["count"] == 2

    def test_rows_of_archived_files_are_left_out_and_the_page_is_refilled(self, wired):
        archived = {"pk": "A#db1#asset1", "sk": "F#/old.glb", "dlCount": 9, "archived": True}
        live = {"pk": "A#db1#asset1", "sk": "F#/live.glb", "dlCount": 1}
        wired.table.query.side_effect = [
            {"Items": [archived], "LastEvaluatedKey": {"pk": "A#db1#asset1", "sk": "F#/old.glb"}},
            {"Items": [live]},
        ]
        response, body = _call(wired, FILES, {"maxItems": "1"})
        assert response["statusCode"] == 200
        assert [item["filePath"] for item in body["Items"]] == ["/live.glb"]
        assert wired.table.query.call_count == 2
        assert wired.table.query.call_args.kwargs["ExclusiveStartKey"]["sk"] == "F#/old.glb"

    def test_redirect_markers_of_moved_files_are_never_listed(self, wired):
        marker = {"pk": "A#db1#asset1", "sk": "F#/old.glb", "movedTo": "F#/new.glb", "movedAt": "2026-12-26T00:00:00.000Z",
                  "expiresAt": 1}
        live = {"pk": "A#db1#asset1", "sk": "F#/new.glb", "dlCount": 3}
        wired.table.query.return_value = {"Items": [marker, live]}
        response, body = _call(wired, FILES)
        assert response["statusCode"] == 200
        assert [item["filePath"] for item in body["Items"]] == ["/new.glb"]

    def test_a_page_of_only_archived_rows_still_carries_the_token_for_the_rest(self, wired):
        archived = {"pk": "A#db1#asset1", "sk": "F#/old.glb", "archived": True}
        wired.table.query.return_value = {
            "Items": [archived], "LastEvaluatedKey": {"pk": "A#db1#asset1", "sk": "F#/old.glb"}}
        _r, body = _call(wired, FILES, {"maxItems": "1"})
        assert body["Items"] == [] and body["NextToken"]
        assert wired.table.query.call_count == 5

    def test_a_failed_row_read_is_an_error_not_an_empty_page(self, wired):
        wired.table.query.side_effect = RuntimeError("table unavailable")
        response, body = _call(wired, FILES)
        assert response["statusCode"] == 500
        assert "Items" not in body

    def test_a_next_page_token_is_issued_and_accepted(self, wired):
        wired.table.query.return_value = {"Items": self._rows(), "LastEvaluatedKey": {
            "pk": "A#db1#asset1", "sk": "F#/a.glb"}}
        _r, body = _call(wired, FILES)
        token = body["NextToken"]
        assert token.startswith("metricsFiles:")
        wired.table.query.return_value = {"Items": []}
        response, _b = _call(wired, FILES, {"startingToken": token})
        assert response["statusCode"] == 200
        assert wired.table.query.call_args.kwargs["ExclusiveStartKey"] == {
            "pk": "A#db1#asset1", "sk": "F#/a.glb"}

    def test_a_token_for_another_listing_is_refused(self, wired):
        response, body = _call(wired, FILES, {"startingToken": 'list:{"pk": "A#db1#asset1", "sk": "F#/a"}'})
        assert response["statusCode"] == 400
        wired.table.query.assert_not_called()

    def test_a_token_that_points_outside_the_asset_is_refused(self, wired):
        token = 'metricsFiles:' + json.dumps({"pk": "A#db1#other", "sk": "F#/a"})
        response, _b = _call(wired, FILES, {"startingToken": token})
        assert response["statusCode"] == 400
        wired.table.query.assert_not_called()

    @pytest.mark.parametrize("query", [{"maxItems": "0"}, {"maxItems": "5000"}, {"maxItems": "x"}])
    def test_a_bad_page_size_is_a_400(self, wired, query):
        response, _b = _call(wired, FILES, query)
        assert response["statusCode"] == 400
        wired.table.query.assert_not_called()

    def test_an_unreadable_asset_is_the_same_404(self, wired):
        _allow(wired, tier2_get=False)
        response, body = _call(wired, FILES)
        assert response["statusCode"] == 404 and body == {"message": "Asset not found"}
        wired.table.query.assert_not_called()
