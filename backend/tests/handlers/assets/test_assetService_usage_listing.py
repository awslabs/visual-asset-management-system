# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""`favoritesOnly` and `includeMetrics` on the asset list routes (#3103, slice 3b).

The rules live in common/assetListUsage.py; assetService only parses the two parameters, picks the page source
and attaches the usage fields. The suites below load the real module by path (usageMetricsHarness) and drive
it with doubles for the favorites table, the asset table and the counter reads, and drive both list routes of
assetService through handle_get_request.
"""

import importlib.util
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.tests import usageMetricsHarness
from backend.tests.handlers.assets.test_assetService_history import _load

usageMetricsHarness.load_common()

_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "common",
                                     "assetListUsage.py"))


def _load_usage():
    """The real module by path, registered as the name assetService imports it by."""
    existing = sys.modules.get("common.assetListUsage")
    if existing is not None and getattr(existing, "__asset_list_usage_real__", False):
        return existing
    spec = importlib.util.spec_from_file_location("common.assetListUsage", _PATH)
    module = importlib.util.module_from_spec(spec)
    module.__asset_list_usage_real__ = True
    sys.modules["common.assetListUsage"] = module
    spec.loader.exec_module(module)
    return module


usage = _load_usage()

USER = "u1"


def _fav(db, asset):
    return {"userId": USER, "fav": f"A#{db}#{asset}"}


def _asset(db, asset, **extra):
    return {"databaseId": db, "assetId": asset, "assetName": asset, "bucketId": "bucket-a", **extra}


class _Favorites:
    """The favorites table: a Query double that honours the key prefix, Limit and ExclusiveStartKey."""

    def __init__(self, rows):
        self.rows = sorted(rows, key=lambda r: r["fav"])
        self.calls = []

    def query(self, **kwargs):
        self.calls.append(kwargs)
        condition = kwargs["KeyConditionExpression"]
        prefix = condition._values[1]._values[1]
        rows = [r for r in self.rows if r["fav"].startswith(prefix) and r["userId"] == USER]
        start = kwargs.get("ExclusiveStartKey")
        if start:
            rows = [r for r in rows if r["fav"] > start["fav"]]
        page = rows[:kwargs["Limit"]]
        answer = {"Items": page}
        if len(rows) > len(page):
            answer["LastEvaluatedKey"] = {"userId": USER, "fav": page[-1]["fav"]}
        return answer


@pytest.fixture
def wired(monkeypatch):
    state = SimpleNamespace(favorites=_Favorites([]), assets={}, denied=set(), reads=[])
    monkeypatch.setattr(usage, "favorites_table", lambda: state.favorites)

    def read_rows(table_name, pairs):
        pairs = list(pairs)
        state.reads.append(pairs)
        return {pair: dict(state.assets[pair]) for pair in pairs if pair in state.assets}
    monkeypatch.setattr(usage, "_read_asset_rows", read_rows)
    monkeypatch.setattr(usage, "issue_token", lambda cursor, purpose="list": f"{purpose}|{json.dumps(cursor)}")

    def read_token(token, purpose="list"):
        label, _, payload = token.partition("|")
        if label != purpose:
            raise usage.InvalidPagingTokenError()
        return json.loads(payload)
    monkeypatch.setattr(usage, "read_token", read_token)

    def enforce(record, action):
        return (record["databaseId"], record["assetId"]) not in state.denied
    state.enforcer = SimpleNamespace(enforce=MagicMock(side_effect=enforce))
    state.claims = {"tokens": [USER]}
    return state


def _page(state, limit=100, token=None, database=None, archived=False):
    return usage.list_favorite_assets("asset-table", state.claims, state.enforcer, limit, token, database, archived)


def _ids(result):
    return [(r["databaseId"], r["assetId"]) for r in result["Items"]]


@pytest.mark.unit
class TestFavoritesOnlyPage:
    def test_returns_the_callers_favorites_in_key_order_with_the_asset_rows(self, wired):
        wired.favorites = _Favorites([_fav("db2", "b-asset"), _fav("db1", "z-asset"), _fav("db1", "a-asset")])
        for db, asset in (("db1", "a-asset"), ("db1", "z-asset"), ("db2", "b-asset")):
            wired.assets[(db, asset)] = _asset(db, asset)

        result = _page(wired)

        assert _ids(result) == [("db1", "a-asset"), ("db1", "z-asset"), ("db2", "b-asset")]
        assert all(r["object__type"] == "asset" for r in result["Items"])
        assert "NextToken" not in result and "truncated" not in result

    def test_database_route_queries_only_that_databases_key_prefix(self, wired):
        wired.favorites = _Favorites([_fav("db1", "a-asset"), _fav("db10", "a-asset"), _fav("db2", "a-asset")])
        for db in ("db1", "db10", "db2"):
            wired.assets[(db, "a-asset")] = _asset(db, "a-asset")

        result = _page(wired, database="db1")

        assert _ids(result) == [("db1", "a-asset")]
        assert wired.favorites.calls[0]["KeyConditionExpression"]._values[1]._values[1] == "A#db1#"

    def test_a_row_the_caller_may_not_read_is_dropped_without_a_trace(self, wired):
        wired.favorites = _Favorites([_fav("db1", "mine"), _fav("db1", "secret")])
        wired.assets = {("db1", "mine"): _asset("db1", "mine"), ("db1", "secret"): _asset("db1", "secret")}
        wired.denied = {("db1", "secret")}

        result = _page(wired)

        assert _ids(result) == [("db1", "mine")]
        assert "secret" not in json.dumps(result)

    def test_mutation_check_without_the_tier2_filter_the_denied_row_would_show(self, wired):
        """Proves the test above can fail: with the check made always-true, the denied favorite leaks."""
        wired.favorites = _Favorites([_fav("db1", "mine"), _fav("db1", "secret")])
        wired.assets = {("db1", "mine"): _asset("db1", "mine"), ("db1", "secret"): _asset("db1", "secret")}
        wired.denied = {("db1", "secret")}
        wired.enforcer = SimpleNamespace(enforce=lambda record, action: True)

        assert ("db1", "secret") in _ids(_page(wired))

    def test_tier2_is_the_get_check_on_each_row(self, wired):
        wired.favorites = _Favorites([_fav("db1", "a-asset")])
        wired.assets = {("db1", "a-asset"): _asset("db1", "a-asset")}

        _page(wired)

        assert [c.args[1] for c in wired.enforcer.enforce.call_args_list] == ["GET"]

    def test_a_favorite_of_a_deleted_asset_is_omitted(self, wired):
        wired.favorites = _Favorites([_fav("db1", "gone"), _fav("db1", "here")])
        wired.assets = {("db1", "here"): _asset("db1", "here")}

        assert _ids(_page(wired)) == [("db1", "here")]

    def test_archived_favorites_show_only_with_show_archived_and_read_the_deleted_partition(self, wired):
        wired.favorites = _Favorites([_fav("db1", "live"), _fav("db1", "old")])
        wired.assets = {("db1", "live"): _asset("db1", "live"),
                        ("db1#deleted", "old"): _asset("db1#deleted", "old")}

        assert _ids(_page(wired, archived=False)) == [("db1", "live")]
        assert len(wired.reads) == 1  # no read of the archived partition without showArchived

        wired.reads.clear()
        result = _page(wired, archived=True)

        assert _ids(result) == [("db1", "live"), ("db1#deleted", "old")]
        assert result["Items"][1]["status"] == "archived"
        assert wired.reads[1] == [("db1#deleted", "old")]  # only the keys that missed the live partition

    def test_an_archived_row_is_checked_as_the_archived_record(self, wired):
        wired.favorites = _Favorites([_fav("db1", "old")])
        wired.assets = {("db1#deleted", "old"): _asset("db1#deleted", "old")}
        wired.denied = {("db1#deleted", "old")}

        assert _page(wired, archived=True)["Items"] == []

    def test_paging_follows_the_next_token_to_the_end_without_repeats(self, wired):
        names = [f"asset-{i:03d}" for i in range(25)]
        wired.favorites = _Favorites([_fav("db1", n) for n in names])
        wired.assets = {("db1", n): _asset("db1", n) for n in names}

        seen, token, pages = [], None, 0
        while True:
            result = _page(wired, limit=10, token=token)
            seen += [a for _, a in _ids(result)]
            pages += 1
            token = result.get("NextToken")
            if not token:
                break
            assert result["truncated"] is True

        assert seen == names and pages == 3

    def test_a_short_page_can_carry_a_next_token(self, wired):
        wired.favorites = _Favorites([_fav("db1", n) for n in ("a-asset", "b-asset", "c-asset")])
        wired.assets = {("db1", n): _asset("db1", n) for n in ("a-asset", "b-asset", "c-asset")}
        wired.denied = {("db1", "a-asset"), ("db1", "b-asset")}

        first = _page(wired, limit=2)

        assert first["Items"] == [] and first["NextToken"]
        assert _ids(_page(wired, limit=2, token=first["NextToken"])) == [("db1", "c-asset")]

    def test_the_query_limit_is_the_listing_limit(self, wired):
        _page(wired, limit=37)

        assert wired.favorites.calls[0]["Limit"] == 37

    def test_a_plain_list_token_is_refused(self, wired):
        # The plain list seals its token for another purpose; read_token refuses a mismatched purpose.
        with pytest.raises(usage.InvalidPagingTokenError):
            _page(wired, token='list|{"databaseId": {"S": "db1"}}')

    def test_a_cursor_of_another_user_is_refused(self, wired):
        with pytest.raises(usage.InvalidPagingTokenError):
            _page(wired, token='assetFavorites|{"userId": "someone-else", "fav": "A#db1#a-asset"}')

    def test_a_cursor_outside_the_database_scope_is_refused(self, wired):
        with pytest.raises(usage.InvalidPagingTokenError):
            _page(wired, database="db1", token=f'assetFavorites|{{"userId": "{USER}", "fav": "A#db2#a-asset"}}')

    def test_a_failed_asset_read_fails_the_page_never_an_empty_list(self, wired, monkeypatch):
        wired.favorites = _Favorites([_fav("db1", "a-asset")])
        monkeypatch.setattr(usage, "_read_asset_rows", MagicMock(side_effect=RuntimeError("throttled")))

        with pytest.raises(RuntimeError):
            _page(wired)

    def test_a_non_favorite_row_in_the_prefix_is_ignored(self, wired):
        wired.favorites = _Favorites([_fav("db1", "a-asset"), {"userId": USER, "fav": "A#bad"}])
        wired.assets = {("db1", "a-asset"): _asset("db1", "a-asset")}

        assert _ids(_page(wired)) == [("db1", "a-asset")]


@pytest.fixture
def usage_reads(monkeypatch):
    state = SimpleNamespace(metrics={}, flags={}, metric_calls=[], flag_calls=[], metrics_fail=False,
                            flags_fail=False)

    def metrics_for(pairs, actors=None):
        pairs = list(pairs)
        state.metric_calls.append((pairs, dict(actors or {})))
        if state.metrics_fail:
            raise usage.UsageMetricsReadError("down")
        return {p: state.metrics.get(p, {"dl": {"count": 0}, "fav": {"count": 0}}) for p in pairs}
    monkeypatch.setattr(usage, "asset_metrics_for", metrics_for)

    def flags_for(user, pairs):
        state.flag_calls.append((user, list(pairs)))
        if state.flags_fail:
            raise RuntimeError("down")
        return {p: state.flags.get(p, False) for p in pairs}
    monkeypatch.setattr(usage, "get_favorite_flags", flags_for)
    return state


def _formatted(db, asset):
    return {"databaseId": db, "assetId": asset, "assetName": asset}


@pytest.mark.unit
class TestAttachUsage:
    def _attach(self, items, sources=None, edit=True):
        enforcer = SimpleNamespace(enforce=lambda record, action: edit if action == "PUT" else True)
        usage.attach_usage(items, sources if sources is not None else [dict(i) for i in items],
                           {"tokens": [USER]}, enforcer)

    def test_sets_metrics_is_favorite_and_fav_count(self, usage_reads):
        usage_reads.metrics[("db1", "a-asset")] = {"dl": {"count": 7}, "fav": {"count": 3}}
        usage_reads.flags[("db1", "a-asset")] = True
        items = [_formatted("db1", "a-asset"), _formatted("db1", "b-asset")]

        self._attach(items)

        assert items[0]["metrics"]["dl"]["count"] == 7
        assert items[0]["favCount"] == 3 and items[0]["isFavorite"] is True
        assert items[1]["favCount"] == 0 and items[1]["isFavorite"] is False

    def test_one_batch_per_page_of_100(self, usage_reads):
        items = [_formatted("db1", f"asset-{i:03d}") for i in range(250)]

        self._attach(items)

        assert len(usage_reads.metric_calls) == 1 and len(usage_reads.metric_calls[0][0]) == 250
        assert [len(pairs) for _, pairs in usage_reads.flag_calls] == [100, 100, 50]

    def test_the_actor_is_asked_for_only_where_the_caller_may_edit(self, usage_reads):
        items = [_formatted("db1", "a-asset")]

        self._attach(items, edit=False)
        self._attach(items, edit=True)

        assert usage_reads.metric_calls[0][1] == {("db1", "a-asset"): False}
        assert usage_reads.metric_calls[1][1] == {("db1", "a-asset"): True}

    def test_an_archived_asset_is_read_under_its_original_database(self, usage_reads):
        usage_reads.metrics[("db1", "old")] = {"dl": {"count": 2}, "fav": {"count": 1}}
        items = [_formatted("db1#deleted", "old")]

        self._attach(items)

        assert usage_reads.metric_calls[0][0] == [("db1", "old")]
        assert items[0]["favCount"] == 1

    def test_a_failed_counter_read_gives_null_never_zero_and_the_list_survives(self, usage_reads):
        usage_reads.metrics_fail = True
        items = [_formatted("db1", "a-asset")]

        self._attach(items)

        assert items[0]["metrics"] is None and items[0]["favCount"] is None
        assert items[0]["isFavorite"] is False

    def test_a_failed_favorites_read_gives_null_is_favorite(self, usage_reads):
        usage_reads.flags_fail = True
        items = [_formatted("db1", "a-asset")]

        self._attach(items)

        assert items[0]["isFavorite"] is None and items[0]["metrics"] is not None

    def test_the_flags_are_the_callers_own(self, usage_reads):
        self._attach([_formatted("db1", "a-asset")])

        assert usage_reads.flag_calls[0][0] == USER


PAGE_ITEM = {"databaseId": "db1", "assetId": "a-asset", "assetName": "a-asset", "description": "d",
             "isDistributable": True, "tags": [], "bucketId": "bucket-a", "assetLocation": {"Key": "a-asset/"}}
ROUTES = [({"databaseId": "db1"}, "/database/db1/assets"), ({}, "/assets")]


def _event(path_parameters, path, query):
    return {"requestContext": {"http": {"method": "GET", "path": path}},
            "pathParameters": path_parameters, "queryStringParameters": query}


_GOLDEN_LIST = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures",
                                         "asset_list_without_usage_fields.json")))


def _run(path_parameters, path, query, enabled=True, favorites_page=None, next_token=None):
    m = _load()
    m.claims_and_roles = {"tokens": [USER]}
    page = {"Items": [dict(PAGE_ITEM)], **({"NextToken": next_token} if next_token else {})}
    attached = MagicMock(side_effect=lambda items, sources: items[0].update(
        {"metrics": {"fav": {"count": 1}}, "isFavorite": True, "favCount": 1}))
    favorites = MagicMock(return_value=favorites_page or page)
    with patch.object(m, "get_assets", return_value=page) as plain_db, \
            patch.object(m, "get_all_assets", return_value=page) as plain_all, \
            patch.object(m, "get_favorite_assets", favorites), \
            patch.object(m, "attach_listing_usage", attached), \
            patch.object(m, "usage_metrics_enabled", return_value=enabled), \
            patch.object(m, "log_action") as audit, \
            patch.object(m, "enhance_assets_with_version_info", side_effect=lambda items: [dict(i) for i in items]), \
            patch.object(m, "get_default_bucket_details",
                         return_value={"bucketName": "b", "bucketStatus": "active"}):
        response = m.handle_get_request(_event(path_parameters, path, query))
    return SimpleNamespace(response=response, plain=plain_db if path_parameters else plain_all,
                           favorites=favorites, attached=attached, audit=audit,
                           body=json.loads(response["body"]) if response.get("body") else {})


@pytest.mark.unit
@pytest.mark.parametrize("path_parameters,path", ROUTES, ids=["database", "global"])
class TestListRoutes:
    def test_without_the_parameters_the_answer_is_the_one_callers_always_got(self, path_parameters, path):
        run = _run(path_parameters, path, {"maxItems": "10"})

        assert run.response["statusCode"] == 200
        item = run.body["Items"][0]
        assert not {"metrics", "isFavorite", "favCount"} & set(item)
        run.favorites.assert_not_called()
        run.attached.assert_not_called()
        run.plain.assert_called_once()

    @pytest.mark.parametrize("enabled", [True, False])
    @pytest.mark.parametrize("query", [{"maxItems": "10"},
                                       {"maxItems": "10", "favoritesOnly": "false", "includeMetrics": "false"}])
    def test_the_whole_body_is_the_pre_change_body(self, path_parameters, path, enabled, query):
        """Recorded from the development branch before #3103 with the same page and doubles."""
        run = _run(path_parameters, path, query, enabled=enabled, next_token="tok")

        assert {"statusCode": run.response["statusCode"], "body": run.body} == _GOLDEN_LIST[path]
        run.attached.assert_not_called()
        run.favorites.assert_not_called()

    @pytest.mark.parametrize("value", ["maybe", "yes", "2", "TRUE1"])
    @pytest.mark.parametrize("name", ["favoritesOnly", "includeMetrics"])
    def test_an_unknown_value_is_a_400(self, path_parameters, path, name, value):
        run = _run(path_parameters, path, {name: value})

        assert run.response["statusCode"] == 400
        run.favorites.assert_not_called()

    @pytest.mark.parametrize("value", ["false", "0", ""])
    def test_false_values_keep_the_plain_list(self, path_parameters, path, value):
        run = _run(path_parameters, path, {"favoritesOnly": value, "includeMetrics": value})

        assert run.response["statusCode"] == 200
        run.favorites.assert_not_called()
        run.attached.assert_not_called()

    def test_include_metrics_adds_the_three_fields(self, path_parameters, path):
        run = _run(path_parameters, path, {"includeMetrics": "true"})

        item = run.body["Items"][0]
        assert item["isFavorite"] is True and item["favCount"] == 1 and item["metrics"] == {"fav": {"count": 1}}
        run.plain.assert_called_once()
        run.favorites.assert_not_called()

    def test_favorites_only_uses_the_favorites_page(self, path_parameters, path):
        run = _run(path_parameters, path, {"favoritesOnly": "true", "showArchived": "true"})

        assert run.response["statusCode"] == 200
        run.plain.assert_not_called()
        args = run.favorites.call_args.args
        assert args[1] is True  # showArchived
        assert args[2] == (path_parameters.get("databaseId"))

    def test_favorites_only_keeps_next_token_and_truncated(self, path_parameters, path):
        page = {"Items": [dict(PAGE_ITEM)], "NextToken": "tok", "truncated": True}
        run = _run(path_parameters, path, {"favoritesOnly": "true"}, favorites_page=page)

        assert run.body["NextToken"] == "tok" and run.body["truncated"] is True

    def test_both_parameters_are_audited_as_request_parameters(self, path_parameters, path):
        run = _run(path_parameters, path, {"favoritesOnly": "true", "includeMetrics": "true"})

        params = run.audit.call_args.kwargs["request_parameters"]
        assert params["favoritesOnly"] is True and params["includeMetrics"] is True
        assert run.audit.call_args.args[1] == "assetList"

    def test_switch_off_ignores_include_metrics(self, path_parameters, path):
        run = _run(path_parameters, path, {"includeMetrics": "true"}, enabled=False)

        assert run.response["statusCode"] == 200
        assert not {"metrics", "isFavorite", "favCount"} & set(run.body["Items"][0])
        run.attached.assert_not_called()

    def test_switch_off_answers_404_to_favorites_only(self, path_parameters, path):
        run = _run(path_parameters, path, {"favoritesOnly": "true"}, enabled=False)

        assert run.response["statusCode"] == 404
        run.favorites.assert_not_called()
        run.plain.assert_not_called()
