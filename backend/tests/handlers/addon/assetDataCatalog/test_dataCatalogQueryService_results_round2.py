# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Adversarial cases as regression tests, and the fixes for a file held by an asset
nested in the caller's asset (the asset query start route refusal, the results and resolve routes per page), the audit fields, cut cells, integer text and the
repeat of a slow results read."""

import json

import pytest
from botocore.exceptions import ReadTimeoutError

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryResults as res
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc
from common.assetLocations import nested_locations_in_rows
from models.addon.assetDataCatalog import NESTED_ASSET_LOCATION_MESSAGE

from .query_lifecycle_world import A, CLAIMS, D, Q1, a4, a8, a9, body_of, client_error, make_world
from .test_dataCatalogQueryService_results import (
    FILE_COLUMNS, db_rows_query, file_index_query, in_place_query)

pytestmark = pytest.mark.unit

Q2 = "2" * 32
NESTED = {"message": NESTED_ASSET_LOCATION_MESSAGE, "code": "DATA_CATALOG_QUERY_INVALID"}


@pytest.fixture
def world(monkeypatch):
    with make_world(monkeypatch) as w:
        w.asset()
        # The core lookup answers from the location index once its backfill marker exists; the world has neither.
        # Its rule (``NestedLocations``) is the same over the asset rows, so the rows stand in for the index.
        def from_rows(table, buckets, asset, bucket_name, location=None, **kwargs):
            rows = w.assets.scan()["Items"]
            stored = ((asset or {}).get("assetLocation") or {}).get("Key")
            return nested_locations_in_rows(rows, location or stored, owner=(asset["databaseId"], asset["assetId"]))

        monkeypatch.setattr(svc, "nested_locations_of_asset", from_rows)
        yield w


def nested_asset(world, asset_id="b1", key="a1/sub/b1/"):
    return world.asset(asset_id, assetLocation={"Key": key})


# --------------------------------------------------------------------------------------------------------------
# Files held by an asset nested in the caller's asset
# --------------------------------------------------------------------------------------------------------------

def test_a9_drops_a_key_a_nested_asset_holds(world):
    nested_asset(world)
    in_place_query(world, ["s3://vams-assets/a1/sub/b1/secret.csv", "s3://vams-assets/a1/own.csv",
                           "s3://vams-assets/a1/sub/b1/deeper/x.csv", "s3://vams-assets/a1/sub/other.csv"])
    files = body_of(world.run(a9(Q1)))["files"]
    assert [f["relativeFileKey"] for f in files] == ["/own.csv", "/sub/other.csv"]


def test_a9_with_the_nested_asset_gone_resolves_the_key_again(world):
    in_place_query(world, ["s3://vams-assets/a1/sub/b1/secret.csv"])
    assert [f["relativeFileKey"] for f in body_of(world.run(a9(Q1)))["files"]] == ["/sub/b1/secret.csv"]


def test_a9_a_nested_archived_asset_still_holds_its_files(world):
    nested_asset(world)
    world.assets.update_item(Key={"databaseId": D, "assetId": "b1"}, UpdateExpression="SET #s = :a",
                             ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":a": "archived"})
    in_place_query(world, ["s3://vams-assets/a1/sub/b1/secret.csv"])
    assert body_of(world.run(a9(Q1)))["files"] == []


def test_a9_answers_a_nested_key_like_a_query_with_no_such_file(world):
    nested_asset(world)
    in_place_query(world, ["s3://vams-assets/a1/sub/b1/secret.csv"])
    nested_answer = world.run(a9(Q1))
    in_place_query(world, [], query_id=Q2)
    empty_answer = world.run(a9(Q2))
    assert nested_answer["statusCode"] == empty_answer["statusCode"] == 200
    assert body_of(nested_answer) == body_of(empty_answer) == {"files": [], "NextToken": None}


def test_a9_a_nested_lookup_that_fails_is_a_503_not_an_empty_answer(world, monkeypatch):
    in_place_query(world, ["s3://vams-assets/a1/x.csv"])

    def broken(*args, **kwargs):
        raise client_error("ProvisionedThroughputExceededException", "Query")

    monkeypatch.setattr(svc, "nested_locations_of_asset", broken)
    response = world.run(a9(Q1))
    assert response["statusCode"] == 503 and body_of(response) == {"message": "Service unavailable"}


def test_a9_drops_a_stale_file_index_row_a_nested_asset_now_holds(world):
    nested_asset(world)
    file_index_query(world, [[D, A, "/sub/b1/secret.csv", "v1"], [D, A, "/sub/b1x/near.csv", "v1"],
                             [D, A, "/own.csv", "v1"]])
    assert [f["relativeFileKey"] for f in body_of(world.run(a9(Q1)))["files"]] == ["/sub/b1x/near.csv", "/own.csv"]


def test_a9_extract_table_rows_get_the_same_nested_check(world):
    nested_asset(world)
    world.finished_query(rows=[["/sub/b1/x.mcap", "v1"], ["/runs/a.mcap", "v1"]], mode="files",
                         aliases=("c2", "c3"), types=("varchar",) * 2, columns=FILE_COLUMNS[2:])
    assert [f["relativeFileKey"] for f in body_of(world.run(a9(Q1)))["files"]] == ["/runs/a.mcap"]


def test_a9_file_index_rows_without_a_nested_asset_are_all_kept(world):
    file_index_query(world, [[D, A, "/a.csv", "v1"], [D, A, "/sub/b1/x.csv", "v1"]])
    assert len(body_of(world.run(a9(Q1)))["files"]) == 2


def test_a8_in_place_files_rows_in_a_nested_location_are_dropped(world):
    nested_asset(world)
    world.finished_query(rows=[["s3://vams-assets/a1/sub/b1/secret.csv"], ["s3://vams-assets/a1/own.csv"],
                               ["garbage"], ["s3://elsewhere/a1/own.csv"]],
                         mode="files", aliases=("h2",), types=("varchar",), columns=[], hidden={"path": "h2"})
    body = body_of(world.run(a8(Q1)))
    # The results route keeps a row only when the asset can name its file, as the resolve route does: the nested path, the unreadable cell and
    # the path in another bucket are dropped.
    assert len(body["rows"]) == 1 and body["warnings"] == []  # no warning: the page says nothing about them


def test_a8_in_place_files_rows_with_no_nested_asset_are_kept(world):
    world.finished_query(rows=[["s3://vams-assets/a1/own.csv"]], mode="files", aliases=("h2",), types=("varchar",),
                         columns=[], hidden={"path": "h2"})
    body = body_of(world.run(a8(Q1)))
    assert len(body["rows"]) == 1 and body["warnings"] == []


def test_in_place_path_mask_keeps_only_paths_the_asset_can_name():
    record = {"aliases": ["h2"], "hidden": {"path": "h2"}}
    asset = {"databaseId": D, "assetId": A, "assetLocation": {"Key": "a1/"}}
    registration = {"bucketName": "vams-assets", "baseAssetsPrefix": "/"}
    rows = [["s3://vams-assets/a1/ok.csv"], ["s3://vams-assets/a2/other.csv"], ["s3://other/a1/ok.csv"], [None],
            ["s3://vams-assets/a1/" + "x" * 3000], ["s3://vams-assets/a1//x.csv"]]
    assert res.in_place_path_mask(record, rows, asset, registration) == [True, False, False, False, False, False]
    assert res.in_place_path_mask(record, rows, asset, None) == [False] * 6
    assert res.in_place_path_mask({"aliases": ["c0"], "hidden": {}}, [[1]], asset, registration) == [True]


def _in_place_table(world, source="inPlace"):
    world.table(A, "raw", source=source)


def test_a4_refuses_an_in_place_table_whose_asset_has_a_nested_asset(world):
    _in_place_table(world)
    nested_asset(world)
    body = {"table": "raw", "select": [{"kind": "column", "ref": {"column": "i"}}], "limit": 10}
    response = world.run(a4(body))
    assert response["statusCode"] == 400 and body_of(response) == NESTED
    assert world.rows("SLOT#") == [] and world.rows("QUERY#") == [] and world.athena.started == []
    world.assets.delete_item(Key={"databaseId": D, "assetId": "b1"})  # control: the same request without it
    assert world.run(a4(body))["statusCode"] == 200


def test_a4_catalog_source_tables_are_refused_too_and_extract_tables_are_not(world):
    nested_asset(world)
    world.table(A, "cat", source="catalog")
    body = {"table": "cat", "select": [{"kind": "column", "ref": {"column": "i"}}], "limit": 10}
    assert body_of(world.run(a4(body))) == NESTED
    world.table(A, "ext", source="extract")
    ok = world.run(a4(dict(body, table="ext")))
    assert ok["statusCode"] == 200
    assert world.run(a4())["statusCode"] == 200  # file_index


def test_a4_does_not_look_up_nested_locations_for_extract_tables(world, monkeypatch):
    monkeypatch.setattr(svc, "nested_locations_of_asset", lambda *a, **k: pytest.fail("not for file_index"))
    assert world.run(a4())["statusCode"] == 200


# --------------------------------------------------------------------------------------------------------------
# Audit fields
# --------------------------------------------------------------------------------------------------------------

def test_the_audit_records_of_a8_and_a9_carry_the_database_and_the_asset(world):
    world.finished_query(rows=[["1"]])
    file_index_query(world, [[D, A, "/a.csv", "v"]], query_id=Q2)
    world.run(a8(Q1))
    world.run(a9(Q2))
    calls = {c.args[1]: c for c in world.audit.call_args_list}
    for name, query_id in (("dataCatalogQueryResultsGet", Q1), ("dataCatalogQueryResolve", Q2)):
        assert calls[name].kwargs["database_id"] == D and calls[name].kwargs["asset_id"] == A
        assert calls[name].kwargs["entity_id"] == query_id


def test_the_audit_record_of_a_database_query_has_no_asset(world):
    db_rows_query(world, [["1", D, "a1"]])
    world.run(a8(Q1))
    call = [c for c in world.audit.call_args_list if c.args[1] == "dataCatalogQueryResultsGet"][0]
    assert call.kwargs["database_id"] == D and call.kwargs["asset_id"] is None


# --------------------------------------------------------------------------------------------------------------
# Cut cells, integer text
# --------------------------------------------------------------------------------------------------------------

def test_a9_does_not_resolve_a_key_a_cell_cut_shortened(world):
    long_key = "/" + "a" * 2100 + ".csv"
    file_index_query(world, [[D, A, long_key, "v"], [D, A, "/ok.csv", "v"]])
    assert [f["relativeFileKey"] for f in body_of(world.run(a9(Q1)))["files"]] == ["/ok.csv"]
    in_place_query(world, [f"s3://vams-assets/a1/{'a' * 2100}.csv", "s3://vams-assets/a1/ok.csv"], query_id=Q2)
    assert [f["relativeFileKey"] for f in body_of(world.run(a9(Q2)))["files"]] == ["/ok.csv"]


def test_a8_still_returns_the_cut_cell_with_its_warning(world):
    world.finished_query(rows=[["x" * 3000]])
    body = body_of(world.run(a8(Q1)))
    assert len(body["rows"][0][0]) == 2048 and body["warnings"] == ["truncated:cells"]


@pytest.mark.parametrize("text", ["９", "１２", "9" * 5000, "9" * 41, "1_0", " 1", "+1", "0x10", "٣"])
def test_convert_value_keeps_odd_integer_text_as_text(text):
    assert res.convert_value(text, "bigint") == text


def test_convert_value_integer_edges_still_convert():
    assert res.convert_value("007", "bigint") == 7
    assert res.convert_value("-9007199254740991", "bigint") == -9007199254740991
    assert res.convert_value("9007199254740993", "bigint") == "9007199254740993"
    assert res.convert_value("1e999", "double") == "1e999"


def test_a8_odd_integer_text_is_a_200_not_a_500(world):
    world.finished_query(rows=[["9" * 5000], ["９"]], types=("bigint",))
    response = world.run(a8(Q1))
    assert response["statusCode"] == 200 and body_of(response)["rows"][1] == ["９"]


# --------------------------------------------------------------------------------------------------------------
# A slow results read is repeated once, smaller
# --------------------------------------------------------------------------------------------------------------

def test_a_results_read_that_times_out_is_repeated_once_with_half_the_rows(world):
    world.finished_query(rows=[[str(i)] for i in range(500)])
    world.athena.inject["results"] = [ReadTimeoutError(endpoint_url="https://athena.example")]
    response = world.run(a8(Q1, page_size=400))
    body = body_of(response)
    assert response["statusCode"] == 200 and len(body["rows"]) == 199 and body["NextToken"]  # the header takes one
    first, second = world.athena.results_calls[0], world.athena.results_calls[1]
    assert second["MaxResults"] == first["MaxResults"] // 2 and second["NextToken"] == first["NextToken"]
    follow = body_of(world.run(a8(Q1, token=body["NextToken"], page_size=400)))
    assert follow["rows"][0] == ["199"]  # no row served twice or skipped


def test_the_repeat_never_asks_for_fewer_rows_than_the_skip(world):
    world.finished_query(rows=[[str(i)] for i in range(50)])
    world.athena.inject["results"] = [ReadTimeoutError(endpoint_url="https://athena.example")]
    from models.addon.assetDataCatalog import PagingToken, encode_paging_token
    token = encode_paging_token(PagingToken(1, Q1, 0, None, 30))
    body = body_of(world.run(a8(Q1, token=token, page_size=2)))
    assert [row[0] for row in body["rows"]] == ["30"]  # the repeat holds the skip and one row, no fewer
    assert world.athena.results_calls[1]["MaxResults"] == 32
    follow = body_of(world.run(a8(Q1, token=body["NextToken"], page_size=2)))
    assert [row[0] for row in follow["rows"]] == ["31", "32"]


def test_a_results_read_that_fails_twice_is_a_503(world):
    world.finished_query(rows=[["1"]])
    world.athena.inject["results"] = [ReadTimeoutError(endpoint_url="https://athena.example")] * 2
    response = world.run(a8(Q1))
    assert response["statusCode"] == 503 and body_of(response) == {"message": "Service unavailable"}
    assert len(world.athena.results_calls) == 2


@pytest.mark.parametrize("code", ["AccessDeniedException", "InvalidRequestException", "TooManyRequestsException"])
def test_other_failures_are_not_repeated(world, code):
    world.finished_query(rows=[["1"]])
    world.athena.inject["results"] = [client_error(code, "GetQueryResults")]
    world.run(a8(Q1))
    assert len(world.athena.results_calls) == 1


# --------------------------------------------------------------------------------------------------------------
# Adversarial cases, kept as regressions
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", ["x\ny.csv", "a\\b.csv", "tab\tx.csv", "e\u0301.csv"])
def test_odd_keys_answer_200(world, key):
    in_place_query(world, [f"s3://vams-assets/a1/{key}"])
    assert world.run(a9(Q1))["statusCode"] == 200


def test_lone_surrogate_cells_are_served(world):
    world.finished_query(rows=[["ok\ud800bad"], ["\udfff"]])
    response = world.run(a8(Q1))
    assert response["statusCode"] == 200
    response["body"].encode("utf-8")


def test_wide_rows_page_losslessly_under_the_lambda_limit(world):
    cols, count = 40, 120
    rows = [[f"{i:04d}" + "字" * 2044 for _ in range(cols)] for i in range(count)]
    world.finished_query(rows=rows, aliases=tuple(f"c{i}" for i in range(cols)), types=("varchar",) * cols,
                         columns=[{"name": f"n{i}", "type": "varchar"} for i in range(cols)], limit=10000)
    token, seen, biggest = None, [], 0
    for _ in range(400):
        response = world.run(a8(Q1, token=token, page_size=1000))
        assert response["statusCode"] == 200
        biggest = max(biggest, len(json.dumps(response).encode()))
        body = body_of(response)
        seen += [row[0][:4] for row in body["rows"]]
        token = body["NextToken"]
        if not token:
            break
    assert biggest < 6_000_000 and seen == [f"{i:04d}" for i in range(count)]


def test_quote_dense_rows_page_losslessly(world):
    cols = 30
    rows = [['"\\' * 1024 for _ in range(cols)] for _ in range(200)]
    world.finished_query(rows=rows, aliases=tuple(f"c{i}" for i in range(cols)), types=("varchar",) * cols,
                         columns=[{"name": f"n{i}", "type": "varchar"} for i in range(cols)], limit=10000)
    token, total, biggest = None, 0, 0
    for _ in range(300):
        response = world.run(a8(Q1, token=token, page_size=1000))
        assert response["statusCode"] == 200
        biggest = max(biggest, len(json.dumps(response).encode()))
        body = body_of(response)
        total += len(body["rows"])
        token = body["NextToken"]
        if not token:
            break
    assert biggest < 6_000_000 and total == 200


def test_database_scope_quarantine_between_pages_drops_the_rows(world, monkeypatch):
    monkeypatch.setenv("COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD", "true")
    world.asset("a2")
    db_rows_query(world, [[str(i), D, "a1" if i % 2 == 0 else "a2"] for i in range(10)])
    first = body_of(world.run(a8(Q1, page_size=4)))
    world.quarantine("a2")
    second = body_of(world.run(a8(Q1, token=first["NextToken"], page_size=4)))
    assert second["rows"] and all(int(row[0]) % 2 == 0 for row in second["rows"])
    assert "excluded:quarantined" in second["warnings"]


def test_a_forged_database_cell_is_dropped(world):
    db_rows_query(world, [["1", "OTHERDB", "a1"], ["2", D, "a1"], ["3", D, None], ["4", None, "a1"]])
    assert body_of(world.run(a8(Q1)))["rows"] == [["2"]]


def test_a_file_index_row_whose_ids_disagree_is_dropped(world):
    world.asset("a2")
    world.finished_query(rows=[[D, "a2", "/x.csv", "v", D, "a1"], [D, "a1", "/y.csv", "v", D, "a1"]], mode="files",
                         asset_id=None, aliases=("c0", "c1", "c2", "c3", "h0", "h1"), types=("varchar",) * 6,
                         columns=FILE_COLUMNS, hidden={"databaseId": "h0", "assetId": "h1"})
    assert [f["relativeFileKey"] for f in body_of(world.run(a9(Q1)))["files"]] == ["/y.csv"]


# --------------------------------------------------------------------------------------------------------------
# The cut cell warning and the results route row count of an in-place files query
# --------------------------------------------------------------------------------------------------------------

def test_a_cell_over_2048_characters_is_cut_and_warned_in_a8(world):
    """The SQL projects 2,049 characters (``SQL_CELL_CHARS``), so Athena returns one more than a cell may hold and
    the result layer cuts it and says so; with 2,048 characters in SQL (the old projection) it never could."""
    from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as compiler
    assert compiler.SQL_CELL_CHARS == compiler.MAX_CELL_CHARS + 1 == 2049
    world.finished_query(rows=[["x" * 2049], ["y" * 2048], ["z"]])
    body = body_of(world.run(a8(Q1)))
    assert [len(row[0]) for row in body["rows"]] == [2048, 2048, 1]
    assert body["warnings"] == ["truncated:cells"]


def test_a_cell_of_exactly_2048_characters_is_not_a_cut(world):
    world.finished_query(rows=[["y" * 2048]])
    assert body_of(world.run(a8(Q1)))["warnings"] == []


def test_a9_refuses_a_row_whose_cell_was_cut(world):
    file_index_query(world, [[D, A, "/" + "k" * 2049, "v"], [D, A, "/ok.csv", "v"]])
    assert [f["relativeFileKey"] for f in body_of(world.run(a9(Q1)))["files"]] == ["/ok.csv"]


def test_a8_of_a_table_registered_over_another_assets_folder_names_no_rows(world):
    """A table registered under a1 over b1's folder (not nested in a1): its files-mode rows are b1's objects. The resolve route
    drops them; the results route must not return one empty row per object either, or the row count tells how many b1 holds."""
    world.asset("b1", assetLocation={"Key": "b1/"})
    paths = [f"s3://vams-assets/b1/f{i}.csv" for i in range(7)]
    world.finished_query(Q1, rows=[[p] for p in paths], mode="files", aliases=("h2",), types=("varchar",),
                         columns=[], hidden={"path": "h2"})
    world.finished_query(Q2, rows=[], mode="files", aliases=("h2",), types=("varchar",), columns=[],
                         hidden={"path": "h2"})
    mis, empty = body_of(world.run(a8(Q1))), body_of(world.run(a8(Q2)))
    assert mis["rows"] == [] and mis["NextToken"] is None
    assert {k: v for k, v in mis.items() if k != "warnings"} == {k: v for k, v in empty.items() if k != "warnings"}
    assert body_of(world.run(a9(Q1))) == body_of(world.run(a9(Q2))) == {"files": [], "NextToken": None}


def test_a8_in_place_files_rows_of_the_asset_are_still_served(world):
    world.finished_query(rows=[["s3://vams-assets/a1/runs/a.csv"], ["s3://vams-assets/a1/b.csv"]], mode="files",
                         aliases=("h2",), types=("varchar",), columns=[], hidden={"path": "h2"})
    body = body_of(world.run(a8(Q1)))
    assert len(body["rows"]) == 2 and body["warnings"] == []


def test_a8_in_place_files_of_a_disconnected_bucket_serve_no_row_but_answer(world):
    world.finished_query(rows=[["s3://vams-assets/a1/a.csv"]], mode="files", aliases=("h2",), types=("varchar",),
                         columns=[], hidden={"path": "h2"})
    world.register(retired=True)
    response = world.run(a8(Q1))
    assert response["statusCode"] == 200 and body_of(response)["rows"] == []


def test_the_nested_rules_of_round_2_still_hold(world):
    """The asset query start route refuses a non-extract table with a nested asset, and the results and resolve routes drop the nested asset's paths."""
    world.table(A, "raw", source="inPlace")
    nested_asset(world)
    request = {"table": "raw", "select": [{"kind": "column", "ref": {"column": "i"}}], "limit": 10}
    assert body_of(world.run(a4(request))) == NESTED
    in_place_query(world, ["s3://vams-assets/a1/sub/b1/secret.csv", "s3://vams-assets/a1/own.csv"])
    assert [f["relativeFileKey"] for f in body_of(world.run(a9(Q1)))["files"]] == ["/own.csv"]
    assert len(body_of(world.run(a8(Q1)))["rows"]) == 1


# --------------------------------------------------------------------------------------------------------------
# A foreign folder answers exactly as an empty one, wrapped reads
# --------------------------------------------------------------------------------------------------------------

def _in_place_files(world, query_id, paths, page_cap=1000):
    return world.finished_query(query_id, rows=[[p] for p in paths], mode="files", aliases=("h2",),
                                types=("varchar",), columns=[], hidden={"path": "h2"}, page_cap=page_cap)


@pytest.mark.parametrize("page_cap,page_size", [(1000, 200), (4, 3), (3, 1000)])
def test_a8_and_a9_answer_a_foreign_folder_exactly_as_an_empty_table(world, page_cap, page_size):
    """Whole bodies, every field: rows, warnings, NextToken, truncated, columns (and a9's files and NextToken), also
    when the foreign folder spans several Athena pages."""
    world.asset("b1", assetLocation={"Key": "b1/"})
    _in_place_files(world, Q1, [f"s3://vams-assets/b1/f{i}.csv" for i in range(25)], page_cap)
    _in_place_files(world, Q2, [], page_cap)
    foreign8, empty8 = world.run(a8(Q1, page_size=page_size)), world.run(a8(Q2, page_size=page_size))
    assert foreign8["statusCode"] == empty8["statusCode"] == 200
    assert body_of(foreign8) == body_of(empty8) == {"columns": [], "rows": [], "NextToken": None, "truncated": False,
                                                    "warnings": []}
    foreign9, empty9 = world.run(a9(Q1, page_size=page_size)), world.run(a9(Q2, page_size=page_size))
    assert body_of(foreign9) == body_of(empty9) == {"files": [], "NextToken": None}


def test_a_page_after_the_foreign_rows_is_still_found(world):
    """The walk goes on until a page has rows: the asset's own files after many foreign paths are served."""
    paths = [f"s3://vams-assets/b1/f{i}.csv" for i in range(6)] + ["s3://vams-assets/a1/own.csv"]
    _in_place_files(world, Q1, paths, page_cap=3)
    assert len(body_of(world.run(a8(Q1, page_size=2)))["rows"]) == 1
    assert [f["relativeFileKey"] for f in body_of(world.run(a9(Q1, page_size=2)))["files"]] == ["/own.csv"]


def test_past_the_walk_bound_the_token_stands(world, monkeypatch):
    monkeypatch.setattr(svc, "MAX_EMPTY_PAGE_WALKS", 2)
    _in_place_files(world, Q1, [f"s3://vams-assets/b1/f{i}.csv" for i in range(40)], page_cap=3)
    body = body_of(world.run(a8(Q1, page_size=1000)))
    assert body["rows"] == [] and body["NextToken"]
    assert len(world.athena.results_calls) == 3


def test_the_walk_stops_when_the_budget_has_no_room(world, monkeypatch):
    monkeypatch.setattr(svc, "EMPTY_PAGE_WALK_MARGIN_SECONDS", 1000.0)
    _in_place_files(world, Q1, [f"s3://vams-assets/b1/f{i}.csv" for i in range(10)], page_cap=3)
    body = body_of(world.run(a8(Q1, page_size=1000)))
    assert body["rows"] == [] and body["NextToken"] and len(world.athena.results_calls) == 1


def test_other_queries_are_not_walked(world):
    """A rows-mode page with no kept rows (every row dropped by the page filter) is returned as it is."""
    db_rows_query(world, [["1", D, "ghost"]] * 3, page_cap=2)
    body = body_of(world.run(a8(Q1, page_size=1000)))
    assert body["rows"] == [] and body["NextToken"] and len(world.athena.results_calls) == 1


@pytest.mark.parametrize("target", ["get_asset_record", "asset_bucket_details"])
def test_a_failed_asset_or_bucket_read_in_the_page_filter_is_a_503(world, monkeypatch, target):
    _in_place_files(world, Q1, ["s3://vams-assets/a1/x.csv"])

    def broken(*args, **kwargs):
        raise client_error("ProvisionedThroughputExceededException", "Read")

    monkeypatch.setattr(svc, target, broken)
    for request in (a8(Q1), a9(Q1)):
        response = world.run(request)
        assert response["statusCode"] == 503 and body_of(response) == {"message": "Service unavailable"}
