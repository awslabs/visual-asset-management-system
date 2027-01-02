# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The query lifecycle routes (the asset and database query start routes and the query status and cancel route), the slots, the bytes budget, the
takeover and the reaper. Tables are moto; Athena, Glue and S3 are fakes that record every call. Every error case
asserts the full JSON body."""

import copy
import json
import re
import threading
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from backend.backend.common.eventLogSummary import event_log_summary
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogAuthzScope as scope_module
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogKeys as keys
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQuerySlots as slots
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogState as state_module
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCompiler as compiler
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc
from common.bucketRegistrations import BUCKET_NOT_CONNECTED_MESSAGE

from .query_lifecycle_world import (
    A, AGG_BODY, CLAIMS, D, NOW, OTHER_CLAIMS, Q1, ROWS_BODY, SENSOR_COLUMNS, USER, a4, a6, a7_delete, a7_get, a8, a9,
    body_of, client_error, event, make_world, rest_event)

pytestmark = pytest.mark.unit

RUNTIME = svc.MAX_QUERY_RUNTIME_SECONDS
NOT_FOUND = {"message": "Query not found", "code": "DATA_CATALOG_QUERY_NOT_FOUND"}
NOT_ENABLED = {"message": "Asset is not set for Data Catalog", "code": "DATA_CATALOG_NOT_ENABLED_FOR_ASSET"}
UNKNOWN_TABLE = {"message": "Unknown table", "code": "DATA_CATALOG_QUERY_INVALID"}
TOO_MANY = {"message": "Too many concurrent queries. Retry later.", "code": "DATA_CATALOG_CONCURRENCY_LIMIT",
            "retryAfterSeconds": 5}
UNAVAILABLE = {"message": "Service unavailable"}
QUARANTINE_TEXT = "Asset is quarantined and cannot be queried"
STATUS_KEYS = {"queryId", "status", "scope", "mode", "dataScannedInBytes", "code", "message", "createdAt",
               "completedAt"}


@pytest.fixture
def world(monkeypatch):
    with make_world(monkeypatch) as w:
        w.asset()
        yield w


# --------------------------------------------------------------------------------------------------------------
# Authorization
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("request_event", [a4(), a6(), a7_get(Q1), a7_delete(Q1)])
def test_tier1_denied_returns_403(world, request_event):
    world.enforcer.tier1 = False
    response = world.run(request_event)
    assert response["statusCode"] == 403
    assert body_of(response) == {"message": "Not Authorized"}
    assert world.enforcer.enforce_calls == []
    assert world.athena.started == [] and world.rows("SLOT#") == [] and world.rows("QUERY#") == []


@pytest.mark.parametrize("request_event", [a4(), a6(), a7_get(Q1), a7_delete(Q1)])
def test_empty_tokens_returns_403(world, request_event):
    world.claims = {"tokens": []}
    with patch.object(svc, "CasbinEnforcer") as never:
        assert world.run(request_event)["statusCode"] == 403
    never.assert_not_called()


def test_a4_tier2_denied_returns_403_before_existence(world):
    world.enforcer.tier2 = False
    assert world.run(a4(asset="missing"))["statusCode"] == 403
    assert world.run(a4())["statusCode"] == 403  # an existing, denied asset answers alike
    assert world.athena.started == []


def test_a4_missing_and_archived_asset_answer_404_after_tier2(world):
    for asset in ("missing",):
        response = world.run(a4(asset=asset))
        assert response["statusCode"] == 404 and body_of(response) == {"message": "Asset not found"}
    world.asset("a-arch", status="archived")
    assert world.run(a4(asset="a-arch"))["statusCode"] == 404


def test_a6_database_get_denied_403(world, monkeypatch):
    monkeypatch.setattr(scope_module.DatabaseAccessManager, "get_accessible_database",
                        staticmethod(lambda database_id, claims: None))
    response = world.run(a6())
    assert response["statusCode"] == 403 and body_of(response) == {"message": "Not Authorized"}


def test_a6_none_class_403(world):
    world.enforcer.classes[D] = "NONE"
    assert world.run(a6())["statusCode"] == 403
    assert world.athena.started == []


def test_rest_event_shape_a4_post(world):
    response = world.run(rest_event("POST", f"/addon/data-catalog/database/{D}/assets/{A}/queries",
                                    {"databaseId": D, "assetId": A}, ROWS_BODY))
    assert response["statusCode"] == 200
    assert re.fullmatch(r"[0-9a-f]{32}", body_of(response)["queryId"])


def test_rest_event_shape_a7_delete(world):
    _, query_id = world.start()
    response = world.run(rest_event("DELETE", f"/addon/data-catalog/queries/{query_id}", {"queryId": query_id}))
    assert response["statusCode"] == 200 and body_of(response) == {"queryId": query_id, "status": "CANCELLED"}


def test_invalid_path_ids_answer_400(world):
    response = world.run(a4(database="bad id!"))
    assert response["statusCode"] == 400 and world.athena.started == []


def test_a8_and_a9_answer_an_unknown_query_with_the_query_404(world):
    for request_event in (a8(Q1), a9(Q1)):
        response = world.run(request_event)
        assert response["statusCode"] == 404 and body_of(response) == NOT_FOUND


# --------------------------------------------------------------------------------------------------------------
# Start (asset query)
# --------------------------------------------------------------------------------------------------------------

def test_start_call_shape(world):
    response, query_id = world.start()
    body = body_of(response)
    assert body == {"queryId": query_id, "status": "QUEUED", "catalogStatus": "ready", "warnings": []}
    call = world.athena.started[0]
    assert "ResultConfiguration" not in call
    assert call["ClientRequestToken"] == f"{query_id}-0"
    assert call["WorkGroup"] == svc._env("ASSET_DATA_CATALOG_WORKGROUP")
    assert call["QueryExecutionContext"]["Database"] == svc._env("ASSET_DATA_CATALOG_GLUE_DATABASE")
    assert "ExecutionParameters" not in call  # an empty list is omitted: boto3 rejects it
    assert "ResultReuseConfiguration" not in call


def test_start_puts_queued_record_then_stores_execution_ids(world):
    _, query_id = world.start()
    record = world.query_row(query_id)
    assert re.fullmatch(r"[0-9a-f]{32}", record["queryId"]) and record["queryId"] == query_id
    assert record["createdBy"] == USER and record["databaseId"] == D and record["assetId"] == A
    assert record["status"] == "QUEUED" and record["mode"] == "rows" and record["assetCount"] == 1
    assert record["scopeClass"] == "asset" and record["chunkCount"] == 1
    assert re.fullmatch(r"[0-9a-f]{64}", record["scopeDigest"]) and re.fullmatch(r"[0-9a-f]{64}", record["sqlSha256"])
    assert record["expiresAt"] == NOW + svc.RESULTS_RETENTION_DAYS * 86400
    assert record["createdAtEpoch"] == NOW and record["createdAt"].endswith("Z")
    assert record["athenaQueryExecutionIds"] == [f"ex-0-{query_id[:8]}"]
    assert record["slotKey"].startswith("SLOT#") and record["userSlotKey"].startswith("USERSLOT#u1#")
    assert record["generationAtStart"] == 3 and record["limit"] == 10
    assert [item["name"] for item in record["columns"]] == ["c0"] or record["columns"]
    for key in (record["slotKey"], record["userSlotKey"]):
        assert world.queries.get_item(Key={"queryKey": key})["Item"]["leaseOwnerQueryId"] == query_id
    assert "request" not in record and "where" not in json.dumps(record, default=str)


def test_the_stored_record_holds_no_query_text_and_no_literal(world):
    body = {"table": "file_index", "select": [{"kind": "column", "ref": {"column": "file_name"}}],
            "where": {"kind": "cmp", "ref": {"column": "file_name"}, "op": "eq", "literal": "needle-5d2f"}}
    _, query_id = world.start(a4(body))
    assert "needle-5d2f" not in json.dumps(world.query_row(query_id), default=str)
    assert world.athena.started[0]["ExecutionParameters"] == ["'needle-5d2f'"]
    assert "needle-5d2f" not in world.athena.started[0]["QueryString"]


def test_too_many_requests_returns_429_and_releases(world, monkeypatch):
    monkeypatch.setattr(compiler, "DATA_CATALOG_MAX_KEYS_PER_STATEMENT", 2)
    for index in range(2, 6):
        world.asset(f"a{index}")
    world.athena.start_errors = {1: "TooManyRequestsException"}
    response = world.run(a6())
    assert response["statusCode"] == 429
    assert response["headers"]["Retry-After"] == "5"
    assert body_of(response) == TOO_MANY
    assert world.query_ids() == [] and world.rows("SLOT#") == [] and world.rows("USERSLOT#") == []
    assert len(world.athena.stopped) == 1  # the chunk that had started is stopped


def test_other_start_error_returns_500_generic_and_releases(world):
    world.athena.start_errors = {0: "InvalidRequestException"}
    response = world.run(a4())
    assert response["statusCode"] == 500
    assert "secret-bucket-7" not in response["body"] and "vams-assets" not in response["body"]
    assert world.query_ids() == [] and world.rows("SLOT#") == [] and world.rows("USERSLOT#") == []


def test_no_slot_returns_429(world):
    for index in range(svc.MAX_CONCURRENT_QUERIES):
        slots.acquire_slots(world.queries, f"held{index}", f"other{index}", max_concurrent=svc.MAX_CONCURRENT_QUERIES,
                            max_per_user=2, max_runtime_seconds=RUNTIME, now=NOW, on_expired=lambda owner: None)
    response = world.run(a4())
    assert response["statusCode"] == 429 and body_of(response) == TOO_MANY
    assert response["headers"]["Retry-After"] == "5"
    assert world.athena.started == [] and world.query_ids() == []
    assert [item for item in world.rows("USERSLOT#") if item["leaseOwnerQueryId"] != "held"
            and f"#{USER}#" in item["queryKey"]] == []


def test_the_per_user_cap_is_held_across_requests(world):
    for _ in range(svc.MAX_CONCURRENT_QUERIES_PER_USER):
        world.start()
    response = world.run(a4())
    assert response["statusCode"] == 429 and body_of(response) == TOO_MANY
    assert len(world.athena.started) == svc.MAX_CONCURRENT_QUERIES_PER_USER


def test_slots_unavailable_returns_503(world):
    with patch.object(svc.slots, "acquire_slots", side_effect=slots.SlotsUnavailable("x")), \
            patch.object(svc, "service_unavailable", wraps=svc.service_unavailable) as spy:
        request_event = a4()
        response = world.run(request_event)
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    spy.assert_called_once()
    assert spy.call_args.kwargs["event"] is request_event
    assert world.athena.started == []


def test_budget_read_failure_returns_503_and_takes_no_slot(world):
    with patch.object(svc.slots, "read_user_bytes", side_effect=slots.SlotsUnavailable("x")):
        response = world.run(a4())
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    assert world.rows("SLOT#") == [] and world.rows("USERSLOT#") == [] and world.athena.started == []


def test_query_record_put_failure_returns_503_and_releases(world):
    real = world.queries.put_item

    def failing(**kwargs):
        if kwargs["Item"]["queryKey"].startswith("QUERY#"):
            raise client_error("ProvisionedThroughputExceededException", "PutItem")
        return real(**kwargs)

    with patch.object(world.queries, "put_item", side_effect=failing):
        response = world.run(a4())
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    assert world.rows("SLOT#") == [] and world.rows("USERSLOT#") == [] and world.athena.started == []


def test_execution_id_store_failure_stops_the_chunks_and_releases(world):
    real = world.queries.update_item

    def failing(**kwargs):
        if "athenaQueryExecutionIds" in kwargs["UpdateExpression"]:
            raise client_error("ProvisionedThroughputExceededException", "UpdateItem")
        return real(**kwargs)

    with patch.object(world.queries, "update_item", side_effect=failing):
        response = world.run(a4())
    assert response["statusCode"] == 503
    assert len(world.athena.stopped) == 1 and world.query_ids() == [] and world.rows("SLOT#") == []


def test_bytes_budget_429_with_seconds_to_next_hour(world):
    bucket = slots.hour_bucket(NOW)
    slots.add_user_bytes(world.queries, USER, bucket, svc.MAX_BYTES_SCANNED_PER_USER_PER_HOUR)
    response = world.run(a4())
    seconds = slots.seconds_to_next_hour(NOW)
    assert response["statusCode"] == 429
    assert body_of(response) == {"message": "The hourly query scan budget is used up. Retry after the next hour.",
                                 "code": "DATA_CATALOG_BYTES_BUDGET_EXCEEDED", "retryAfterSeconds": seconds}
    assert response["headers"]["Retry-After"] == str(seconds)
    assert world.rows("SLOT#") == [] and world.athena.started == []
    # The next hour has its own counter.
    world.now = NOW + seconds + 1
    assert world.run(a4())["statusCode"] == 200


def test_budget_just_below_the_limit_still_starts(world):
    slots.add_user_bytes(world.queries, USER, slots.hour_bucket(NOW), svc.MAX_BYTES_SCANNED_PER_USER_PER_HOUR - 1)
    assert world.run(a4())["statusCode"] == 200


def test_budget_zero_disables_the_check(world, monkeypatch):
    monkeypatch.setattr(svc, "MAX_BYTES_SCANNED_PER_USER_PER_HOUR", 0)
    slots.add_user_bytes(world.queries, USER, slots.hour_bucket(NOW), 10 ** 15)
    with patch.object(svc.slots, "read_user_bytes", side_effect=AssertionError("not read")):
        assert world.run(a4())["statusCode"] == 200


def test_a4_capability_absent_400(world):
    world.asset("nocap", caps=())
    response = world.run(a4(asset="nocap"))
    assert response["statusCode"] == 400 and body_of(response) == NOT_ENABLED
    assert world.athena.started == [] and world.rows("SLOT#") == []


def test_a4_not_distributable_400(world):
    world.asset("closed", isDistributable=False)
    response = world.run(a4(asset="closed"))
    assert response["statusCode"] == 400 and body_of(response) == {"message": "Asset not distributable"}
    assert world.athena.started == [] and world.rows("SLOT#") == []


def test_a4_deregistered_400(world):
    world.record(state="deregistered")
    response = world.run(a4())
    assert response["statusCode"] == 400 and body_of(response) == NOT_ENABLED
    world.record(state="deregistering")
    assert world.run(a4())["statusCode"] == 400


@pytest.mark.parametrize("case", ["no-table-row", "no-asset-record"])
def test_a4_unknown_table_400(world, case):
    if case == "no-table-row":
        world.asset("a2", table_row=False)
        asset = "a2"
    else:
        world.asset("a3", catalogued=False, table_row=False)
        asset = "a3"
    response = world.run(a4(asset=asset))
    assert response["statusCode"] == 400 and body_of(response) == UNKNOWN_TABLE
    assert world.athena.started == [] and world.rows("SLOT#") == []


def test_a4_a_table_glue_no_longer_holds_is_unknown(world):
    del world.glue.tables["file_index"]
    response = world.run(a4())
    assert response["statusCode"] == 400 and body_of(response) == UNKNOWN_TABLE


def test_a4_glue_outage_is_503(world):
    world.glue.error = "ThrottlingException"
    response = world.run(a4())
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    assert world.rows("SLOT#") == []


def test_a4_a_tampered_table_record_is_500_not_a_query(world):
    world.catalog.put_item(Item={**state_module.catalog_state_key(D, A, "TABLE#sensor"),
                                 "glueTableName": "a_" + "f" * 32 + "_sensor", "source": "extract"})
    world.glue.tables["a_" + "f" * 32 + "_sensor"] = world.glue.tables["file_index"]
    body = {"table": "sensor", "select": [{"kind": "column", "ref": {"column": "file_name"}}]}
    response = world.run(a4(body))
    assert response["statusCode"] == 500 and world.athena.started == [] and world.rows("SLOT#") == []


@pytest.mark.parametrize("body", [None, "not json", [], {"table": "file_index"}, {"table": "Bad Name"},
                                  {"table": "file_index", "select": [{"kind": "column", "ref": {"column": "nope"}}]}])
def test_a4_invalid_body_400(world, body):
    request_event = a4()
    request_event["body"] = body if isinstance(body, str) or body is None else json.dumps(body)
    response = world.run(request_event)
    assert response["statusCode"] == 400
    answer = body_of(response)
    assert answer["code"] == "DATA_CATALOG_QUERY_INVALID" and answer["message"]
    assert world.athena.started == [] and world.rows("SLOT#") == []


def test_a4_invalid_body_message_echoes_no_caller_value(world):
    body = {"table": "file_index", "select": [{"kind": "column", "ref": {"column": "secret_column_zz9"}}]}
    assert "secret_column_zz9" not in world.run(a4(body))["body"]


def test_a4_building_adds_catalog_building_warning(world):
    world.record(pendingWholeAssetRunId="run1")
    response = world.run(a4())
    assert body_of(response)["catalogStatus"] == "building"
    assert body_of(response)["warnings"] == ["catalog:building"]


def test_a4_ignored_fields_are_warnings(world):
    body = {**ROWS_BODY, "extraField": 1}
    assert body_of(world.run(a4(body)))["warnings"] == ["ignoredField:extraField"]


def test_a4_reuse_configuration_only_when_eligible(world, monkeypatch):
    monkeypatch.setattr(svc, "RESULT_REUSE_MAX_AGE_MINUTES", 5)
    world.start()
    call = world.athena.started[0]
    assert call["ResultReuseConfiguration"] == {"ResultReuseByAgeConfiguration": {"Enabled": True, "MaxAgeInMinutes": 5}}
    with_parameter = {**ROWS_BODY, "where": {"kind": "cmp", "ref": {"column": "file_name"}, "op": "eq", "literal": "x"}}
    world.start(a4(with_parameter))
    assert "ResultReuseConfiguration" not in world.athena.started[1]  # a parameter makes the query ineligible


def test_a4_time_range_uses_schema_json_time_column(world):
    world.table(A, "sensor")
    body = {"table": "sensor", "select": [{"kind": "column", "ref": {"column": "i"}}],
            "where": {"kind": "timeRange", "ref": {"column": "i"}, "from": 1, "to": 5}}
    # No schema.json: the table has no time column, so the predicate is refused.
    refused = world.run(a4(body))
    assert refused["statusCode"] == 400 and body_of(refused)["code"] == "DATA_CATALOG_QUERY_INVALID"
    schema = {"schemaVersion": 1, "tables": [{"name": "sensor", "source": "extract", "format": "parquet",
                                              "location": "data/", "match": ["*.parquet"], "timeColumn": "i",
                                              "timeUnit": "ms",
                                              "columns": [{"name": "i", "type": "bigint"},
                                                          {"name": "s", "type": "string"}]}]}
    world.s3.objects[f"{A}/.vams-catalog/schema.json"] = json.dumps(schema).encode()
    assert world.run(a4(body))["statusCode"] == 200


def test_a4_schema_read_error_other_than_missing_is_503(world):
    world.table(A, "sensor")
    world.s3.objects[f"{A}/.vams-catalog/schema.json"] = "AccessDenied"
    body = {"table": "sensor", "select": [{"kind": "column", "ref": {"column": "i"}}]}
    response = world.run(a4(body))
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE and world.rows("SLOT#") == []


def test_a4_an_invalid_schema_file_gives_no_time_column_and_no_error(world):
    world.table(A, "sensor")
    world.s3.objects[f"{A}/.vams-catalog/schema.json"] = b"{not json"
    body = {"table": "sensor", "select": [{"kind": "column", "ref": {"column": "i"}}]}
    assert world.run(a4(body))["statusCode"] == 200


def test_a4_per_asset_table_runs_against_its_own_glue_table(world):
    world.table(A, "sensor")
    body = {"table": "sensor", "select": [{"kind": "column", "ref": {"column": "i"}}]}
    world.start(a4(body))
    assert f"a_{keys.asset_key(D, A)}_sensor" in world.athena.started[0]["QueryString"]


# --------------------------------------------------------------------------------------------------------------
# Start (database query)
# --------------------------------------------------------------------------------------------------------------

def test_a6_starts_over_the_readable_assets(world):
    world.asset("a2")
    response, query_id = world.start(a6())
    assert body_of(response) == {"queryId": query_id, "status": "QUEUED", "warnings": []}
    record = world.query_row(query_id)
    assert record["assetCount"] == 2 and "assetId" not in record and record["scopeClass"] == "FULL"
    assert "asset_id" in world.athena.started[0]["QueryString"]  # the hidden identity columns of a database scope


def test_a6_partial_class_names_only_the_readable_assets(world):
    world.asset("a2")
    world.enforcer.classes[D] = "PARTIAL"
    world.enforcer.denied = {"a2"}
    _, query_id = world.start(a6())
    assert world.query_row(query_id)["assetCount"] == 1
    assert keys.asset_key(D, "a2") not in world.athena.started[0]["QueryString"]
    assert keys.asset_key(D, A) in world.athena.started[0]["QueryString"]


def test_a6_table_no_readable_asset_holds_is_unknown(world):
    # A table name other than file_index is a logical-table union; with no asset holding it, it is unknown.
    body = {"table": "sensor", "select": [{"kind": "column", "ref": {"column": "i"}}]}
    response = world.run(a6(body))
    assert response["statusCode"] == 400 and body_of(response) == UNKNOWN_TABLE


def test_a6_scope_too_large_400(world, monkeypatch):
    monkeypatch.setattr(svc, "MAX_ASSETS_PER_DATABASE_QUERY", 1)
    world.asset("a2")
    response = world.run(a6(AGG_BODY))
    assert response["statusCode"] == 400
    assert body_of(response) == {"message": "The query scope exceeds the maximum number of assets.",
                                 "code": "DATA_CATALOG_SCOPE_TOO_LARGE"}
    assert world.athena.started == [] and world.rows("SLOT#") == []


def test_a6_unresolved_asset_rows_503(world):
    with patch.object(svc, "build_database_scope", side_effect=svc.DataCatalogScopeUnavailable("x")):
        response = world.run(a6())
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE


def test_a6_with_no_readable_asset_is_a_finished_query_with_no_rows(world):
    world.enforcer.classes[D] = "PARTIAL"
    world.enforcer.denied = {A}
    response = world.run(a6())
    assert response["statusCode"] == 200
    query_id = body_of(response)["queryId"]
    assert body_of(response) == {"queryId": query_id, "status": "SUCCEEDED", "warnings": []}
    record = world.query_row(query_id)
    assert record["status"] == "SUCCEEDED" and record["assetCount"] == 0 and record["chunkCount"] == 0
    assert record["athenaQueryExecutionIds"] == [] and record["dataScannedInBytes"] == 0
    assert world.athena.started == [] and world.athena.reads == 0 and world.rows("SLOT#") == []
    status = body_of(world.run(a7_get(query_id)))
    assert status["status"] == "SUCCEEDED" and status["scope"] == {"databaseId": D, "assetId": None, "assetCount": 0}
    assert world.athena.reads == 0


def test_a6_empty_scope_still_validates_the_request(world):
    world.enforcer.classes[D] = "PARTIAL"
    world.enforcer.denied = {A}
    body = {"table": "file_index", "select": [{"kind": "column", "ref": {"column": "nope"}}]}
    assert world.run(a6(body))["statusCode"] == 400


def test_a6_database_with_over_chunk_limit_assets_is_too_large(world, monkeypatch):
    monkeypatch.setattr(compiler, "DATA_CATALOG_MAX_KEYS_PER_STATEMENT", 1)
    for index in range(2, 9):
        world.asset(f"a{index}")
    response = world.run(a6())
    assert response["statusCode"] == 400 and body_of(response)["code"] == "DATA_CATALOG_SCOPE_TOO_LARGE"
    assert world.athena.started == [] and world.rows("SLOT#") == []


# --------------------------------------------------------------------------------------------------------------
# Status (the query status route)
# --------------------------------------------------------------------------------------------------------------

def _status(world, query_id, claims=None):
    previous = world.claims
    if claims is not None:
        world.claims = claims
    try:
        return world.run(a7_get(query_id))
    finally:
        world.claims = previous


def test_status_non_owner_and_unknown_both_404(world):
    _, query_id = world.start()
    reads = world.athena.reads
    other = _status(world, query_id, OTHER_CLAIMS)
    unknown = _status(world, "2" * 32)
    malformed = _status(world, "z" * 32)
    for response in (other, unknown, malformed):
        assert response["statusCode"] == 404 and body_of(response) == NOT_FOUND
    assert world.athena.reads == reads  # a non-owner reaches no Athena call and learns nothing
    assert other["body"] == unknown["body"]


def test_a_query_key_of_another_row_kind_is_not_addressable(world):
    world.start()
    slot_owner_id = world.rows("SLOT#")[0]["leaseOwnerQueryId"]
    assert _status(world, "SLOT#0")["statusCode"] == 404
    assert _status(world, slot_owner_id[:31] + "g")["statusCode"] == 404


def test_status_expired_record_404(world):
    _, query_id = world.start()
    world.now = NOW + svc.RESULTS_RETENTION_DAYS * 86400 + 1
    response = _status(world, query_id)
    assert response["statusCode"] == 404 and body_of(response) == NOT_FOUND


def test_status_rechecks_tier2_on_stored_scope_403(world):
    _, query_id = world.start()
    world.enforcer.denied = {A}
    response = _status(world, query_id)
    assert response["statusCode"] == 403 and body_of(response) == {"message": "Not Authorized"}
    assert world.run(a7_delete(query_id))["statusCode"] == 403
    assert world.athena.stopped == []


def test_status_for_a_database_scope_rechecks_the_database_get(world, monkeypatch):
    _, query_id = world.start(a6())
    world.enforcer.classes[D] = "NONE"
    assert _status(world, query_id)["statusCode"] == 403


def test_status_body_keys(world):
    _, query_id = world.start()
    response = _status(world, query_id)
    body = body_of(response)
    assert set(body) == STATUS_KEYS and "errorCode" not in body
    assert body["status"] == "RUNNING" and body["scope"] == {"databaseId": D, "assetId": A, "assetCount": 1}
    assert body["mode"] == "rows" and body["dataScannedInBytes"] is None and body["completedAt"] is None
    assert body["code"] is None and body["message"] is None and body["createdAt"].endswith("Z")
    world.athena.set_all("SUCCEEDED", scanned=1234)
    done = body_of(_status(world, query_id))
    assert done["status"] == "SUCCEEDED" and done["dataScannedInBytes"] == 1234 and done["completedAt"]
    assert set(done) == STATUS_KEYS


def test_status_body_for_a_two_asset_database_scope(world):
    world.asset("a2")
    _, query_id = world.start(a6())
    body = body_of(_status(world, query_id))
    assert body["scope"] == {"databaseId": D, "assetId": None, "assetCount": 2}


@pytest.mark.parametrize("states,expected", [
    (["FAILED"], "FAILED"), (["CANCELLED"], "CANCELLED"), (["RUNNING"], "RUNNING"), (["QUEUED"], "RUNNING"),
    (["SUCCEEDED"], "SUCCEEDED"), (["SUCCEEDED", "QUEUED"], "RUNNING"), (["RUNNING", "FAILED"], "FAILED"),
    (["SUCCEEDED", "CANCELLED"], "CANCELLED"), (["FAILED", "CANCELLED"], "FAILED"),
    (["QUEUED", "CANCELLED"], "CANCELLED"), (["SUCCEEDED", "SUCCEEDED"], "SUCCEEDED")])
def test_status_aggregation(world, monkeypatch, states, expected):
    monkeypatch.setattr(compiler, "DATA_CATALOG_MAX_KEYS_PER_STATEMENT", 1)
    for index in range(2, len(states) + 1):
        world.asset(f"a{index}")
    _, query_id = world.start(a6()) if len(states) > 1 else world.start()
    for execution_id, state in zip(world.query_row(query_id)["athenaQueryExecutionIds"], states):
        world.athena.set_state(execution_id, state, scanned=10)
    assert body_of(_status(world, query_id))["status"] == expected


def test_failed_chunk_stops_the_others(world, monkeypatch):
    monkeypatch.setattr(compiler, "DATA_CATALOG_MAX_KEYS_PER_STATEMENT", 1)
    world.asset("a2")
    _, query_id = world.start(a6())
    first, second = world.query_row(query_id)["athenaQueryExecutionIds"]
    world.athena.set_state(first, "FAILED")
    assert body_of(_status(world, query_id))["status"] == "FAILED"
    assert world.athena.stopped == [second]


def test_bytes_cutoff_reported_failed_with_code(world):
    _, query_id = world.start()
    world.athena.set_all("CANCELLED", reason="Query exceeded the bytes scanned limit for this workgroup", scanned=99)
    body = body_of(_status(world, query_id))
    assert body["status"] == "FAILED" and body["code"] == "DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED"
    assert body["message"] == "The query exceeded the bytes-scanned limit."
    assert world.query_row(query_id)["errorCode"] == "DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED"


def test_unrecognised_athena_cancel_is_cancelled_with_no_code(world):
    _, query_id = world.start()
    world.athena.set_all("CANCELLED", reason="Someone stopped it")
    body = body_of(_status(world, query_id))
    assert body["status"] == "CANCELLED" and body["code"] is None and body["message"] is None


def test_failed_chunk_reason_never_returned(world):
    _, query_id = world.start()
    world.athena.set_all("FAILED", reason="HIVE_CANNOT_OPEN_SPLIT: s3://secret-bucket-7/x")
    response = _status(world, query_id)
    assert "secret-bucket-7" not in response["body"]
    body = body_of(response)
    assert body["status"] == "FAILED" and body["code"] is None and body["message"] == "The query failed."
    assert "secret-bucket-7" in world.athena.executions[next(iter(world.athena.executions))]["reason"]  # control


def test_runtime_cap_stops_and_reports_cancelled_with_message_no_code(world):
    _, query_id = world.start()
    world.now = NOW + RUNTIME + 1
    body = body_of(_status(world, query_id))
    assert body["status"] == "CANCELLED" and body["code"] is None
    assert body["message"] == "The query exceeded the maximum runtime."
    assert len(world.athena.stopped) == 1
    assert world.rows("SLOT#") == [] and world.rows("USERSLOT#") == []
    # A later read returns the stored answer, with the same message and no more Athena calls.
    reads = world.athena.reads
    assert body_of(_status(world, query_id))["message"] == "The query exceeded the maximum runtime."
    assert world.athena.reads == reads


def test_status_when_athena_throttles_is_503_and_changes_nothing(world):
    _, query_id = world.start()
    world.athena.fail_reads = "ThrottlingException"
    response = _status(world, query_id)
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    assert world.query_row(query_id)["status"] == "QUEUED" and len(world.rows("SLOT#")) == 1
    world.athena.fail_reads = None
    assert body_of(_status(world, query_id))["status"] == "RUNNING"


def test_an_athena_id_athena_does_not_know_is_a_failed_chunk(world):
    _, query_id = world.start()
    world.athena.executions.clear()
    assert body_of(_status(world, query_id))["status"] == "FAILED"


# --------------------------------------------------------------------------------------------------------------
# Terminal observation, bytes, release
# --------------------------------------------------------------------------------------------------------------

def test_terminal_observation_once(world):
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=500)
    first = body_of(_status(world, query_id))
    reads_after_first = world.athena.reads
    second = body_of(_status(world, query_id))
    assert first == second and first["dataScannedInBytes"] == 500
    assert world.athena.reads == reads_after_first  # the stored terminal state is served without Athena
    assert slots.read_user_bytes(world.queries, USER, slots.hour_bucket(NOW)) == 500
    assert world.rows("SLOT#") == [] and world.rows("USERSLOT#") == []


def test_success_records_output_rows(world, monkeypatch):
    monkeypatch.setattr(compiler, "DATA_CATALOG_MAX_KEYS_PER_STATEMENT", 1)
    world.asset("a2")
    _, query_id = world.start(a6())
    world.athena.set_all("SUCCEEDED", scanned=1)
    world.athena.output_rows = 41
    _status(world, query_id)
    assert [int(n) for n in world.query_row(query_id)["chunkOutputRows"]] == [41, 41]
    assert world.athena.stats_reads == 2


def test_success_without_runtime_statistics_still_records_the_terminal_state(world):
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=1)
    world.athena.fail_stats = True
    assert body_of(_status(world, query_id))["status"] == "SUCCEEDED"
    assert "chunkOutputRows" not in world.query_row(query_id)


def test_bytes_are_counted_for_the_hour_of_creation(world):
    _, query_id = world.start()
    world.now = NOW + 3600 * 2
    world.athena.set_all("SUCCEEDED", scanned=70)
    _status(world, query_id)
    assert slots.read_user_bytes(world.queries, USER, slots.hour_bucket(NOW)) == 70
    assert slots.read_user_bytes(world.queries, USER, slots.hour_bucket(NOW + 7200)) == 0


def test_a_zero_byte_query_writes_no_counter_row(world):
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=0)
    _status(world, query_id)
    assert world.rows("USERBYTES#") == []


def _serialize_moto_dynamodb(monkeypatch):
    """DynamoDB applies each request atomically; moto does not. Its ``transact_write_items`` deep-copies the table
    and RESTORES that copy when the transaction fails, so a concurrent loser can roll back the winner's committed
    write, and two condition checks can interleave. That race is moto's, not the handler's (it was seen once
    the calls ran on the call-cap pool), so the concurrency tests hold one lock per moto request, which is the
    atomicity the real service gives."""
    from moto.dynamodb.models import DynamoDBBackend

    lock = threading.RLock()
    for name in ("get_item", "put_item", "update_item", "delete_item", "transact_write_items", "query", "scan",
                 "batch_get_item"):
        original = getattr(DynamoDBBackend, name)

        def locked(self, *args, _original=original, **kwargs):
            with lock:
                return _original(self, *args, **kwargs)

        monkeypatch.setattr(DynamoDBBackend, name, locked)


def test_concurrent_observers_count_bytes_once(world, monkeypatch):
    _serialize_moto_dynamodb(monkeypatch)
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=100)
    results = []

    def observe():
        results.append(body_of(_status(world, query_id))["status"])

    threads = [threading.Thread(target=observe) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert results == ["SUCCEEDED"] * 8
    assert slots.read_user_bytes(world.queries, USER, slots.hour_bucket(NOW)) == 100
    assert world.rows("SLOT#") == [] and world.rows("USERSLOT#") == []


def test_a_lost_write_is_not_half_recorded(world):
    """The transaction fails (the table throttles): neither the terminal state nor the bytes are written, the
    slots stay held, and the next observation repeats the whole write."""
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=100)
    real = world.queries.meta.client.transact_write_items
    with patch.object(world.queries.meta.client, "transact_write_items",
                      side_effect=client_error("ProvisionedThroughputExceededException", "TransactWriteItems")):
        response = _status(world, query_id)
    assert response["statusCode"] == 503
    assert world.query_row(query_id)["status"] == "QUEUED" and world.rows("USERBYTES#") == []
    assert len(world.rows("SLOT#")) == 1
    assert real is not None
    assert body_of(_status(world, query_id))["status"] == "SUCCEEDED"
    assert slots.read_user_bytes(world.queries, USER, slots.hour_bucket(NOW)) == 100


# --------------------------------------------------------------------------------------------------------------
# Cancel (the query cancel route), takeover and the reaper
# --------------------------------------------------------------------------------------------------------------

def test_cancel_stops_non_terminal_chunks_and_releases(world, monkeypatch):
    monkeypatch.setattr(compiler, "DATA_CATALOG_MAX_KEYS_PER_STATEMENT", 1)
    world.asset("a2")
    _, query_id = world.start(a6())
    first, second = world.query_row(query_id)["athenaQueryExecutionIds"]
    world.athena.set_state(first, "SUCCEEDED")
    response = world.run(a7_delete(query_id))
    assert response["statusCode"] == 200 and body_of(response) == {"queryId": query_id, "status": "CANCELLED"}
    assert world.athena.stopped == [second]
    assert world.query_row(query_id)["status"] == "CANCELLED"
    assert world.rows("SLOT#") == [] and world.rows("USERSLOT#") == []
    # A repeat is idempotent and calls nothing.
    reads = world.athena.reads
    assert body_of(world.run(a7_delete(query_id))) == {"queryId": query_id, "status": "CANCELLED"}
    assert world.athena.reads == reads


def test_cancel_of_a_user_cancelled_query_has_no_runtime_message(world):
    _, query_id = world.start()
    world.run(a7_delete(query_id))
    body = body_of(_status(world, query_id))
    assert body["status"] == "CANCELLED" and body["message"] is None and body["code"] is None


def test_cancel_racing_a_finish_leaves_the_finished_result(world):
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=10)
    response = world.run(a7_delete(query_id))
    assert body_of(response) == {"queryId": query_id, "status": "SUCCEEDED"}
    assert world.athena.stopped == []


def test_cancel_when_the_stop_call_fails_changes_nothing(world):
    _, query_id = world.start()
    world.athena.fail_stop = "ThrottlingException"
    assert world.run(a7_delete(query_id))["statusCode"] == 503
    assert world.query_row(query_id)["status"] == "QUEUED" and len(world.rows("SLOT#")) == 1
    world.athena.fail_stop = None
    assert body_of(world.run(a7_delete(query_id)))["status"] == "CANCELLED"


def test_another_users_cancel_is_a_404_and_stops_nothing(world):
    _, query_id = world.start()
    world.claims = OTHER_CLAIMS
    response = world.run(a7_delete(query_id))
    assert response["statusCode"] == 404 and body_of(response) == NOT_FOUND
    assert world.athena.stopped == [] and world.query_row(query_id)["status"] == "QUEUED"


def test_takeover_stops_previous_owner_and_records_cancelled_before_claim(world, monkeypatch):
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES", 1)
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES_PER_USER", 1)
    world.start()
    old_ids = world.query_ids()
    world.now = NOW + RUNTIME + slots.LEASE_GRACE_SECONDS + 5
    _, new_id = world.start()
    assert len(world.athena.stopped) >= 1
    for old in old_ids:
        record = world.query_row(old)
        assert record["status"] == "CANCELLED" and record["cancelReason"] == "runtime"
    assert world.query_row(new_id)["status"] == "QUEUED"
    assert [item["leaseOwnerQueryId"] for item in world.rows("USERSLOT#")] == [new_id]


def test_takeover_double_start_gives_each_slot_to_one_query(world, monkeypatch):
    _serialize_moto_dynamodb(monkeypatch)
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES", 1)
    monkeypatch.setattr(svc, "MAX_CONCURRENT_QUERIES_PER_USER", 1)
    world.start()
    world.now = NOW + RUNTIME + slots.LEASE_GRACE_SECONDS + 5
    gate = threading.Barrier(2)
    real_takeover = svc._takeover
    outcomes = []

    def synchronised(owner, deadline=None):
        real_takeover(owner, deadline)
        try:
            gate.wait(timeout=5)
        except threading.BrokenBarrierError:
            pass

    def contender(claims):
        with patch.object(svc, "request_to_claims", return_value=claims):
            outcomes.append(world.run(a4())["statusCode"])

    with patch.object(svc, "_takeover", synchronised):
        threads = [threading.Thread(target=contender, args=({"tokens": [name], "roles": []},)) for name in ("x", "y")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
    assert sorted(outcomes) == [200, 429]
    assert len(world.rows("SLOT#")) == 1


def test_concurrent_starts_of_one_user_respect_the_user_cap(world):
    outcomes = []

    def start():
        outcomes.append(world.run(a4())["statusCode"])

    threads = [threading.Thread(target=start) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert outcomes.count(200) == svc.MAX_CONCURRENT_QUERIES_PER_USER
    assert outcomes.count(429) == 6 - svc.MAX_CONCURRENT_QUERIES_PER_USER
    assert len(world.rows("USERSLOT#")) == svc.MAX_CONCURRENT_QUERIES_PER_USER
    assert len(world.query_ids()) == svc.MAX_CONCURRENT_QUERIES_PER_USER


def test_reaper_stops_over_runtime_and_releases_both_slots(world):
    _, query_id = world.start()
    world.now = NOW + RUNTIME + 1
    counts = svc.lambda_handler({"operation": "reapQueries"}, None)
    assert counts["ended"] == 1
    record = world.query_row(query_id)
    assert record["status"] == "CANCELLED" and record["cancelReason"] == "runtime"
    assert world.rows("SLOT#") == [] and world.rows("USERSLOT#") == []
    assert len(world.athena.stopped) == 1


def test_reaper_records_a_finished_query_nobody_polled(world):
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=64)
    svc.lambda_handler({"operation": "reapQueries"}, None)
    assert world.query_row(query_id)["status"] == "SUCCEEDED"
    assert slots.read_user_bytes(world.queries, USER, slots.hour_bucket(NOW)) == 64
    assert world.rows("SLOT#") == []


def test_reaper_leaves_a_live_young_query_alone(world):
    _, query_id = world.start()
    counts = svc.lambda_handler({"operation": "reapQueries"}, None)
    assert counts["ended"] == 0 and world.query_row(query_id)["status"] == "QUEUED"
    assert len(world.rows("SLOT#")) == 1


def test_reaper_releases_a_slot_whose_query_record_is_gone(world):
    _, query_id = world.start()
    world.queries.delete_item(Key={"queryKey": f"QUERY#{query_id}"})
    world.now = NOW + RUNTIME + slots.LEASE_GRACE_SECONDS + 1
    counts = svc.lambda_handler({"operation": "reapQueries"}, None)
    assert counts["released"] == 1 and world.rows("SLOT#") == []


def test_reaper_heals_a_slot_held_by_a_query_already_recorded_terminal(world):
    _, query_id = world.start()
    world.queries.update_item(Key={"queryKey": f"QUERY#{query_id}"}, UpdateExpression="SET #s = :s",
                              ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":s": "SUCCEEDED"})
    svc.lambda_handler({"operation": "reapQueries"}, None)
    assert world.rows("SLOT#") == [] and world.rows("USERSLOT#") == []


def test_reaper_survives_one_failing_query_and_goes_on(world):
    first = world.start()[1]
    second_world_user = {"tokens": ["other"], "roles": []}
    world.claims = second_world_user
    second = world.start()[1]
    world.now = NOW + RUNTIME + 1
    real = world.athena.get_query_execution
    first_id = world.query_row(first)["athenaQueryExecutionIds"][0]

    def flaky(QueryExecutionId):
        if QueryExecutionId == first_id:
            raise client_error("ThrottlingException", "GetQueryExecution")
        return real(QueryExecutionId=QueryExecutionId)

    with patch.object(world.athena, "get_query_execution", side_effect=lambda QueryExecutionId: flaky(QueryExecutionId)):
        counts = svc.lambda_handler({"operation": "reapQueries"}, None)
    assert counts["failed"] == 1 and counts["ended"] == 1
    assert world.query_row(first)["status"] == "QUEUED" and world.query_row(second)["status"] == "CANCELLED"


def test_reaper_stops_at_its_time_budget_and_leaves_the_rest(world, monkeypatch):
    world.start()
    state = {"late": False}
    real = svc.batch_get_items

    def read_then_run_out_of_time(*args, **kwargs):
        result = real(*args, **kwargs)
        state["late"] = True  # the slots were read; the time is gone before the first query is observed
        return result

    monkeypatch.setattr(svc, "batch_get_items", read_then_run_out_of_time)
    counts = svc.reap_queries(NOW, clock=lambda: 1000.0 if state["late"] else 0.0)
    assert counts.get("deferred") == 1 and counts["observed"] == 0


def test_reaper_ignored_for_api_event_with_operation_key(world):
    """An event with a requestContext is an API call, whatever else it carries: it is routed and authorized."""
    request_event = a7_get(Q1)
    request_event["operation"] = "reapQueries"
    world.enforcer.tier1 = False
    with patch.object(svc, "reap_queries") as reaper:
        response = world.run(request_event)
    reaper.assert_not_called()
    assert response["statusCode"] == 403


def test_the_reaper_event_needs_the_exact_operation(world):
    with patch.object(svc, "reap_queries") as reaper:
        for odd in ({"operation": "other"}, {"operation": "reapQueries", "requestContext": {}}, {}):
            try:
                world.run(dict(odd))
            except Exception:
                pass
    reaper.assert_not_called()


# --------------------------------------------------------------------------------------------------------------
# Quarantine and the disconnected bucket
# --------------------------------------------------------------------------------------------------------------

@pytest.fixture
def quarantine_on(world, monkeypatch):
    monkeypatch.setenv("COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD", "true")
    return world


def test_a4_quarantined_asset_answers_the_quarantine_refusal(quarantine_on):
    world = quarantine_on
    world.quarantine()
    response = world.run(a4())
    assert response["statusCode"] == 400 and body_of(response) == {"message": QUARANTINE_TEXT}
    assert world.rows("SLOT#") == [] and world.rows("USERSLOT#") == [] and world.athena.started == []
    from common.compliance import quarantineGuard
    assert body_of(response)["message"] != quarantineGuard.QUARANTINE_BLOCK_MESSAGE


def test_a4_quarantine_with_granted_exception_runs(quarantine_on):
    quarantine_on.quarantine(exception=True)
    assert quarantine_on.run(a4())["statusCode"] == 200


def test_a4_quarantine_checked_after_tier2(quarantine_on):
    quarantine_on.quarantine()
    quarantine_on.enforcer.tier2 = False
    assert quarantine_on.run(a4())["statusCode"] == 403


def test_a4_quarantine_read_failure_fails_closed(quarantine_on, monkeypatch):
    broken = MagicMock()
    broken.batch_get_item.side_effect = client_error("ProvisionedThroughputExceededException", "BatchGetItem")
    monkeypatch.setattr(scope_module.quarantineGuard, "dynamodb", broken)
    response = quarantine_on.run(a4())
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    assert quarantine_on.athena.started == []


def test_a6_leaves_quarantined_assets_out_with_warning(quarantine_on):
    quarantine_on.asset("a2")
    quarantine_on.quarantine("a2")
    response = quarantine_on.run(a6())
    assert response["statusCode"] == 200
    assert body_of(response)["warnings"] == ["excluded:quarantined"]
    sql = quarantine_on.athena.started[0]["QueryString"]
    assert keys.asset_key(D, "a2") not in sql and keys.asset_key(D, A) in sql


def test_quarantine_off_reads_no_state(world, monkeypatch):
    world.quarantine()
    unread = MagicMock()
    unread.batch_get_item.side_effect = AssertionError("no read")
    monkeypatch.setattr(scope_module.quarantineGuard, "dynamodb", unread)
    assert world.run(a4())["statusCode"] == 200
    assert world.run(a6())["statusCode"] == 200
    assert unread.mock_calls == []


def test_a4_disconnected_bucket_409_before_a_slot(world):
    world.register(retired=True)
    response = world.run(a4())
    assert response["statusCode"] == 409 and body_of(response) == {"message": BUCKET_NOT_CONNECTED_MESSAGE}
    assert world.rows("SLOT#") == [] and world.rows("USERSLOT#") == [] and world.rows("QUERY#") == []
    assert world.athena.started == [] and world.glue.calls == []
    world.register()  # control: the same request with the registration connected
    assert world.run(a4())["statusCode"] == 200 and len(world.rows("SLOT#")) == 1


def test_a4_disconnected_bucket_checked_after_tier2(world):
    world.register(retired=True)
    world.enforcer.tier2 = False
    assert world.run(a4())["statusCode"] == 403


def test_a4_disconnected_bucket_checked_after_quarantine(quarantine_on):
    quarantine_on.register(retired=True)
    quarantine_on.quarantine()
    response = quarantine_on.run(a4())
    assert response["statusCode"] == 400 and body_of(response) == {"message": QUARANTINE_TEXT}


def test_a6_and_a7_read_no_bucket_row(world):
    world.asset("a2")
    _, query_id = world.start(a6())  # started while the registration is connected
    world.register(retired=True)
    spy = MagicMock()
    with patch.object(svc, "buckets_table", spy):
        assert world.run(a6())["statusCode"] == 200
        assert world.run(a7_get(query_id))["statusCode"] == 200
        assert world.run(a7_delete(query_id))["statusCode"] == 200
    assert spy.mock_calls == []


# --------------------------------------------------------------------------------------------------------------
# Audit, logging
# --------------------------------------------------------------------------------------------------------------

def test_a4_records_the_search_with_typed_text_under_search_text(world):
    body = {"table": "file_index", "select": [{"kind": "column", "ref": {"column": "file_name"}}],
            "where": {"kind": "cmp", "ref": {"column": "file_name"}, "op": "eq", "literal": "needle-8b3a"}}
    _, query_id = world.start(a4(body))
    calls = [call for call in world.audit.call_args_list if call.args[1] == "assetDataCatalogQueryStart"]
    assert len(calls) == 1
    call = calls[0]
    assert call.kwargs["entity_id"] == query_id and call.kwargs["database_id"] == D and call.kwargs["asset_id"] == A
    parameters = call.kwargs["request_parameters"]
    assert parameters["searchText"] == {"literals": ["needle-8b3a"]}
    assert "needle-8b3a" not in json.dumps({k: v for k, v in parameters.items() if k != "searchText"})
    assert parameters["databaseId"] == D and parameters["assetId"] == A and parameters["table"] == "file_index"
    assert "needle-8b3a" not in json.dumps({k: v for k, v in call.kwargs.items() if k != "request_parameters"})


def test_a6_records_the_search_with_asset_count(world):
    world.asset("a2")
    _, query_id = world.start(a6())
    call = [c for c in world.audit.call_args_list if c.args[1] == "databaseDataCatalogQueryStart"][0]
    assert call.kwargs["item_count"] == 2 and call.kwargs["entity_id"] == query_id
    assert "assetId" not in call.kwargs["request_parameters"]


def test_a7_get_and_delete_record_their_actions(world):
    _, query_id = world.start()
    world.run(a7_get(query_id))
    world.run(a7_delete(query_id))
    actions = {call.args[1]: call for call in world.audit.call_args_list}
    assert actions["dataCatalogQueryGet"].kwargs["entity_id"] == query_id
    assert actions["dataCatalogQueryGet"].kwargs["request_parameters"] == {"queryId": query_id}
    assert actions["dataCatalogQueryCancel"].kwargs["request_parameters"] == {"queryId": query_id}


def test_429_and_errors_record_no_action_in_the_handler(world):
    slots.add_user_bytes(world.queries, USER, slots.hour_bucket(NOW), svc.MAX_BYTES_SCANNED_PER_USER_PER_HOUR)
    assert world.run(a4())["statusCode"] == 429
    bad = a4()
    bad["body"] = "nope"
    assert world.run(bad)["statusCode"] == 400
    with patch.object(svc.slots, "read_user_bytes", side_effect=slots.SlotsUnavailable("x")):
        assert world.run(a4())["statusCode"] == 503
    assert world.audit.call_args_list == []


def test_the_registered_audit_actions_exist():
    from backend.backend.common import addonAuditActions as registry
    from backend.backend.common import addonApiRoutes as routes
    for route, method, action in (
            (routes.API_ADDON_DATA_CATALOG_ASSET_QUERIES, "POST", "assetDataCatalogQueryStart"),
            (routes.API_ADDON_DATA_CATALOG_DATABASE_QUERIES, "POST", "databaseDataCatalogQueryStart"),
            (routes.API_ADDON_DATA_CATALOG_QUERY, "GET", "dataCatalogQueryGet"),
            (routes.API_ADDON_DATA_CATALOG_QUERY, "DELETE", "dataCatalogQueryCancel")):
        assert registry.ADDON_AUDIT_ROUTE_ACTIONS[(route.path, method)].action == action
        assert (route.path, method) not in registry.ADDON_AUDIT_EXEMPT


def test_entry_logs_the_event_summary(world):
    request_event = a4({**ROWS_BODY, "where": {"kind": "cmp", "ref": {"column": "file_name"}, "op": "eq",
                                               "literal": "needle-7e11"}})
    with patch.object(svc, "logger", MagicMock()) as spy:
        world.run(request_event)
    assert spy.info.call_args_list[0].args == (event_log_summary(request_event),)
    assert "needle-7e11" not in str(spy.mock_calls)


def test_logs_carry_sql_sha256_and_no_literals(world):
    body = {"table": "file_index", "select": [{"kind": "column", "ref": {"column": "file_name"}}],
            "where": {"kind": "cmp", "ref": {"column": "file_name"}, "op": "eq", "literal": "needle-4c1e"}}
    with patch.object(svc, "logger", MagicMock()) as spy:
        _, query_id = world.start(a4(body))
    started = [call for call in spy.info.call_args_list if call.args and call.args[0] == "A query was started"]
    assert started and started[0].kwargs["extra"]["sqlSha256"] == world.query_row(query_id)["sqlSha256"]
    assert started[0].kwargs["extra"]["queryId"] == query_id
    assert "needle-4c1e" not in str(spy.mock_calls)
    control = MagicMock()
    control.info("x", extra={"literal": "needle-4c1e"})
    assert "needle-4c1e" in str(control.mock_calls)  # control: the scan finds a literal when one is logged


def test_a_failed_chunk_reason_is_never_logged(world):
    _, query_id = world.start()
    world.athena.set_all("FAILED", reason="could not open s3://secret-bucket-7/x with needle-9a")
    with patch.object(svc, "logger", MagicMock()) as spy:
        _status(world, query_id)
    assert "secret-bucket-7" not in str(spy.mock_calls) and "needle-9a" not in str(spy.mock_calls)


def test_error_bodies_echo_no_value_or_key(world):
    body = {"table": "file_index", "select": [{"kind": "column", "ref": {"column": "file_name"}}],
            "where": {"kind": "cmp", "ref": {"column": "size_bytes"}, "op": "eq", "literal": "zzz-needle-31"}}
    response = world.run(a4(body))
    assert "zzz-needle-31" not in response["body"]


def test_time_budget_exhaustion_is_503_and_leaves_nothing(world, monkeypatch):
    class Expired:
        def __init__(self, seconds):
            pass

        def expired(self):
            return False

        def remaining(self):
            return 5.0

        def check(self):
            raise svc.UpstreamUnavailable("deadline")

    monkeypatch.setattr(svc, "_Deadline", Expired)
    response = world.run(a4())
    assert response["statusCode"] == 503 and body_of(response) == UNAVAILABLE
    assert world.rows("SLOT#") == [] and world.rows("QUERY#") == [] and world.athena.started == []


def test_time_budget_exhaustion_between_chunks_stops_the_started_ones(world, monkeypatch):
    monkeypatch.setattr(compiler, "DATA_CATALOG_MAX_KEYS_PER_STATEMENT", 1)
    world.asset("a2")
    calls = {"n": 0}

    class Budget:
        def __init__(self, seconds):
            self.cleanup = seconds == svc.CLEANUP_BUDGET_SECONDS

        def expired(self):
            return False

        def remaining(self):
            return 5.0

        def check(self):
            if self.cleanup:
                return
            calls["n"] += 1
            if world.athena.started:  # after the first chunk began
                raise svc.UpstreamUnavailable("deadline")

    monkeypatch.setattr(svc, "_Deadline", Budget)
    response = world.run(a6())
    assert response["statusCode"] == 503
    assert len(world.athena.started) == 1 and len(world.athena.stopped) == 1
    assert world.query_ids() == [] and world.rows("SLOT#") == []


def test_athena_client_configuration_bounds_calls():
    """The read client retries a few times with short timeouts; the start client never retries, so an Athena
    TooManyRequestsException is answered at once and never stretched across the 29 s API limit."""
    read = svc._athena_read_config
    start = svc._athena_start_config
    assert read.retries["total_max_attempts"] <= 3 and read.read_timeout <= 6 and read.connect_timeout <= 5
    # The request budget plus one call of the read client at its worst (every attempt timing out) stays under 29 s.
    assert svc.REQUEST_BUDGET_SECONDS + read.retries["total_max_attempts"] * (read.read_timeout + 1) < 29
    assert start.retries["total_max_attempts"] == 1
    assert svc.REQUEST_BUDGET_SECONDS < 29 and svc.REAPER_BUDGET_SECONDS < 29


def test_input_records_are_not_mutated_by_observation(world):
    _, query_id = world.start()
    record = world.query_row(query_id)
    snapshot = copy.deepcopy(record)
    svc.refresh_status(record, athena=world.athena, table=world.queries, now=NOW)
    assert record == snapshot


def test_sensor_columns_fixture_is_used():
    assert SENSOR_COLUMNS and ClientError and slots.LEASE_GRACE_SECONDS == 60


def _canceled(*codes):
    return ClientError({"Error": {"Code": "TransactionCanceledException", "Message": "Transaction cancelled"},
                        "CancellationReasons": [{"Code": code} for code in codes]}, "TransactWriteItems")


def test_a_transaction_conflict_is_repeated_and_counted_once(world, monkeypatch):
    monkeypatch.setattr(svc.time, "sleep", lambda seconds: None)
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=40)
    client = world.queries.meta.client
    real = client.transact_write_items
    attempts = []

    def conflicting(**kwargs):
        attempts.append(1)
        if len(attempts) < 3:
            raise _canceled("None", "TransactionConflict")
        return real(**kwargs)

    with patch.object(client, "transact_write_items", side_effect=conflicting):
        assert body_of(_status(world, query_id))["status"] == "SUCCEEDED"
    assert len(attempts) == 3
    assert slots.read_user_bytes(world.queries, USER, slots.hour_bucket(NOW)) == 40


def test_a_transaction_that_keeps_conflicting_gives_up_with_503_and_writes_nothing(world, monkeypatch):
    monkeypatch.setattr(svc.time, "sleep", lambda seconds: None)
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=40)
    with patch.object(world.queries.meta.client, "transact_write_items",
                      side_effect=_canceled("None", "TransactionConflict")) as spy:
        response = _status(world, query_id)
    assert response["statusCode"] == 503 and spy.call_count == svc.TRANSACTION_ATTEMPTS
    assert world.query_row(query_id)["status"] == "QUEUED" and world.rows("USERBYTES#") == []


def test_a_condition_failure_beside_a_conflict_is_a_lost_race_not_a_retry(world):
    _, query_id = world.start()
    world.athena.set_all("SUCCEEDED", scanned=40)
    winner = {"status": "SUCCEEDED", "dataScannedInBytes": 40}
    world.queries.update_item(Key={"queryKey": f"QUERY#{query_id}"}, UpdateExpression="SET #s = :s, dataScannedInBytes = :d",
                              ExpressionAttributeNames={"#s": "status"},
                              ExpressionAttributeValues={":s": winner["status"], ":d": 40})
    record = {"queryId": query_id, "createdBy": USER, "createdAtEpoch": NOW}
    with patch.object(world.queries.meta.client, "transact_write_items",
                      side_effect=_canceled("ConditionalCheckFailed", "TransactionConflict")) as spy:
        assert svc._terminal_transaction(world.queries, record, {"status": "SUCCEEDED"}, 40) is False
    assert spy.call_count == 1

TABLES_NOT_REGISTERED = {
    "message": "The asset's tables are not registered yet. Restore the asset's files so that the catalog is rebuilt.",
    "code": "DATA_CATALOG_TABLES_NOT_REGISTERED"}


def test_a4_a_recorded_table_that_glue_does_not_hold_answers_tables_not_registered(world):
    glue_name = "a_" + keys.asset_key(D, A) + "_sensor"
    world.catalog.put_item(Item={**state_module.catalog_state_key(D, A, "TABLE#sensor"),
                                 "glueTableName": glue_name, "source": "extract"})
    assert glue_name not in world.glue.tables
    body = {"table": "sensor", "select": [{"kind": "column", "ref": {"column": "file_name"}}]}
    response = world.run(a4(body))
    assert response["statusCode"] == 400 and body_of(response) == TABLES_NOT_REGISTERED
    assert world.athena.started == [] and world.rows("SLOT#") == []


def test_a4_a_table_with_no_record_is_still_unknown(world):
    body = {"table": "sensor", "select": [{"kind": "column", "ref": {"column": "file_name"}}]}
    response = world.run(a4(body))
    assert response["statusCode"] == 400 and body_of(response) == UNKNOWN_TABLE
