# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The pure parts of the results and resolve routes: value conversion, the header row, the paging arithmetic, the response budget and
the mapping of a result row to a file identity. The Athena client is a fake; no table is read."""

import json
import os

import pytest
from botocore.exceptions import ClientError

from common.responseBudget import wire_bytes
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryResults as res
from models.addon.assetDataCatalog import (
    DataCatalogQueryBodyError,
    PagingToken,
    decode_paging_token,
    encode_paging_token,
)

from .query_lifecycle_world import FakeAthena

pytestmark = pytest.mark.unit

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "get_query_results_header_null.json")
Q = "a" * 32


def record(**fields):
    base = {"queryId": Q, "chunkCount": 1, "athenaQueryExecutionIds": ["ex0"], "aliases": ["c0"],
            "columns": [{"name": "n", "type": "bigint"}], "hidden": {}, "limit": 1000, "warnings": [],
            "chunkOutputRows": [3], "mode": "rows", "databaseId": "db1", "assetId": "a1"}
    base.update(fields)
    return base


def fake(rows, aliases=("c0",), types=("bigint",), cap=1000, chunks=1):
    athena = FakeAthena()
    for index in range(chunks):
        athena.set_results(f"ex{index}", aliases, rows if chunks == 1 else rows[index], types, cap)
    return athena


# --------------------------------------------------------------------------------------------------------------
# Conversion
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text,kind,expected", [
    ("42", "bigint", 42),
    ("1730000000123456789", "bigint", "1730000000123456789"),
    ("9007199254740991", "bigint", 9007199254740991),
    ("9007199254740992", "bigint", "9007199254740992"),
    ("-9007199254740992", "bigint", "-9007199254740992"),
    ("-9007199254740991", "bigint", -9007199254740991),
    ("7", "integer", 7),
    ("1.5", "double", 1.5),
    ("NaN", "double", "NaN"),
    ("Infinity", "double", "Infinity"),
    ("-Infinity", "double", "-Infinity"),
    ("1.50", "decimal(10,2)", "1.50"),
    ("true", "boolean", True),
    ("false", "boolean", False),
    ("2026-01-02", "date", "2026-01-02"),
    ("2026-01-02 03:04:05.678", "timestamp", "2026-01-02T03:04:05.678Z"),
    ("2026-01-02 03:04:05", "timestamp", "2026-01-02T03:04:05Z"),
    ("2026-01-02 03:04:05.678 UTC", "timestamp with time zone", "2026-01-02 03:04:05.678 UTC"),
    ("abc", "varchar", "abc"),
    ("[1, 2]", "array(integer)", "[1, 2]"),
    ("{a=1}", "map(varchar, varchar)", "{a=1}"),
    ("{x=1, y=a}", "row(x integer, y varchar)", "{x=1, y=a}"),
    ('{"a":1}', "json", '{"a":1}'),
    (None, "bigint", None),
    (None, "varchar", None),
    ("not a number", "bigint", "not a number"),
    ("maybe", "boolean", "maybe"),
])
def test_convert_value_by_type(text, kind, expected):
    value = res.convert_value(text, kind)
    assert value == expected and type(value) is type(expected)


def test_no_converted_value_is_a_json_number_a_browser_would_round():
    for text in ("9007199254740993", "-9223372036854775808", "9223372036854775807"):
        assert isinstance(res.convert_value(text, "bigint"), str)
    json.dumps(res.convert_value("NaN", "double"), allow_nan=False)


# --------------------------------------------------------------------------------------------------------------
# Header, NULL and cells (against a real Athena response)
# --------------------------------------------------------------------------------------------------------------

def _fixture():
    with open(FIXTURE, encoding="utf-8") as handle:
        return json.load(handle)


def test_header_row_stripped_by_alias_match():
    rows = _fixture()["ResultSet"]["Rows"]
    assert len(res.strip_header_row(rows, ["i", "s", "z"])) == 2


def test_header_not_stripped_when_first_row_differs():
    rows = _fixture()["ResultSet"]["Rows"]
    assert res.strip_header_row(rows, ["c0", "c1", "c2"]) == rows
    assert res.strip_header_row([], ["c0"]) == []


def test_real_response_null_cell_and_types():
    class Real:
        def get_query_results(self, **kwargs):
            return _fixture()

    page = res.read_results_page(Real(), record(aliases=["i", "s", "z"], columns=[
        {"name": "i", "type": "bigint"}, {"name": "s", "type": "string"}, {"name": "z", "type": "string"}]),
        None, 10)
    assert page.rows == [[7, "50%_off\\x", None], [42, "it's", None]]
    assert page.next_token is None and page.warnings == []


def test_cells_over_2048_truncated_with_warning():
    long_text = "x" * 5000
    page = res.read_results_page(fake([[long_text], ["short"]], types=("varchar",)), record(), None, 10)
    assert page.rows == [["x" * 2048], ["short"]]
    assert page.warnings == ["truncated:cells"]


# --------------------------------------------------------------------------------------------------------------
# Paging
# --------------------------------------------------------------------------------------------------------------

def _rows(count, start=0):
    return [[str(start + index)] for index in range(count)]


def test_page_asks_only_for_what_it_needs_and_the_athena_token_advances():
    athena = fake(_rows(10))
    page = res.read_results_page(athena, record(), None, 4)
    assert [row[0] for row in page.rows] == [0, 1, 2, 3]
    assert athena.results_calls[0]["MaxResults"] == 5  # the header and four rows
    assert page.next_token == PagingToken(1, Q, 0, "ex0:4", 0)
    second = res.read_results_page(athena, record(), page.next_token, 4)
    assert [row[0] for row in second.rows] == [4, 5, 6, 7]
    assert second.next_token == PagingToken(1, Q, 0, "ex0:8", 0)
    third = res.read_results_page(athena, record(), second.next_token, 4)
    assert [row[0] for row in third.rows] == [8, 9] and third.next_token is None


def test_skip_rows_are_dropped_and_leftover_rows_keep_the_skip_token():
    athena = fake(_rows(10), cap=1000)
    # A response that holds more rows than the page takes (Athena may return more than MaxResults only when its own
    # page is larger): the skip count carries the position inside it.
    athena.results["ex0"]["cap"] = 1000
    page = res.read_results_page(athena, record(), PagingToken(1, Q, 0, "ex0:2", 3), 2)
    assert [row[0] for row in page.rows] == [5, 6]  # rows 2.. of the page, three skipped
    assert page.next_token == PagingToken(1, Q, 0, "ex0:7", 0)


def test_a_cut_page_token_resumes_at_the_same_athena_page():
    page = res.ResultsPage([[1], [2], [3]], PagingToken(1, Q, 0, "tok", 0), [], Q, 0, "ex0:2", 3)
    assert page.resume_at(2) == PagingToken(1, Q, 0, "ex0:2", 5)


def test_page_crossing_athena_page_moves_token():
    athena = fake(_rows(10), cap=4)  # an Athena page holds the header and three rows, then three more each
    page = res.read_results_page(athena, record(), None, 200)
    assert [row[0] for row in page.rows] == [0, 1, 2]
    assert page.next_token == PagingToken(1, Q, 0, "ex0:3", 0)
    follow = res.read_results_page(athena, record(), page.next_token, 200)
    assert [row[0] for row in follow.rows] == [3, 4, 5, 6]
    assert follow.next_token.t == "ex0:7" and follow.next_token.s == 0


def test_last_page_of_chunk_moves_to_next_chunk():
    athena = fake([_rows(2), _rows(2, 10)], chunks=2)
    both = record(chunkCount=2, athenaQueryExecutionIds=["ex0", "ex1"])
    page = res.read_results_page(athena, both, None, 200)
    assert page.next_token == PagingToken(1, Q, 1, None, 0)
    last = res.read_results_page(athena, both, page.next_token, 200)
    assert [row[0] for row in last.rows] == [10, 11] and last.next_token is None


def test_last_page_of_query_has_no_next_token():
    page = res.read_results_page(fake(_rows(2)), record(), None, 200)
    assert page.next_token is None


def test_zero_rows_and_a_header_only_chunk():
    page = res.read_results_page(fake([]), record(), None, 200)
    assert page.rows == [] and page.next_token is None
    assert res.read_results_page(FakeAthena(), record(athenaQueryExecutionIds=[], chunkCount=0), None, 5).rows == []


def test_every_page_of_a_long_result_is_read_once_each_row():
    athena = fake(_rows(2500), cap=1000)
    seen, token = [], None
    for _ in range(50):
        page = res.read_results_page(athena, record(), token, 700)
        seen.extend(row[0] for row in page.rows)
        token = page.next_token
        if token is None:
            break
    assert seen == list(range(2500))


def test_a_page_never_asks_for_more_than_1000_rows_or_the_fetch_budget():
    athena = fake(_rows(5))
    res.read_results_page(athena, record(), PagingToken(1, Q, 0, None, 3), 1000)
    assert athena.results_calls[0]["MaxResults"] == 1000
    wide = record(columns=[{"name": f"c{i}", "type": "string"} for i in range(64)], aliases=[f"c{i}" for i in range(64)])
    athena = fake([], aliases=wide["aliases"], types=("varchar",) * 64)
    res.read_results_page(athena, wide, None, 1000)
    asked = athena.results_calls[0]["MaxResults"]
    assert asked == max(1, res.RESULTS_FETCH_BUDGET_BYTES // res.estimated_row_bytes(wide)) and asked < 1000


def test_fetch_budget_lowers_max_results():
    narrow = record(columns=[{"name": "n", "type": "bigint"}])
    wide = record(columns=[{"name": "s", "type": "string"}] * 10, aliases=["c0"] * 10)
    assert res.max_results_for(narrow, 1000) == 1000
    assert res.max_results_for(wide, 1000) == res.RESULTS_FETCH_BUDGET_BYTES // res.estimated_row_bytes(wide)
    assert res.max_results_for(wide, 3) == 3


def test_expired_results_without_a_token_and_a_forged_token_are_told_apart():
    with pytest.raises(res.ResultsUnavailable):
        res.read_results_page(FakeAthena(), record(), None, 5)
    athena = fake(_rows(5), cap=3)
    with pytest.raises(DataCatalogQueryBodyError, match="Invalid paging token"):
        res.read_results_page(athena, record(), PagingToken(1, Q, 0, "ex9:1", 0), 5)


def test_results_that_expire_between_pages_are_a_missing_query_not_a_bad_token():
    athena = fake(_rows(5), cap=3)
    page = res.read_results_page(athena, record(), None, 200)
    del athena.results["ex0"]  # the results bucket's lifecycle removed them
    with pytest.raises(res.ResultsUnavailable):
        res.read_results_page(athena, record(), page.next_token, 5)


def test_other_athena_errors_propagate():
    class Throttled:
        def get_query_results(self, **kwargs):
            raise ClientError({"Error": {"Code": "TooManyRequestsException", "Message": "x"}}, "GetQueryResults")

    with pytest.raises(ClientError):
        res.read_results_page(Throttled(), record(), None, 5)


# --------------------------------------------------------------------------------------------------------------
# The response
# --------------------------------------------------------------------------------------------------------------

def test_hidden_columns_stripped_and_names_logical():
    rec = record(aliases=["c0", "h0", "h1"], columns=[{"name": "n", "type": "bigint"}],
                 hidden={"databaseId": "h0", "assetId": "h1"}, assetId=None, mode="rows")
    page = res.ResultsPage([[1, "db1", "a1"]], None, [], Q, 0, None, 0)
    body = res.results_response(rec, page)
    assert body["columns"] == [{"name": "n", "type": "bigint"}] and body["rows"] == [[1]]
    assert body["NextToken"] is None


def test_multi_chunk_warning_comes_from_the_record_only_when_stored():
    page = res.ResultsPage([[1]], None, [], Q)
    assert res.results_response(record(warnings=["order:perChunk", "ignoredField:x", "catalog:building"]),
                                page)["warnings"] == ["order:perChunk"]
    assert res.results_response(record(), page)["warnings"] == []


@pytest.mark.parametrize("counts,limit,expected", [
    ([5], 5, True), ([4], 5, False), ([5, 1], 5, True), ([], 5, False), (None, 5, True), ("x", 5, True)])
def test_truncated_true_when_a_chunk_hit_its_limit(counts, limit, expected):
    rec = record(limit=limit)
    if counts is None:
        rec.pop("chunkOutputRows")
    else:
        rec["chunkOutputRows"] = counts
    assert res.query_truncated(rec) is expected


def test_page_filter_marks_and_warnings():
    page = res.ResultsPage([[1], [2], [3]], None, [], Q)

    def only_second(rows):
        return [False, True, False], True, True

    body = res.results_response(record(), page, post_filter=only_second)
    assert body["rows"] == [[2]]
    assert body["warnings"] == ["truncated:rows", "excluded:quarantined"]

    def quarantine_only(rows):
        return [True, False, True], False, True

    body = res.results_response(record(), page, post_filter=quarantine_only)
    assert body["rows"] == [[1], [3]] and body["warnings"] == ["excluded:quarantined"]


def _wide_page(count, width):
    return res.ResultsPage([["é" * width] for _ in range(count)], PagingToken(1, Q, 0, "t", 0), [], Q, 0, None, 0)


def test_page_ends_early_at_the_response_ceiling():
    page = _wide_page(1000, 2000)  # 1000 rows of 2000 non-ASCII characters: far over 5 MiB on the wire
    body = res.results_response(record(), page)
    assert 0 < len(body["rows"]) < 1000
    assert wire_bytes(body) <= res.RESULTS_WIRE_CEILING
    resume = decode_paging_token(body["NextToken"], Q, 1)
    assert (resume.c, resume.t, resume.s) == (0, None, len(body["rows"]))


def test_a_cut_page_resumes_after_the_rows_the_filter_dropped_before_the_cut():
    page = _wide_page(1000, 2000)
    drop_first_two = lambda rows: ([False, False] + [True] * (len(rows) - 2), True, False)  # noqa: E731
    body = res.results_response(record(), page, post_filter=drop_first_two)
    resume = decode_paging_token(body["NextToken"], Q, 1)
    assert resume.s == len(body["rows"]) + 2


def test_final_wire_check_drops_rows_over_5632_kib(monkeypatch):
    # The running estimate passes (a large ceiling), the authoritative whole-body check does not.
    monkeypatch.setattr(res, "RESULTS_RESPONSE_BYTE_CEILING", 10 * 1024 * 1024)
    page = _wide_page(1000, 2000)
    body = res.results_response(record(), page)
    assert 0 < len(body["rows"]) < 1000 and wire_bytes(body) <= res.RESULTS_WIRE_CEILING
    assert body["NextToken"] is not None


def test_one_huge_row_still_makes_progress():
    page = _wide_page(2, 2048)
    body = res.results_response(record(), page)
    assert len(body["rows"]) >= 1


def test_a_page_without_a_cut_carries_the_next_token_unchanged():
    page = res.ResultsPage([[1]], PagingToken(1, Q, 0, "tok", 0), [], Q)
    body = res.results_response(record(), page)
    assert decode_paging_token(body["NextToken"], Q, 1) == PagingToken(1, Q, 0, "tok", 0)


def test_the_token_round_trips_through_the_wire_form():
    token = PagingToken(1, Q, 0, "x" * 1000, 999)
    assert decode_paging_token(encode_paging_token(token), Q, 1) == token


# --------------------------------------------------------------------------------------------------------------
# Paths and resolution
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("path,encoding", [
    ("s3://vams-assets/a1/runs/day 1/a+b é#2.csv", "raw"),
    ("s3://vams-assets/a1/runs/day%201/a%2Bb%20%C3%A9%232.csv", "percentEncoded"),
])
def test_path_to_key(path, encoding):
    assert res.path_to_key(path, "vams-assets", encoding) == "a1/runs/day 1/a+b é#2.csv"


def test_path_to_key_other_bucket_and_plus_survives():
    assert res.path_to_key("s3://other-bucket/a1/x.csv", "vams-assets") is None
    assert res.path_to_key("s3://vams-assets-evil/a1/x.csv", "vams-assets") is None
    assert res.path_to_key("s3://vams-assets/a1/a+b.csv", "vams-assets", "percentEncoded") == "a1/a+b.csv"
    assert res.path_to_key("s3://vams-assets/a1/a%2Bb.csv", "vams-assets", "raw") == "a1/a%2Bb.csv"
    assert res.path_to_key(None, "vams-assets") is None


def test_the_path_form_is_raw():
    assert res.IN_PLACE_PATH_ENCODING == "raw"


ASSET_ROW = {"databaseId": "db1", "assetId": "a1", "assetLocation": {"Key": "a1/"}}
REGISTRATION = {"bucketName": "vams-assets", "baseAssetsPrefix": "/"}


def _files_record(aliases, hidden=None, assetId="a1"):
    return record(mode="files", aliases=aliases, hidden=hidden or {}, assetId=assetId,
                  columns=[{"name": "x", "type": "string"}] * len([a for a in aliases if a.startswith("c")]))


def _page(rows):
    return res.ResultsPage(rows, None, [], Q)


def test_file_index_rows_resolve_to_relative_key_and_version():
    rec = _files_record(["c0", "c1", "c2", "c3"])
    page = _page([["db1", "a1", "/runs/a.csv", "v1"], ["db1", "a1", "/runs/b.csv", None],
                  ["db1", "a1", "/runs/a.csv", "v1"], ["db1", "other", "/x.csv", "v"], ["db1", "a1", "/bad//x", "v"],
                  ["db1", "a1", "/a/../x", "v"], ["db1", "a1", "/dir/", "v"], ["db1", "a1", "no-slash", "v"]])
    files = res.resolve_page(rec, page, {}, {})
    assert files == [
        {"databaseId": "db1", "assetId": "a1", "relativeFileKey": "/runs/a.csv", "versionId": "v1"},
        {"databaseId": "db1", "assetId": "a1", "relativeFileKey": "/runs/b.csv", "versionId": None}]


def test_a_file_whose_extension_the_download_routes_refuse_is_not_named():
    rec = _files_record(["c0", "c1", "c2", "c3"])
    page = _page([["db1", "a1", "/runs/a.csv", "v1"], ["db1", "a1", "/runs/tool.exe", "v1"],
                  ["db1", "a1", "/runs/Setup.EXE", "v1"], ["db1", "a1", "/runs/b.jar", None]])
    files = res.resolve_page(rec, page, {}, {})
    assert files == [{"databaseId": "db1", "assetId": "a1", "relativeFileKey": "/runs/a.csv", "versionId": "v1"}]


def test_extract_table_rows_take_ids_from_the_record():
    rec = _files_record(["c2", "c3"])
    files = res.resolve_page(rec, _page([["/runs/a.mcap", "v1"]]), {}, {})
    assert files == [{"databaseId": "db1", "assetId": "a1", "relativeFileKey": "/runs/a.mcap", "versionId": "v1"}]


@pytest.mark.parametrize("path_for", [
    lambda key: f"s3://vams-assets/{key}",
])
def test_in_place_path_stripped_with_canonical_relative_key(path_for):
    rec = _files_record(["h2"], hidden={"path": "h2"})
    page = _page([[path_for("a1/runs/day 1/a+b é#2.csv")], [path_for("other/x.csv")],
                  [path_for("a1//x.csv")], ["s3://elsewhere/a1/y.csv"], [path_for("a1/runs/./z.csv")]])
    key = ("db1", "a1")
    files = res.resolve_page(rec, page, {key: ASSET_ROW}, {key: REGISTRATION})
    assert files == [{"databaseId": "db1", "assetId": "a1", "relativeFileKey": "/runs/day 1/a+b é#2.csv",
                      "versionId": None}]


def test_in_place_without_a_registration_or_asset_row_resolves_nothing():
    rec = _files_record(["h2"], hidden={"path": "h2"})
    page = _page([["s3://vams-assets/a1/x.csv"]])
    assert res.resolve_page(rec, page, {}, {}) == []


def test_database_scope_rows_use_the_hidden_asset_columns():
    rec = record(mode="files", assetId=None, aliases=["c0", "c1", "c2", "c3", "h0", "h1"],
                 hidden={"databaseId": "h0", "assetId": "h1"},
                 columns=[{"name": n, "type": "string"} for n in ("database_id", "asset_id", "relative_key", "version_id")])
    page = _page([["db1", "a1", "/a.csv", "v", "db1", "a1"], ["db1", "a2", "/b.csv", "v", "db1", "a2"],
                  ["db1", "a3", "/c.csv", "v", "db1", "OTHER"]])
    files = res.resolve_page(rec, page, {}, {}, keep=[True, False, True])
    assert [item["relativeFileKey"] for item in files] == ["/a.csv"]  # a2 filtered; a3's ids disagree


def test_resolve_response_ends_early_and_resumes():
    rec = _files_record(["c2", "c3"])
    rows = [[f"/{'é' * 1000}{index}", "v"] for index in range(1000)]
    page = res.ResultsPage(rows, None, [], Q)
    resolved = res.resolve_rows(rec, page, [True] * 1000, {}, {})
    body = res.resolve_response(rec, page, resolved)
    assert 0 < len(body["files"]) < 1000 and wire_bytes(body) <= res.RESULTS_WIRE_CEILING
    assert decode_paging_token(body["NextToken"], Q, 1).s == len(body["files"])
