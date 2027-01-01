# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The database query route over a logical table (one asset per recording): who is included, what is counted,
and that every results page still passes the page filter and carries the asset columns."""

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogKeys as keys

from .query_lifecycle_world import (
    D, a6, a7_get, a8, body_of, make_world)

pytestmark = pytest.mark.unit

IMU = [("relative_key", "string"), ("version_id", "string"), ("log_time_ns", "bigint"),
       ("publish_time_ns", "bigint"), ("sequence", "bigint"), ("ax", "double")]
IMU_EXTRA = IMU + [("az", "double")]
IMU_CLASH = [(name, "string" if name == "ax" else kind) for name, kind in IMU]
ROWS = {"table": "imu", "select": [{"kind": "column", "ref": {"column": "ax"}}], "limit": 10}
UNKNOWN_TABLE = {"message": "Unknown table", "code": "DATA_CATALOG_QUERY_INVALID"}


@pytest.fixture
def world(monkeypatch):
    with make_world(monkeypatch) as w:
        yield w


def recording(world, asset_id, columns=IMU, columns_hash=None, source="extract", span=None, name=None):
    world.asset(asset_id, assetName=name or f"Recording {asset_id}")
    world.table(asset_id, "imu", source=source, columns=columns)
    extra = {"columnsHash": columns_hash or ("h-" + "-".join(t for _, t in columns))}
    if span is not None:
        extra.update(timeColumn=span[2] if len(span) > 2 else "log_time_ns", timeFirstNs=span[0], timeLastNs=span[1])
    key = {"databaseId:assetId": f"{D}:{asset_id}", "recordKey": "TABLE#imu"}
    world.catalog.update_item(Key=key, UpdateExpression="SET " + ", ".join(f"{k} = :{k}" for k in extra),
                              ExpressionAttributeValues={f":{k}": v for k, v in extra.items()})


def three(world):
    recording(world, "r1")
    recording(world, "r2", IMU_EXTRA)
    recording(world, "r3", IMU_CLASH)


def test_the_union_includes_readable_assets_and_counts_the_excluded(world):
    three(world)
    body = {**ROWS, "select": [{"kind": "column", "ref": {"column": "ax"}},
                               {"kind": "column", "ref": {"column": "az"}}]}
    response = world.run(a6(body))
    assert response["statusCode"] == 200, response["body"]
    answer = body_of(response)
    assert answer["assetsIncluded"] == 2
    assert answer["assetsReadable"] == 3
    assert answer["assetsExcluded"] == {"schemaMismatch": 1}
    assert "excluded:schemaMismatch" in answer["warnings"]
    text = world.athena.started[0]["QueryString"]
    assert keys.asset_key(D, "r1") in text and keys.asset_key(D, "r2") in text
    assert keys.asset_key(D, "r3") not in text
    record = world.query_row(answer["queryId"])
    assert record["assetCount"] == 2 and record["assetNameColumn"] is True and record["union"] is True


def test_a_role_that_reads_two_of_three_sees_only_those(world):
    three(world)
    world.enforcer.classes[D] = "PARTIAL"
    world.enforcer.denied = {"r2"}
    response = world.run(a6(ROWS))
    answer = body_of(response)
    # r3 clashes only on ax, which the request names: excluded; r2 is denied and never counted
    assert answer["assetsIncluded"] == 1 and answer["assetsExcluded"] == {"schemaMismatch": 1}
    text = world.athena.started[0]["QueryString"]
    assert keys.asset_key(D, "r2") not in text


def test_denied_assets_are_never_counted_as_excluded(world):
    recording(world, "r1")
    recording(world, "r2", source="inPlace")
    world.enforcer.classes[D] = "PARTIAL"
    world.enforcer.denied = {"r2"}
    answer = body_of(world.run(a6(ROWS)))
    assert answer["assetsIncluded"] == 1 and answer["assetsExcluded"] == {}
    assert answer["assetsReadable"] == 1  # the denied asset is not counted


def test_a_full_caller_over_the_cap_gets_named_assets_never_the_whole_database(world, monkeypatch):
    from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc
    monkeypatch.setattr(svc, "MAX_ASSETS_PER_DATABASE_QUERY", 2)
    for index in range(4):
        recording(world, f"r{index}")
    answer = body_of(world.run(a6(ROWS)))
    assert answer["assetsIncluded"] == 2 and "truncated:assets" in answer["warnings"]
    assert world.athena.started[0]["QueryString"].count("UNION ALL") == 1


def test_a_time_range_prunes_by_the_recorded_span(world):
    recording(world, "r1", span=(0, 99))
    recording(world, "r2", span=(100, 199))
    recording(world, "r3")
    body = {**ROWS, "where": {"kind": "timeRange", "ref": {"column": "log_time_ns"}, "from": 100, "to": 150}}
    answer = body_of(world.run(a6(body)))
    assert answer["assetsIncluded"] == 2 and answer["assetsExcluded"] == {"outOfTimeRange": 1}
    assert keys.asset_key(D, "r1") not in world.athena.started[0]["QueryString"]


def test_a_span_over_another_time_column_never_prunes(world):
    recording(world, "r1", span=(0, 99, "publish_time_ns"))
    recording(world, "r2", span=(100, 199))
    body = {**ROWS, "where": {"kind": "timeRange", "ref": {"column": "log_time_ns"}, "from": 100, "to": 150}}
    answer = body_of(world.run(a6(body)))
    assert answer["assetsIncluded"] == 2 and answer["assetsExcluded"] == {}


def test_a_table_no_readable_asset_holds_is_unknown(world):
    world.asset("a1")  # readable, catalogued, holds no imu table
    world.enforcer.classes[D] = "PARTIAL"
    recording(world, "r1")
    world.enforcer.denied = {"r1"}
    response = world.run(a6(ROWS))
    assert response["statusCode"] == 400 and body_of(response) == UNKNOWN_TABLE
    assert world.athena.started == [] and world.rows("SLOT#") == []


NOT_JOINABLE = {"message": "This table reads files in place and cannot be queried across assets. Query it from its "
                           "asset.", "code": "DATA_CATALOG_QUERY_INVALID", "reason": "tableNotJoinable"}


@pytest.mark.parametrize("source", ["inPlace", "catalog"])
def test_a_table_every_readable_holder_reads_in_place_says_why(world, source):
    # Only extract tables join: the answer says so instead of "Unknown table", and nothing starts.
    recording(world, "r1", source=source)
    recording(world, "r2", source=source)
    response = world.run(a6(ROWS))
    assert response["statusCode"] == 400 and body_of(response) == NOT_JOINABLE
    assert world.athena.started == [] and world.rows("SLOT#") == []


def test_an_in_place_table_only_a_denied_asset_holds_stays_unknown(world):
    # The reason is given only for the caller's own readable holders: an unreadable holder reveals nothing.
    world.asset("a1")
    recording(world, "r1", source="inPlace")
    world.enforcer.classes[D] = "PARTIAL"
    world.enforcer.denied = {"r1"}
    response = world.run(a6(ROWS))
    assert response["statusCode"] == 400 and body_of(response) == UNKNOWN_TABLE


def test_in_place_holders_beside_extract_holders_left_out_for_another_reason_stay_unknown(world):
    # Not every readable holder reads in place, so "query it from its asset" would not be the whole reason.
    recording(world, "r1", source="inPlace")
    recording(world, "r2", span=(0, 99))
    body = {**ROWS, "where": {"kind": "timeRange", "ref": {"column": "log_time_ns"}, "from": 100, "to": 150}}
    response = world.run(a6(body))
    assert response["statusCode"] == 400 and body_of(response) == UNKNOWN_TABLE


def test_in_place_holders_beside_a_joinable_one_are_counted_and_the_union_runs(world):
    recording(world, "r1", source="inPlace")
    recording(world, "r2")
    answer = body_of(world.run(a6(ROWS)))
    assert answer["assetsIncluded"] == 1 and answer["assetsReadable"] == 2
    assert answer["assetsExcluded"] == {"unsupportedSource": 1}


def test_no_readable_asset_at_all_is_a_finished_empty_query(world):
    world.asset("a1")
    world.enforcer.classes[D] = "PARTIAL"
    world.enforcer.denied = {"a1"}
    response = world.run(a6(ROWS))
    answer = body_of(response)
    assert response["statusCode"] == 200
    assert answer["status"] == "SUCCEEDED" and answer["assetsIncluded"] == 0 and answer["assetsReadable"] == 0
    assert world.athena.started == []


def test_results_carry_asset_id_and_name_and_pass_the_page_filter(world):
    three(world)
    answer = body_of(world.run(a6(ROWS)))
    query_id = answer["queryId"]
    record = world.query_row(query_id)
    execution_id = record["athenaQueryExecutionIds"][0]
    world.athena.set_all("SUCCEEDED")
    aliases = record["aliases"]
    assert aliases == ["c0", "c1", "h0", "h1"]
    rows = [["1.5", "r1", D, "r1"], ["2.5", "r2", D, "r2"]]
    world.athena.set_results(execution_id, aliases, rows, ["double", "varchar", "varchar", "varchar"])
    assert body_of(world.run(a7_get(query_id)))["status"] == "SUCCEEDED"
    # r2 becomes unreadable after the start: its row is dropped on the page
    world.enforcer.classes[D] = "PARTIAL"
    world.enforcer.denied = {"r2"}
    page = body_of(world.run(a8(query_id)))
    assert [column["name"] for column in page["columns"]] == ["ax", "asset_id", "asset_name"]
    assert page["rows"] == [[1.5, "r1", "Recording r1"]]
    assert "truncated:rows" in page["warnings"]


def test_per_asset_queries_are_unchanged(world):
    world.asset("a1")
    world.table("a1", "imu", columns=IMU)
    from .query_lifecycle_world import a4
    response = world.run(a4(ROWS))
    assert response["statusCode"] == 200, response["body"]
    answer = body_of(response)
    assert "assetsIncluded" not in answer
    assert "UNION" not in world.athena.started[0]["QueryString"]


def test_the_union_counts_are_on_the_record_and_every_status_read(world):
    """A query job's start is audited by the core jobCreate record; the union counts the start answers are stored
    on the query record, so every status read (the job's progress) carries them, and no add-on start record is
    written."""
    three(world)
    started = body_of(world.run(a6(ROWS)))
    counts = {name: started[name] for name in ("assetsIncluded", "assetsReadable", "assetsExcluded")}
    assert counts["assetsIncluded"] == 2
    record = world.ddb.Table(world.queries.name).get_item(
        Key={"queryKey": f"QUERY#{started['queryId']}"})["Item"]
    assert record["assetsIncluded"] == 2 and record["union"] is True
    status = body_of(world.run({"_jobCall": {"op": "status", "jobId": started["queryId"]}}))
    assert {name: status[name] for name in counts} == counts
    assert not [call for call in world.audit.call_args_list if call.args[1] == "databaseDataCatalogQueryStart"]


def test_assets_without_the_table_are_not_readable_holders(world):
    world.asset("a1")  # readable, holds no imu table
    recording(world, "r1")
    recording(world, "r2", span=(0, 99))
    body = {**ROWS, "where": {"kind": "timeRange", "ref": {"column": "log_time_ns"}, "from": 100, "to": 150}}
    answer = body_of(world.run(a6(body)))
    assert answer["assetsIncluded"] == 1 and answer["assetsReadable"] == 2
    # a1 never held imu: it is not left out (review Q2)
    assert answer["assetsExcluded"] == {"outOfTimeRange": 1}


def test_most_readable_assets_without_the_table_are_never_reported_as_left_out(world):
    """Review Q2: 3 of many readable assets hold the table; the others are not "left out"."""
    for index in range(12):
        world.asset(f"other{index}")
    recording(world, "r1")
    recording(world, "r2")
    recording(world, "r3")
    answer = body_of(world.run(a6(ROWS)))
    assert answer["assetsIncluded"] == 3 and answer["assetsReadable"] == 3
    assert answer["assetsExcluded"] == {}
    assert not any(w.startswith("excluded:") for w in answer["warnings"])


def test_a_table_glue_lost_is_reported_as_not_registered(world):
    recording(world, "r1")
    recording(world, "r2", columns_hash="h-own-layout")  # one Glue read per layout: give r2 its own
    world.glue.tables.pop(f"a_{keys.asset_key(D, 'r2')}_imu")
    answer = body_of(world.run(a6(ROWS)))
    assert answer["assetsIncluded"] == 1 and answer["assetsReadable"] == 2
    assert answer["assetsExcluded"] == {"tableNotRegistered": 1}


def test_a_summary_above_one_statement_names_the_limit_and_how_to_narrow(world, monkeypatch):
    """Review Q5: a summary across assets reads one statement; above it the 400 says the limit and the hint."""
    from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as cq
    monkeypatch.setattr(cq, "MAX_UNION_BRANCHES_PER_STATEMENT", 2)
    for asset_id in ("r1", "r2", "r3"):
        recording(world, asset_id)
    body = {"table": "imu", "mode": "aggregate",
            "select": [{"kind": "aggregate", "fn": "avg", "ref": {"column": "ax"}, "as": "m"}]}
    response = world.run(a6(body))
    assert response["statusCode"] == 400
    answer = body_of(response)
    assert answer["code"] == "DATA_CATALOG_SCOPE_TOO_LARGE"
    assert answer["maxAssetsPerSummary"] == 2 and answer["assetsInScope"] == 3
    assert "shorter time range" in answer["message"] and "asset_id" in answer["message"]
    assert world.athena.started == [] and world.rows("SLOT#") == []


def test_a_union_start_of_a_user_at_the_cap_is_refused_before_the_union_is_planned(world, monkeypatch):
    from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc

    three(world)
    world.asset()
    for _ in range(svc.MAX_CONCURRENT_QUERIES_PER_USER):
        assert world.start()[0]["statusCode"] == 200

    def not_planned(*args, **kwargs):
        raise AssertionError("a refused start must not plan the union of the database's assets")

    monkeypatch.setattr(svc, "_start_union_query", not_planned)
    response = world.run(a6(ROWS))
    assert response["statusCode"] == 429 and response["headers"]["Retry-After"] == "5"
    assert body_of(response)["code"] == "DATA_CATALOG_CONCURRENCY_LIMIT"
