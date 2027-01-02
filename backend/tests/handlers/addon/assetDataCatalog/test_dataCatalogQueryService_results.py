# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The results route (results, paged) and the resolve route (file identities) of the query service. Tables are moto; Athena is a fake with
real paging. Every error case asserts the full JSON body."""

import json
from unittest.mock import MagicMock

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogAuthzScope as scope_module
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryResults as res
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc
from common.bucketRegistrations import BUCKET_NOT_CONNECTED_MESSAGE
from models.addon.assetDataCatalog import PagingToken, decode_paging_token, encode_paging_token

from .query_lifecycle_world import (
    A, CLAIMS, D, OTHER_CLAIMS, Q1, a8, a9, a4, body_of, client_error, event, make_world, rest_event)

pytestmark = pytest.mark.unit

NOT_FOUND = {"message": "Query not found", "code": "DATA_CATALOG_QUERY_NOT_FOUND"}
NOT_READY = {"message": "Query results are available only after the query succeeds",
             "code": "DATA_CATALOG_QUERY_INVALID"}
NOT_FILES = {"message": "Only a files-mode query can be resolved", "code": "DATA_CATALOG_QUERY_INVALID"}
BAD_TOKEN = {"message": "Invalid paging token", "code": "DATA_CATALOG_QUERY_INVALID"}
QUARANTINE_TEXT = {"message": "Asset is quarantined and cannot be queried"}
FILE_COLUMNS = [{"name": n, "type": "string"} for n in ("database_id", "asset_id", "relative_key", "version_id")]
DB_ROWS_HIDDEN = {"databaseId": "h0", "assetId": "h1"}
Q2 = "2" * 32


@pytest.fixture
def world(monkeypatch):
    with make_world(monkeypatch) as w:
        w.asset()
        yield w


@pytest.fixture
def quarantine_on(world, monkeypatch):
    monkeypatch.setenv("COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD", "true")
    return world


def db_rows_query(world, rows, query_id=Q1, **kwargs):
    """A database-scope rows query: one visible column and the hidden database and asset ids."""
    return world.finished_query(query_id, rows=rows, asset_id=None, aliases=("c0", "h0", "h1"),
                                types=("varchar", "varchar", "varchar"),
                                columns=[{"name": "n", "type": "bigint"}], hidden=DB_ROWS_HIDDEN, **kwargs)


def sizes(response):
    body = body_of(response)
    return len(body["rows"]), body["NextToken"]


# --------------------------------------------------------------------------------------------------------------
# Authorization, event shape, order of checks
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("make_event", [lambda: a8(Q1), lambda: a9(Q1)])
def test_a8_a9_tier1_denied_returns_403(world, make_event):
    world.finished_query(rows=[["1"]])
    world.enforcer.tier1 = False
    response = world.run(make_event())
    assert response["statusCode"] == 403 and body_of(response) == {"message": "Not Authorized"}
    assert world.enforcer.enforce_calls == [] and world.athena.results_calls == []


def test_rest_event_shape_a8_null_query_string_uses_default_page_size(world):
    world.finished_query(rows=[[str(i)] for i in range(500)])
    response = world.run(rest_event("GET", f"/addon/data-catalog/queries/{Q1}/results", {"queryId": Q1}))
    assert response["statusCode"] == 200
    assert len(body_of(response)["rows"]) == 200
    assert world.athena.results_calls[0]["MaxResults"] == 201


def test_rest_event_shape_a9(world):
    world.finished_query(rows=[["db1", "a1", "/a.csv", "v1"]], mode="files", aliases=("c0", "c1", "c2", "c3"),
                         types=("varchar",) * 4, columns=FILE_COLUMNS)
    response = world.run(rest_event("POST", f"/addon/data-catalog/queries/{Q1}/resolve", {"queryId": Q1}))
    assert response["statusCode"] == 200 and len(body_of(response)["files"]) == 1


@pytest.mark.parametrize("make_event", [a8, a9])
def test_a8_a9_owner_and_tier2(world, make_event):
    world.finished_query(rows=[["1"]], mode="files", aliases=("c0",), types=("bigint",))
    world.claims = OTHER_CLAIMS
    for query_id in (Q1, Q2, "bad id"):  # another user's, unknown and malformed ids answer alike
        response = world.run(make_event(query_id))
        assert response["statusCode"] == 404 and body_of(response) == NOT_FOUND
    world.claims = CLAIMS
    world.enforcer.tier2 = False
    response = world.run(make_event(Q1))
    assert response["statusCode"] == 403 and body_of(response) == {"message": "Not Authorized"}
    assert world.athena.results_calls == []


def test_an_expired_record_answers_404(world):
    world.finished_query(rows=[["1"]], extra={"expiresAt": 1})
    response = world.run(a8(Q1))
    assert response["statusCode"] == 404 and body_of(response) == NOT_FOUND


def test_a8_before_succeeded_400(world):
    _, query_id = world.start()
    response = world.run(a8(query_id))
    assert response["statusCode"] == 400 and body_of(response) == NOT_READY
    assert world.athena.results_calls == []


@pytest.mark.parametrize("state", ["FAILED", "CANCELLED"])
def test_a8_failed_and_cancelled_queries_are_not_ready(world, state):
    _, query_id = world.start()
    world.athena.set_all(state)
    response = world.run(a8(query_id))
    assert response["statusCode"] == 400 and body_of(response) == NOT_READY


def test_a8_serves_a_query_athena_has_finished(world):
    _, query_id = world.start()
    execution = world.query_row(query_id)["athenaQueryExecutionIds"][0]
    world.athena.set_all("SUCCEEDED", scanned=10)
    world.athena.set_results(execution, ["c0"], [["a"], ["b"]], ["varchar"])
    response = world.run(a8(query_id))
    assert response["statusCode"] == 200 and body_of(response)["rows"] == [["a"], ["b"]]
    assert world.query_row(query_id)["status"] == "SUCCEEDED"


def test_a8_tampered_token_400(world):
    world.finished_query(rows=[[str(i)] for i in range(10)])
    for token in ("not base64!", "e30", encode_paging_token(PagingToken(1, Q2, 0, None, 0)),
                  encode_paging_token(PagingToken(1, Q1, 5, None, 0)), "A" * 2000):
        response = world.run(a8(Q1, token=token))
        assert response["statusCode"] == 400 and body_of(response) == BAD_TOKEN, token[:20]
    assert world.athena.results_calls == []
    too_long = world.run(a8(Q1, token="A" * 3000))  # the model refuses it before the token is read
    assert too_long["statusCode"] == 400


def test_a8_forged_athena_token_400_and_no_leak(world):
    world.finished_query(rows=[[str(i)] for i in range(10)])
    forged = encode_paging_token(PagingToken(1, Q1, 0, "ex-other-1:1", 0))
    response = world.run(a8(Q1, token=forged))
    assert response["statusCode"] == 400 and body_of(response) == BAD_TOKEN
    assert "ex-other" not in response["body"]


def test_a8_a_token_of_one_query_does_not_open_another(world):
    world.finished_query(Q1, rows=[[str(i)] for i in range(10)])
    world.finished_query(Q2, rows=[[str(i)] for i in range(10, 20)])
    first = body_of(world.run(a8(Q1, page_size=3)))
    response = world.run(a8(Q2, token=first["NextToken"]))
    assert response["statusCode"] == 400 and body_of(response) == BAD_TOKEN
    other_user = body_of(world.run(a8(Q1, token=first["NextToken"], page_size=3)))
    assert other_user["rows"] == [["3"], ["4"], ["5"]]
    world.claims = OTHER_CLAIMS
    response = world.run(a8(Q1, token=first["NextToken"]))
    assert response["statusCode"] == 404 and body_of(response) == NOT_FOUND


def test_a8_page_size_default_200_max_1000(world):
    world.finished_query(rows=[["1"]])
    response = world.run(a8(Q1, page_size=1001))
    assert response["statusCode"] == 400
    assert body_of(response) == {"message": "pageSize: ensure this value is less than or equal to 1000",
                                 "code": "DATA_CATALOG_QUERY_INVALID"}
    response = world.run(a8(Q1, page_size=0))
    assert body_of(response) == {"message": "pageSize: ensure this value is greater than or equal to 1",
                                 "code": "DATA_CATALOG_QUERY_INVALID"}
    assert body_of(world.run(a8(Q1, page_size=1000)))["rows"] == [["1"]]
    assert world.athena.results_calls[-1]["MaxResults"] <= 1000


def test_a8_large_integer_survives_json(world):
    world.finished_query(rows=[["1730000000123456789"], ["9007199254740991"], [None]], types=("bigint",),
                         columns=[{"name": "big", "type": "bigint"}])
    body = json.loads(world.run(a8(Q1))["body"])
    assert body["rows"] == [["1730000000123456789"], [9007199254740991], [None]]
    assert body["columns"] == [{"name": "big", "type": "bigint"}]


def test_a8_cell_types_null_map_struct_array(world):
    world.finished_query(
        rows=[["{a=1}", "[1, 2]", "{x=1, y=a}", None, "2026-01-02 03:04:05.678", "NaN", "true"]],
        aliases=tuple(f"c{i}" for i in range(7)),
        types=("map(varchar, bigint)", "array(bigint)", "row(x integer, y varchar)", "varchar", "timestamp",
               "double", "boolean"),
        columns=[{"name": f"k{i}", "type": "string"} for i in range(7)])
    row = body_of(world.run(a8(Q1)))["rows"][0]
    assert row == ["{a=1}", "[1, 2]", "{x=1, y=a}", None, "2026-01-02T03:04:05.678Z", "NaN", True]


def test_a8_next_token_round_trips(world):
    world.finished_query(rows=[[str(i)] for i in range(5)])
    first = body_of(world.run(a8(Q1, page_size=2)))
    assert first["rows"] == [["0"], ["1"]] and first["NextToken"]
    second = body_of(world.run(a8(Q1, token=first["NextToken"], page_size=2)))
    assert second["rows"] == [["2"], ["3"]]
    last = body_of(world.run(a8(Q1, token=second["NextToken"], page_size=2)))
    assert last["rows"] == [["4"]] and last["NextToken"] is None


def test_a8_multi_chunk_database_query_returns_chunks_in_order(world):
    rows = [[[str(i)] for i in range(chunk * 3, chunk * 3 + 3)] for chunk in range(3)]
    world.finished_query(rows=rows, chunks=3, extra={"warnings": ["order:perChunk"]})
    seen, token, pages = [], None, 0
    while True:
        body = body_of(world.run(a8(Q1, token=token, page_size=2)))
        seen.extend(row[0] for row in body["rows"])
        pages += 1
        assert body["warnings"] == ["order:perChunk"]
        token = body["NextToken"]
        if token is None:
            break
    assert seen == [str(i) for i in range(9)] and pages >= 3


def test_a8_truncated_follows_the_row_counts(world):
    world.finished_query(rows=[["1"]], limit=5, output_rows=[5])
    assert body_of(world.run(a8(Q1)))["truncated"] is True
    world.finished_query(Q2, rows=[["1"]], limit=5, output_rows=[4])
    assert body_of(world.run(a8(Q2)))["truncated"] is False


def test_a8_reads_missing_row_counts_from_athena_and_keeps_them(world):
    world.finished_query(rows=[["1"]], limit=5, output_rows=None)
    world.athena.output_rows = 5
    assert body_of(world.run(a8(Q1)))["truncated"] is True
    assert world.athena.stats_reads == 1
    assert world.query_row(Q1)["chunkOutputRows"] == [5]
    world.run(a8(Q1))
    assert world.athena.stats_reads == 1  # read once, then stored


def test_a8_row_counts_unavailable_reports_truncated_and_logs(world):
    world.finished_query(rows=[["1"]], limit=5, output_rows=None)
    world.athena.fail_stats = True
    body = body_of(world.run(a8(Q1)))
    assert body["rows"] == [["1"]] and body["truncated"] is True
    assert "chunkOutputRows" not in world.query_row(Q1)


# --------------------------------------------------------------------------------------------------------------
# Database scope: the page filter, on every page
# --------------------------------------------------------------------------------------------------------------

def test_a8_database_scope_post_filter_drops_rows_with_warning(world):
    world.asset("a2")
    world.asset("a3")
    db_rows_query(world, [["1", D, "a1"], ["2", D, "a2"], ["3", D, "a3"]])
    world.enforcer.classes[D] = "FULL"
    body = body_of(world.run(a8(Q1)))
    assert body["rows"] == [["1"], ["2"], ["3"]] and body["warnings"] == [] and world.enforcer.enforce_calls == []
    world.enforcer.classes[D] = "PARTIAL"
    world.enforcer.denied = {"a2"}
    body = body_of(world.run(a8(Q1)))
    assert body["rows"] == [["1"], ["3"]] and body["warnings"] == ["truncated:rows"]
    assert world.enforcer.enforce_calls


def test_a8_database_scope_drops_archived_missing_and_uncapable_assets(world):
    world.asset("arch", status="archived")
    world.asset("nocap", caps=())
    db_rows_query(world, [["1", D, "a1"], ["2", D, "arch"], ["3", D, "ghost"], ["4", D, "nocap"], ["5", "other", "a1"]])
    body = body_of(world.run(a8(Q1)))
    assert body["rows"] == [["1"]] and body["warnings"] == ["truncated:rows"]


def test_a8_page_filter_uses_the_callers_current_class_every_page(world):
    world.asset("a2")
    db_rows_query(world, [["1", D, "a1"], ["2", D, "a2"], ["3", D, "a2"]], extra={"scopeClass": "FULL"})
    first = body_of(world.run(a8(Q1, page_size=1)))
    assert first["rows"] == [["1"]]
    world.enforcer.classes[D] = "PARTIAL"  # the caller's access changed between pages
    world.enforcer.denied = {"a2"}
    second = body_of(world.run(a8(Q1, token=first["NextToken"], page_size=2)))
    assert second["rows"] == [] and second["warnings"] == ["truncated:rows"]


def test_a8_database_scope_none_class_403(world):
    db_rows_query(world, [["1", D, "a1"]])
    world.enforcer.classes[D] = "NONE"
    response = world.run(a8(Q1))
    assert response["statusCode"] == 403 and body_of(response) == {"message": "Not Authorized"}


def same_scope(monkeypatch, digest="0" * 64):
    """The caller's scope over the database now, as the digest the stored aggregate was computed from."""
    monkeypatch.setattr(svc, "build_database_scope", lambda *a, **k: MagicMock(scope_digest=digest))


def test_a8_database_scope_aggregate_is_returned_as_computed(world, monkeypatch):
    same_scope(monkeypatch)
    world.finished_query(rows=[["12"]], asset_id=None, mode="aggregate", aliases=("c0",), types=("bigint",),
                         columns=[{"name": "n", "type": "bigint"}])
    body = body_of(world.run(a8(Q1)))
    assert body["rows"] == [[12]] and body["warnings"] == []


def test_a8_unresolved_asset_rows_503(world, monkeypatch):
    db_rows_query(world, [["1", D, "a1"]])

    def unavailable(*args, **kwargs):
        raise scope_module.DataCatalogScopeUnavailable("batch")

    monkeypatch.setattr(svc, "authorize_page", unavailable)
    response = world.run(a8(Q1))
    assert response["statusCode"] == 503 and body_of(response) == {"message": "Service unavailable"}


def test_a8_deny_all_database_query_returns_no_rows(world):
    world.finished_query(rows=None, chunks=0, asset_id=None, aliases=("c0",), types=("bigint",),
                         output_rows=[])
    body = body_of(world.run(a8(Q1)))
    assert body["rows"] == [] and body["NextToken"] is None and body["truncated"] is False


# --------------------------------------------------------------------------------------------------------------
# Quarantine (OD-7 (a))
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("make_event", [a8, a9])
def test_a8_a9_asset_scope_quarantined_answers_the_refusal(quarantine_on, make_event):
    world = quarantine_on
    world.finished_query(rows=[["1"]], mode="files", aliases=("c0",), types=("bigint",))
    world.quarantine()
    response = world.run(make_event(Q1))
    assert response["statusCode"] == 400 and body_of(response) == QUARANTINE_TEXT
    assert world.athena.results_calls == []


def test_a8_a9_quarantine_checked_after_the_scope_recheck(quarantine_on):
    world = quarantine_on
    world.finished_query(rows=[["1"]], mode="files")
    world.quarantine()
    world.enforcer.tier2 = False
    for make_event in (a8, a9):
        assert world.run(make_event(Q1))["statusCode"] == 403


def test_a8_quarantine_with_a_granted_exception_serves(quarantine_on):
    quarantine_on.finished_query(rows=[["1"]])
    quarantine_on.quarantine(exception=True)
    assert quarantine_on.run(a8(Q1))["statusCode"] == 200


def test_a8_database_scope_quarantined_rows_dropped(quarantine_on, monkeypatch):
    world = quarantine_on
    world.asset("a2")
    world.quarantine("a2")
    db_rows_query(world, [["1", D, "a1"], ["2", D, "a2"]])
    from common.compliance import quarantineGuard
    never = MagicMock(side_effect=AssertionError("database scope never uses the asset refusal"))
    monkeypatch.setattr(quarantineGuard, "check_quarantine_block", never)
    body = body_of(world.run(a8(Q1)))
    assert body["rows"] == [["1"]] and body["warnings"] == ["excluded:quarantined"]


def test_a8_aggregate_with_a_changed_scope_is_refused_with_the_generic_403(world, monkeypatch):
    same_scope(monkeypatch, digest="1" * 64)
    world.finished_query(rows=[["12"]], asset_id=None, mode="aggregate", aliases=("c0",), types=("bigint",),
                         columns=[{"name": "n", "type": "bigint"}])
    response = world.run(a8(Q1))
    assert response["statusCode"] == 403 and body_of(response) == {"message": "Not Authorized"}
    assert world.athena.results_calls == []


def test_a8_aggregate_the_caller_can_no_longer_scope_is_refused_with_the_generic_403(world, monkeypatch):
    def forbidden(*args, **kwargs):
        raise scope_module.DataCatalogScopeForbidden()

    monkeypatch.setattr(svc, "build_database_scope", forbidden)
    world.finished_query(rows=[["12"]], asset_id=None, mode="aggregate", aliases=("c0",), types=("bigint",),
                         columns=[{"name": "n", "type": "bigint"}])
    assert world.run(a8(Q1))["statusCode"] == 403


def test_a8_aggregate_computed_before_quarantine_is_returned_as_computed(quarantine_on, monkeypatch):
    same_scope(monkeypatch)
    world = quarantine_on
    world.quarantine()
    world.finished_query(rows=[["12"]], asset_id=None, mode="aggregate", aliases=("c0",), types=("bigint",),
                         columns=[{"name": "n", "type": "bigint"}])
    body = body_of(world.run(a8(Q1)))
    assert body["rows"] == [[12]] and body["warnings"] == []


def test_a8_quarantine_read_failure_fails_closed(quarantine_on, monkeypatch):
    quarantine_on.finished_query(rows=[["1"]])
    broken = MagicMock()
    broken.batch_get_item.side_effect = client_error("ProvisionedThroughputExceededException", "BatchGetItem")
    monkeypatch.setattr(scope_module.quarantineGuard, "dynamodb", broken)
    response = quarantine_on.run(a8(Q1))
    assert response["statusCode"] == 503 and body_of(response) == {"message": "Service unavailable"}
    assert quarantine_on.athena.results_calls == []


def test_quarantine_off_reads_no_state(world, monkeypatch):
    world.quarantine()
    world.finished_query(rows=[["1"]])
    unread = MagicMock()
    unread.batch_get_item.side_effect = AssertionError("no read")
    monkeypatch.setattr(scope_module.quarantineGuard, "dynamodb", unread)
    assert world.run(a8(Q1))["statusCode"] == 200
    assert unread.mock_calls == []


# --------------------------------------------------------------------------------------------------------------
# The resolve route
# --------------------------------------------------------------------------------------------------------------

FILE_ALIASES = ("c0", "c1", "c2", "c3")


def file_index_query(world, rows, query_id=Q1, **kwargs):
    return world.finished_query(query_id, rows=rows, mode="files", aliases=FILE_ALIASES, types=("varchar",) * 4,
                                columns=FILE_COLUMNS, **kwargs)


def test_a9_non_files_query_400(world):
    world.finished_query(rows=[["1"]], mode="rows")
    response = world.run(a9(Q1))
    assert response["statusCode"] == 400 and body_of(response) == NOT_FILES
    assert world.athena.results_calls == []


def test_a9_before_succeeded_400(world):
    _, query_id = world.start()
    assert body_of(world.run(a9(query_id))) == NOT_READY


def test_a9_file_index_rows_resolve_to_relative_key_and_version(world):
    file_index_query(world, [[D, A, "/runs/a.csv", "v1"], [D, A, "/runs/b.csv", None]])
    body = body_of(world.run(a9(Q1)))
    assert body == {"files": [
        {"databaseId": D, "assetId": A, "relativeFileKey": "/runs/a.csv", "versionId": "v1"},
        {"databaseId": D, "assetId": A, "relativeFileKey": "/runs/b.csv", "versionId": None}],
        "NextToken": None}


def test_a9_extract_table_rows_take_ids_from_the_record(world):
    world.finished_query(rows=[["/runs/a.mcap", "v1"]], mode="files", aliases=("c2", "c3"), types=("varchar",) * 2,
                         columns=FILE_COLUMNS[2:])
    assert body_of(world.run(a9(Q1)))["files"] == [
        {"databaseId": D, "assetId": A, "relativeFileKey": "/runs/a.mcap", "versionId": "v1"}]


def in_place_query(world, paths, query_id=Q1):
    return world.finished_query(query_id, rows=[[path] for path in paths], mode="files", aliases=("h2",),
                                types=("varchar",), columns=[], hidden={"path": "h2"})


def test_a9_in_place_path_stripped_with_canonical_relative_key(world):
    in_place_query(world, ["s3://vams-assets/a1/runs/a.csv", "s3://vams-assets/a1/b.csv",
                           "s3://vams-assets/other/c.csv", "s3://elsewhere/a1/d.csv"])
    body = body_of(world.run(a9(Q1)))
    assert [item["relativeFileKey"] for item in body["files"]] == ["/runs/a.csv", "/b.csv"]
    assert all(item["versionId"] is None for item in body["files"])


def test_a9_asset_root_stored_without_a_trailing_slash_is_not_a_folder(world):
    world.assets.update_item(Key={"databaseId": D, "assetId": A}, UpdateExpression="SET assetLocation = :l",
                             ExpressionAttributeValues={":l": {"Key": "a1"}})
    in_place_query(world, ["s3://vams-assets/a1/runs/a.csv"])
    assert body_of(world.run(a9(Q1)))["files"] == []


@pytest.mark.parametrize("encoding,path", [
    ("raw", "s3://vams-assets/a1/runs/day 1/a+b é#2.csv"),
    ("percentEncoded", "s3://vams-assets/a1/runs/day%201/a%2Bb%20%C3%A9%232.csv"),
])
def test_a9_resolves_an_unusual_key_exactly(world, monkeypatch, encoding, path):
    monkeypatch.setattr(res, "IN_PLACE_PATH_ENCODING", encoding)
    file_index_query(world, [[D, A, "/runs/day 1/a+b é#2.csv", "v1"]])
    assert body_of(world.run(a9(Q1)))["files"][0]["relativeFileKey"] == "/runs/day 1/a+b é#2.csv"
    in_place_query(world, [path], query_id=Q2)
    assert body_of(world.run(a9(Q2)))["files"][0]["relativeFileKey"] == "/runs/day 1/a+b é#2.csv"


def test_a9_leaves_out_a_path_with_an_empty_segment(world):
    in_place_query(world, ["s3://vams-assets/a1/runs/a.csv", "s3://vams-assets/a1//x.csv"])
    files = body_of(world.run(a9(Q1)))["files"]
    assert [item["relativeFileKey"] for item in files] == ["/runs/a.csv"]


def test_a9_leaves_out_a_dot_segment(world):
    in_place_query(world, ["s3://vams-assets/a1/runs/./a.csv", "s3://vams-assets/a1/runs/../a.csv",
                           "s3://vams-assets/a1/ok.csv"])
    assert [i["relativeFileKey"] for i in body_of(world.run(a9(Q1)))["files"]] == ["/ok.csv"]


def test_a9_per_page_recheck_drops_denied_archived_and_missing_assets(world):
    world.asset("a2")
    world.asset("arch", status="archived")
    world.asset("denied")
    rows = [[D, "a1", "/1.csv", "v"], [D, "a2", "/2.csv", "v"], [D, "arch", "/3.csv", "v"],
            [D, "ghost", "/4.csv", "v"], [D, "denied", "/5.csv", "v"]]
    world.finished_query(Q1, rows=[row + [row[0], row[1]] for row in rows], asset_id=None, mode="files",
                         aliases=FILE_ALIASES + ("h0", "h1"), types=("varchar",) * 6, columns=FILE_COLUMNS,
                         hidden=DB_ROWS_HIDDEN)
    world.enforcer.classes[D] = "PARTIAL"
    world.enforcer.denied = {"denied"}
    assert [f["assetId"] for f in body_of(world.run(a9(Q1)))["files"]] == ["a1", "a2"]


def test_a9_distinct_per_page(world):
    file_index_query(world, [[D, A, "/a.csv", "v1"], [D, A, "/a.csv", "v1"], [D, A, "/a.csv", "v2"]])
    assert [f["versionId"] for f in body_of(world.run(a9(Q1)))["files"]] == ["v1", "v2"]


def test_a9_next_token_round_trips(world):
    file_index_query(world, [[D, A, f"/{i}.csv", "v"] for i in range(5)])
    first = body_of(world.run(a9(Q1, page_size=2)))
    assert [f["relativeFileKey"] for f in first["files"]] == ["/0.csv", "/1.csv"] and first["NextToken"]
    second = body_of(world.run(a9(Q1, token=first["NextToken"], page_size=2)))
    assert [f["relativeFileKey"] for f in second["files"]] == ["/2.csv", "/3.csv"]
    last = body_of(world.run(a9(Q1, token=second["NextToken"], page_size=2)))
    assert [f["relativeFileKey"] for f in last["files"]] == ["/4.csv"] and last["NextToken"] is None


def test_a9_invalid_bodies(world):
    file_index_query(world, [[D, A, "/a.csv", "v"]])
    for body, message in (("{", "Request body is not valid JSON"), ("[]", "Request body must be a JSON object"),
                          ('{"pageSize": 5, "x": NaN}', "Request body is not valid JSON")):
        request = a9(Q1)
        request["body"] = body
        response = world.run(request)
        assert response["statusCode"] == 400
        assert body_of(response) == {"message": message, "code": "DATA_CATALOG_QUERY_INVALID"}
    request = a9(Q1)
    request["body"] = " "
    assert world.run(request)["statusCode"] == 200
    request = a9(Q1)
    request["body"] = json.dumps({"pageSize": 2000})
    assert world.run(request)["statusCode"] == 400


def test_a9_asset_scope_disconnected_bucket_409(world):
    file_index_query(world, [[D, A, "/a.csv", "v"]])
    world.register(retired=True)
    response = world.run(a9(Q1))
    assert response["statusCode"] == 409 and body_of(response) == {"message": BUCKET_NOT_CONNECTED_MESSAGE}
    assert world.athena.results_calls == []
    world.register()
    assert world.run(a9(Q1))["statusCode"] == 200


def test_a9_disconnected_bucket_checked_after_the_scope_recheck_and_quarantine(quarantine_on):
    world = quarantine_on
    file_index_query(world, [[D, A, "/a.csv", "v"]])
    world.register(retired=True)
    world.enforcer.tier2 = False
    assert world.run(a9(Q1))["statusCode"] == 403
    world.enforcer.tier2 = True
    world.quarantine()
    response = world.run(a9(Q1))
    assert response["statusCode"] == 400 and body_of(response) == QUARANTINE_TEXT


def test_a8_and_database_scope_a9_read_no_bucket_row(world, monkeypatch):
    world.register(retired=True)
    world.finished_query(Q1, rows=[["1"]])
    db_files = world.finished_query(
        Q2, rows=[[D, A, "/a.csv", "v", D, A]], asset_id=None, mode="files", aliases=FILE_ALIASES + ("h0", "h1"),
        types=("varchar",) * 6, columns=FILE_COLUMNS, hidden=DB_ROWS_HIDDEN)
    reader = MagicMock()
    monkeypatch.setattr(svc, "buckets_table", reader)
    assert world.run(a8(Q1))["statusCode"] == 200
    assert world.run(a9(db_files))["statusCode"] == 200
    assert reader.mock_calls == []


# --------------------------------------------------------------------------------------------------------------
# Failures and the response budget
# --------------------------------------------------------------------------------------------------------------

def test_expired_results_answer_the_query_404(world):
    world.finished_query(rows=[["1"]])
    del world.athena.results[world.query_row(Q1)["athenaQueryExecutionIds"][0]]
    response = world.run(a8(Q1))
    assert response["statusCode"] == 404 and body_of(response) == NOT_FOUND


@pytest.mark.parametrize("code", ["TooManyRequestsException", "InternalServerException"])
def test_athena_failures_answer_503_without_raw_text(world, code):
    world.finished_query(rows=[["1"]])
    world.athena.inject["results"] = [client_error(code, "GetQueryResults")] * 2  # the repeat fails too
    response = world.run(a8(Q1))
    assert response["statusCode"] == 503 and body_of(response) == {"message": "Service unavailable"}
    assert "secret-bucket" not in response["body"] and "vams-assets" not in response["body"]


def test_a_huge_cell_page_stays_under_the_wire_budget(world):
    wide = "é" * 2048
    world.finished_query(rows=[[wide, wide, wide, wide] for _ in range(400)],
                         aliases=("c0", "c1", "c2", "c3"), types=("varchar",) * 4,
                         columns=[{"name": f"s{i}", "type": "string"} for i in range(4)])
    from common.responseBudget import wire_bytes
    response = world.run(a8(Q1, page_size=400))
    body = body_of(response)
    assert response["statusCode"] == 200 and 0 < len(body["rows"]) < 400 and body["NextToken"]
    assert wire_bytes(body) <= res.RESULTS_WIRE_CEILING and len(response["body"]) < 6_000_000
    rest, token, total = 0, body["NextToken"], len(body["rows"])
    while token:
        page = body_of(world.run(a8(Q1, token=token, page_size=400)))
        total += len(page["rows"])
        token = page["NextToken"]
    assert total == 400


# --------------------------------------------------------------------------------------------------------------
# Audit
# --------------------------------------------------------------------------------------------------------------

def test_a8_records_its_read(world):
    world.finished_query(rows=[[str(i)] for i in range(5)])
    first = body_of(world.run(a8(Q1, page_size=2)))
    world.run(a8(Q1, token=first["NextToken"], page_size=2))
    calls = [c for c in world.audit.call_args_list if c.args[1] == "dataCatalogQueryResultsGet"]
    assert len(calls) == 2
    assert calls[0].kwargs == {"entity_id": Q1, "database_id": D, "asset_id": A,
                               "request_parameters": {"queryId": Q1, "pageSize": 2, "continued": False},
                               "item_count": 2}
    assert calls[1].kwargs["request_parameters"]["continued"] is True
    assert first["NextToken"] not in json.dumps([[c.args[1:], c.kwargs] for c in calls], default=str)


def test_a9_records_its_read(world):
    file_index_query(world, [[D, A, f"/{i}.csv", "v"] for i in range(3)])
    world.run(a9(Q1, page_size=2))
    call = [c for c in world.audit.call_args_list if c.args[1] == "dataCatalogQueryResolve"][0]
    assert call.kwargs == {"entity_id": Q1, "database_id": D, "asset_id": A,
                           "request_parameters": {"queryId": Q1, "pageSize": 2, "continued": False},
                           "item_count": 2}


def test_a8_a9_errors_record_no_action_in_the_handler(world):
    world.finished_query(rows=[["1"]])
    world.run(a8(Q1, page_size=0))  # 400
    world.run(a8(Q2))  # 404
    world.enforcer.tier2 = False
    world.run(a8(Q1))  # 403
    world.enforcer.tier2 = True
    world.athena.inject["results"] = [client_error("InternalServerException", "GetQueryResults")] * 2
    world.run(a8(Q1))  # 503
    world.run(a9(Q1))  # 400 not a files query
    assert world.audit.call_args_list == []
