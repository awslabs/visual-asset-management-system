# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog asset and database routes (status, schema, reprocess, database schema):
authorization order, the status derivation, the schema read, the reprocess pre-flight and dedupe, the disconnected
bucket 409, the audit records and the logging rule. Tables are moto; Glue, S3 and SQS are fakes."""

import calendar
import hashlib
import inspect
import io
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from common.bucketRegistrations import BUCKET_NOT_CONNECTED_MESSAGE
from backend.backend.common.eventLogSummary import event_log_summary
from backend.backend.handlers.addon.assetDataCatalog import assetDataCatalogService as svc
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogAuthzScope as scope
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogKeys
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogPreflight as pf
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogState as st
from backend.backend.handlers.addon.assetDataCatalog.catalogLaunch import CatalogLaunchMessageModel
from backend.backend.models.addon import assetDataCatalog as models
from models.common import BucketNotConnectedError, VAMSGeneralErrorResponse

pytestmark = pytest.mark.unit

REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
D, A, BUCKET = "db1", "a1", "vams-assets"
CLAIMS = {"tokens": ["u1"], "roles": ["r"], "username": "u1"}
NOW = "2026-11-07T12:00:00Z"
NOW_EPOCH = calendar.timegm(time.strptime(NOW, "%Y-%m-%dT%H:%M:%SZ"))
STALE = st.iso_at(NOW_EPOCH - st.REPROCESS_MARKER_TTL_SECONDS - 60)
LIVE = st.iso_at(NOW_EPOCH - st.REPROCESS_MARKER_TTL_SECONDS + 60)
RUN_STARTED = int(NOW_EPOCH) - 60
CAP = "dataCatalogued"
VALID_SCHEMA = json.dumps({"schemaVersion": 1, "tables": []}).encode()


# --------------------------------------------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------------------------------------------

def _event(method, path, path_parameters, body=None):
    return {"version": "2.0", "rawPath": path, "pathParameters": path_parameters, "queryStringParameters": None,
            "body": body, "requestContext": {"http": {"method": method, "path": path}, "requestId": "r1"}}


def _rest_event(method, path, path_parameters, body=None):
    """The REST API (v1) shape: top-level method and path, no ``requestContext.http``."""
    return {"httpMethod": method, "path": path, "pathParameters": path_parameters, "queryStringParameters": None,
            "body": body, "requestContext": {"requestId": "r1", "identity": {"sourceIp": "1.2.3.4"}}}


def _a1(database=D, asset=A):
    return _event("GET", f"/addon/data-catalog/database/{database}/assets/{asset}/status",
                  {"databaseId": database, "assetId": asset})


def _a2(database=D, asset=A):
    return _event("GET", f"/addon/data-catalog/database/{database}/assets/{asset}/schema",
                  {"databaseId": database, "assetId": asset})


def _a3(body=None, database=D, asset=A):
    return _event("POST", f"/addon/data-catalog/database/{database}/assets/{asset}/reprocess",
                  {"databaseId": database, "assetId": asset}, None if body is None else json.dumps(body))


def _a5(database=D):
    return _event("GET", f"/addon/data-catalog/database/{database}/schema", {"databaseId": database})


def _body(response):
    return json.loads(response["body"])


# --------------------------------------------------------------------------------------------------------------
# World
# --------------------------------------------------------------------------------------------------------------

class FakeEnforcer:
    def __init__(self, tier1=True, tier2=True, classes=None, denied=()):
        self.tier1, self.tier2, self.classes = tier1, tier2, classes or {}
        self.denied = set(denied)
        self.enforce_calls = []

    def enforceAPI(self, event):
        return self.tier1

    def enforce(self, obj, act):
        self.enforce_calls.append((obj, act))
        return self.tier2 and obj.get("assetId") not in self.denied

    def classify(self, object_type, act, database_ids):
        return {d: self.classes.get(d, "FULL") for d in database_ids}

    def policy_unavailable(self):
        return False

    def effective_object_policies(self, object_type, action):
        return None


class FakeBody:
    def __init__(self, data):
        self._data = data

    def read(self, amount=None):
        return self._data if amount is None else self._data[:amount]


def _client_error(code, operation="Op"):
    return ClientError({"Error": {"Code": code, "Message": "raw text naming vams-assets"}}, operation)


class FakeS3:
    """list_objects_v2, get_object and head_object over a dict of key -> bytes."""

    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.calls = []
        self.heads = []
        self.lists = 0
        self.errors = {}  # key -> error code raised by get_object

    def list_objects_v2(self, **kwargs):
        self.calls.append(("list_objects_v2", kwargs))
        self.lists += 1
        prefix, delimiter = kwargs["Prefix"], kwargs.get("Delimiter")
        size = kwargs.get("MaxKeys", 1000)
        entries, seen = [], set()
        after = kwargs.get("StartAfter", "")
        for key in sorted(self.objects):
            if not key.startswith(prefix) or key <= after:
                continue
            rest = key[len(prefix):]
            if delimiter and delimiter in rest:
                common = prefix + rest.split(delimiter, 1)[0] + delimiter
                if common not in seen:
                    seen.add(common)
                    entries.append(("prefix", common))
            else:
                entries.append(("key", key))
        start = int(kwargs.get("ContinuationToken", 0))
        page = entries[start:start + size]
        out = {"Contents": [{"Key": value} for kind, value in page if kind == "key"],
               "CommonPrefixes": [{"Prefix": value} for kind, value in page if kind == "prefix"],
               "IsTruncated": start + size < len(entries)}
        if out["IsTruncated"]:
            out["NextContinuationToken"] = str(start + size)
        return out

    def get_object(self, **kwargs):
        self.calls.append(("get_object", kwargs))
        if kwargs["Key"] in self.errors:
            raise _client_error(self.errors[kwargs["Key"]], "GetObject")
        if kwargs["Key"] not in self.objects:
            raise _client_error("NoSuchKey", "GetObject")
        data = self.objects[kwargs["Key"]]
        if "Range" in kwargs:  # bytes=0-N
            data = data[: int(kwargs["Range"].rsplit("-", 1)[1]) + 1]
        return {"Body": FakeBody(data)}

    def head_object(self, **kwargs):
        self.calls.append(("head_object", kwargs))
        self.heads.append(kwargs["Key"])
        if kwargs["Key"] not in self.objects:
            raise _client_error("404", "HeadObject")
        return {"VersionId": "v1"}


class FakeGlue:
    def __init__(self, tables=None):
        self.tables = tables or {}
        self.calls = []

    def get_database(self, Name):
        self.database_reads = getattr(self, "database_reads", 0) + 1
        if getattr(self, "database_error", None):
            raise self.database_error
        return {"Database": {"CreateTime": datetime(2026, 2, 1, tzinfo=timezone.utc)}}

    def get_table(self, DatabaseName, Name):
        self.calls.append((DatabaseName, Name))
        if Name not in self.tables:
            raise _client_error("EntityNotFoundException", "GetTable")
        return {"Table": self.tables[Name]}


def glue_table(name, columns):
    return {"Name": name, "StorageDescriptor": {"Columns": [{"Name": n, "Type": t} for n, t in columns]},
            "PartitionKeys": [{"Name": "db_key", "Type": "string"}, {"Name": "asset_key", "Type": "string"}]}


class World:
    def __init__(self):
        ddb = boto3.resource("dynamodb", region_name=REGION)
        self.ddb = ddb
        self.assets = ddb.create_table(
            TableName="t-assets", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"}, {"AttributeName": "assetId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "databaseId", "AttributeType": "S"},
                                  {"AttributeName": "assetId", "AttributeType": "S"}])
        self.buckets = ddb.create_table(
            TableName="t-buckets", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "bucketId", "KeyType": "HASH"},
                       {"AttributeName": "bucketName:baseAssetsPrefix", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "bucketId", "AttributeType": "S"},
                                  {"AttributeName": "bucketName:baseAssetsPrefix", "AttributeType": "S"}])
        self.catalog = ddb.create_table(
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
        self.enforcer = FakeEnforcer()
        self.s3 = FakeS3({f"{A}/": b"", f"{A}/x.csv": b"1"})
        self.glue = FakeGlue()
        self.sqs = MagicMock()
        self.nested_holder = lambda key: None
        self.register()

    def register(self, bucket_id="b1", **extra):
        self.buckets.put_item(Item={"bucketId": bucket_id, "bucketName:baseAssetsPrefix": f"{BUCKET}:/",
                                    "bucketName": BUCKET, "baseAssetsPrefix": "/", **extra})

    def asset(self, asset_id=A, database_id=D, caps=(CAP,), location=None, **fields):
        row = {"databaseId": database_id, "assetId": asset_id, "assetCapabilities": list(caps), "isDistributable": True, "bucketId": "b1",
               "assetLocation": {"Key": location or f"{asset_id}/"}, **fields}
        self.assets.put_item(Item=row)
        return row

    def record(self, asset_id=A, database_id=D, **fields):
        self.catalog.put_item(Item={**st.catalog_state_key(database_id, asset_id, "ASSET"), "databaseId": database_id,
                                    "assetId": asset_id, "state": "enabled", "generation": 3, **fields})

    def table_row(self, name, source="extract", glue_name=None, asset_id=A, database_id=D):
        self.catalog.put_item(Item={**st.catalog_state_key(database_id, asset_id, f"TABLE#{name}"),
                                    "glueTableName": glue_name or name, "source": source})

    def pending(self, asset_id=A, database_id=D):
        return self.catalog.get_item(Key=st.catalog_state_key(database_id, asset_id, "ASSET")).get("Item", {})


@pytest.fixture
def world():
    svc._database_cache.clear()
    with mock_aws():
        w = World()
        nested = MagicMock()
        nested.holder.side_effect = lambda key: w.nested_holder(key)
        with patch.object(svc, "asset_table", w.assets), patch.object(svc, "buckets_table", w.buckets), \
                patch.object(svc, "catalog_state_table", w.catalog), patch.object(svc, "dynamodb", w.ddb), patch.object(svc, "_ASSET_TABLE_NAME", w.assets.name), \
                patch.object(svc, "glue_client", w.glue), patch.object(svc, "sqs_client", w.sqs), \
                patch.object(svc, "s3_client_for_bucket", lambda details: w.s3), \
                patch.object(svc, "request_to_claims", return_value=CLAIMS), \
                patch.object(svc, "CasbinEnforcer", side_effect=lambda claims: w.enforcer), \
                patch.object(scope, "CasbinEnforcer", side_effect=lambda claims: w.enforcer), \
                patch.object(svc, "nested_locations_of_asset", return_value=nested), \
                patch.object(svc, "_now_epoch", return_value=NOW_EPOCH), \
                patch.object(svc, "log_action") as audit:
            w.audit = audit
            w.nested = nested
            yield w


def _run(event):
    return svc.lambda_handler(event, None)


# --------------------------------------------------------------------------------------------------------------
# Bucket details
# --------------------------------------------------------------------------------------------------------------

def test_asset_bucket_details_fields(world):
    world.register(baseAssetsPrefix="/assets", assetLayout="{databaseId}/{assetId}", bucketRegion="us-west-2")
    row = world.asset()
    details = st.asset_bucket_details(row, buckets_table=world.buckets)
    assert details["bucketId"] == "b1" and details["bucketName"] == BUCKET
    assert details["baseAssetsPrefix"] == "assets/"
    assert details["bucketStatus"] == "active"
    assert details["assetLayout"] == "{databaseId}/{assetId}"
    assert details["bucketRegion"] == "us-west-2"
    world.register(baseAssetsPrefix="/")
    assert st.asset_bucket_details(row, buckets_table=world.buckets)["assetLayout"] == "{assetId}"


def test_asset_bucket_details_disconnected_raises_409(world):
    world.register(retired=True)
    with pytest.raises(BucketNotConnectedError) as raised:
        st.asset_bucket_details(world.asset(), buckets_table=world.buckets)
    assert raised.value.status_code == 409
    assert raised.value.user_message == BUCKET_NOT_CONNECTED_MESSAGE


def test_asset_bucket_details_missing_row_raises_general_error(world):
    for row in ({"assetId": A}, {**world.asset(), "bucketId": "absent"}):
        with pytest.raises(VAMSGeneralErrorResponse) as raised:
            st.asset_bucket_details(row, buckets_table=world.buckets)
        assert not isinstance(raised.value, BucketNotConnectedError)


# --------------------------------------------------------------------------------------------------------------
# Authorization
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("event", [_a1(), _a2(), _a3(), _a5()])
def test_tier1_denied_returns_403(world, event):
    world.enforcer.tier1 = False
    world.asset()
    assert _run(event)["statusCode"] == 403
    assert world.enforcer.enforce_calls == []


def test_empty_tokens_returns_403(world):
    with patch.object(svc, "request_to_claims", return_value={"tokens": []}), \
            patch.object(svc, "CasbinEnforcer") as never:
        assert _run(_a1())["statusCode"] == 403
    never.assert_not_called()


def test_tier2_denied_returns_403_before_existence(world):
    world.enforcer.tier2 = False
    assert _run(_a1(asset="missing"))["statusCode"] == 403  # a missing asset under a denying role: 403, not 404
    assert _run(_a2(asset="missing"))["statusCode"] == 403
    assert _run(_a3(asset="missing"))["statusCode"] == 403


def test_missing_asset_returns_404(world):
    for event in (_a1(asset="missing"), _a2(asset="missing"), _a3(asset="missing")):
        response = _run(event)
        assert response["statusCode"] == 404 and _body(response) == {"message": "Asset not found"}


def test_archived_asset_returns_404(world):
    world.asset(status="archived")
    assert _run(_a1())["statusCode"] == 404


def test_tier2_uses_get_for_reads_and_post_for_reprocess(world):
    world.asset()
    _run(_a1())
    _run(_a3())
    assert [act for _, act in world.enforcer.enforce_calls][:1] == ["GET"]
    assert world.enforcer.enforce_calls[-1][1] == "POST"
    assert world.enforcer.enforce_calls[0][0]["object__type"] == "asset"


def test_invalid_ids_return_400(world):
    assert _run(_a1(database="bad id!"))["statusCode"] == 400


def test_unknown_route_is_404(world):
    event = _event("GET", "/addon/data-catalog/queries/q1", {})
    assert _run(event)["statusCode"] == 404 or _run(event)["statusCode"] == 400


def test_rest_event_shape_a1_get(world):
    world.asset()
    world.record()
    event = _rest_event("GET", f"/addon/data-catalog/database/{D}/assets/{A}/status", {"databaseId": D, "assetId": A})
    response = _run(event)
    assert response["statusCode"] == 200
    assert _body(response)["catalogStatus"] == "ready"


def test_rest_event_shape_a3_post(world):
    world.asset()
    world.record()
    event = _rest_event("POST", f"/addon/data-catalog/database/{D}/assets/{A}/reprocess", {"databaseId": D, "assetId": A})
    assert event["body"] is None
    response = _run(event)
    assert response["statusCode"] == 200 and _body(response)["status"] == "queued"
    assert world.sqs.send_message.call_count == 1


# --------------------------------------------------------------------------------------------------------------
# The status route
# --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("record,expected", [
    (None, "notEnabled"),
    ({"state": "deregistering"}, "deregistered"),
    ({"state": "deregistered"}, "deregistered"),
    ({"state": "enabled", "failureReason": "DataCatalogFolderConflict"}, "failed"),
    ({"state": "enabling", "failureReason": "DataCatalogFolderConflict"}, "failed"),
    ({"state": "deregistering", "failureReason": "DataCatalogFolderConflict"}, "deregistered"),
    ({"state": "enabling"}, "building"),
    ({"state": "enabled", "openRuns": [{"runId": "r", "startedAt": RUN_STARTED}]}, "building"),
    ({"state": "enabled", "openRuns": [{"runId": "r", "startedAt": RUN_STARTED, "endedAt": RUN_STARTED}]}, "ready"),
    ({"state": "enabled", "pendingWholeAssetRunId": "r"}, "building"),
    ({"state": "enabled", "pendingReprocessRunId": "r", "pendingReprocessSince": LIVE}, "building"),
    ({"state": "enabled", "pendingReprocessRunId": "r", "pendingReprocessSince": STALE}, "ready"),
    ({"state": "enabled", "pendingReprocessRunId": "r"}, "ready"),  # no time: not written by the reprocess route, so stale
    ({"state": "unknownState"}, "ready"),
    ({"state": "enabled"}, "ready"),
])
def test_a1_status_derivation(world, record, expected):
    world.asset()
    if record is not None:
        world.record(**{"state": "enabled", **record})
    body = _body(_run(_a1()))
    assert body["catalogStatus"] == expected
    if record and record.get("failureReason"):
        # The pipeline code, PascalCase, never the UPPER_SNAKE HTTP code.
        assert body["failureReason"] == "DataCatalogFolderConflict"


def test_a1_status_returns_the_failure_detail_as_plain_text_only_with_a_reason(world):
    world.asset()
    world.record(state="enabling", failureReason="DataCatalogFolderConflict",
                 failureDetail="3 objects in the asset's .vams-catalog/ folder are not catalog files.\x1b[31m\u202e " + "x" * 2000)
    body = _body(_run(_a1()))
    assert body["catalogStatus"] == "failed" and body["failureReason"] == "DataCatalogFolderConflict"
    assert body["failureDetail"].startswith("3 objects in the asset's .vams-catalog/ folder are not catalog files.?[31m?")
    assert len(body["failureDetail"]) == 1000
    # A detail left on a record that holds no reason is not shown.
    world.record(state="enabled", failureDetail="stale text")
    stale = _body(_run(_a1()))
    assert stale["failureReason"] is None and stale["failureDetail"] is None


def test_a1_enabled_record_committed_before_the_glue_database_is_building(world):
    """The add-on was switched off and on; the record's last commit is in the deleted database."""
    world.asset()
    world.record(lastCatalogCompletedAt="2026-01-01T00:00:00Z")  # the fake database was created 2026-02-01
    assert _body(_run(_a1()))["catalogStatus"] == "building"
    svc._database_cache.clear()
    world.record(lastCatalogCompletedAt="2026-03-01T00:00:00Z")
    assert _body(_run(_a1()))["catalogStatus"] == "ready"


def test_a1_reads_the_glue_database_only_for_an_enabled_record_with_a_commit(world):
    world.asset()
    world.record()
    _run(_a1())
    world.record(state="enabling", lastCatalogCompletedAt="2026-01-01T00:00:00Z")
    _run(_a1())
    assert getattr(world.glue, "database_reads", 0) == 0


def test_a1_reads_the_glue_database_once_a_minute_at_most(world):
    world.asset()
    world.record(lastCatalogCompletedAt="2026-03-01T00:00:00Z")
    for _ in range(5):
        assert _body(_run(_a1()))["catalogStatus"] == "ready"
    assert world.glue.database_reads == 1


def test_a1_is_building_not_ready_when_the_glue_database_cannot_be_read(world):
    world.asset()
    world.record(lastCatalogCompletedAt="2026-03-01T00:00:00Z")
    world.glue.database_error = _client_error("ThrottlingException", "GetDatabase")
    response = _run(_a1())
    assert response["statusCode"] == 200 and _body(response)["catalogStatus"] == "building"
    world.glue.database_error = None  # a failed read is not cached
    assert _body(_run(_a1()))["catalogStatus"] == "ready"


def test_a1_capability_absent_is_200_with_capability_false(world):
    world.asset(caps=())
    response = _run(_a1())
    assert response["statusCode"] == 200
    assert _body(response)["capabilityEnabled"] is False and _body(response)["catalogStatus"] == "notEnabled"
    world.record(state="deregistered")
    assert _body(_run(_a1()))["catalogStatus"] == "deregistered"


def test_a1_lists_tables_with_source_including_file_index(world):
    world.asset()
    world.record()
    world.table_row("file_index")
    world.table_row("events", source="inPlace")
    tables = _body(_run(_a1()))["tables"]
    assert tables == [{"table": "file_index", "source": "extract"}, {"table": "events", "source": "inPlace"}]


def test_a1_file_index_only_asset_is_ready_with_one_table(world):
    world.asset()
    world.record()
    world.table_row("file_index")
    body = _body(_run(_a1()))
    assert body["catalogStatus"] == "ready"
    assert body["tables"] == [{"table": "file_index", "source": "extract"}]


def _ready_file_index_only(world, extra_objects=None, **asset_fields):
    world.asset(**asset_fields)
    world.record(lastCatalogCompletedAt="2026-03-01T00:00:00Z")
    world.table_row("file_index")
    world.s3.objects.update(extra_objects or {})


def test_a1_counts_ros2_bags_at_the_asset_root_plain_and_file_compressed(world):
    _ready_file_index_only(world, {f"{A}/a.db3": b"1", f"{A}/b.DB3.ZSTD": b"1", f"{A}/c.zstd": b"1",
                                   f"{A}/.db3.zstd": b"1"})
    body = _body(_run(_a1()))
    assert body["noTableReason"] == "dataFilesAtAssetRoot" and body["rootDataFileCount"] == 3  # x.csv, a, b


def test_a1_names_root_data_files_when_no_table_formed(world):
    _ready_file_index_only(world, {f"{A}/y.parquet": b"1", f"{A}/Z.CSV": b"1", f"{A}/model.glb": b"1",
                                   f"{A}/sub/w.csv": b"1"})
    body = _body(_run(_a1()))
    assert body["noTableReason"] == "dataFilesAtAssetRoot" and body["rootDataFileCount"] == 3  # x.csv, y.parquet, Z.CSV
    assert body["folderDataFileCount"] == 1  # sub/w.csv
    listing = [kwargs for name, kwargs in world.s3.calls if name == "list_objects_v2"]
    assert len(listing) == 1 and listing[0]["Prefix"] == f"{A}/" and listing[0]["MaxKeys"] <= svc.ROOT_DATA_FILE_COUNT_CAP


def test_a1_a_large_catalog_folder_does_not_hide_root_files(world):
    # .vams-catalog/ sorts before x.csv: 1,500 objects under it must not fill the page and lose the root hint.
    _ready_file_index_only(world, {f"{A}/.vams-catalog/part-{n:05d}.parquet": b"1" for n in range(1500)})
    body = _body(_run(_a1()))
    assert body["noTableReason"] == "dataFilesAtAssetRoot" and body["rootDataFileCount"] == 1  # x.csv
    listing = [kwargs for name, kwargs in world.s3.calls if name == "list_objects_v2"]
    assert len(listing) == 2 and listing[1]["StartAfter"] == f"{A}/catalog0"


def test_a1_a_large_catalog_folder_does_not_fake_live_or_skipped_files(world):
    # Only catalog files plus a folder of non-data files: no reason, and never noLiveFiles (a live file exists).
    _ready_file_index_only(world, {f"{A}/.vams-catalog/part-{n:05d}.parquet": b"1" for n in range(1500)})
    del world.s3.objects[f"{A}/x.csv"]
    world.s3.objects[f"{A}/sub/w.glb"] = b"1"
    body = _body(_run(_a1()))
    assert body["noTableReason"] is None and body["folderDataFileCount"] is None
    del world.s3.objects[f"{A}/sub/w.glb"]
    assert _body(_run(_a1()))["noTableReason"] == "noLiveFiles"


def test_a1_a_large_catalog_folder_still_finds_skipped_folder_files(world):
    _ready_file_index_only(world, {f"{A}/.vams-catalog/part-{n:05d}.parquet": b"1" for n in range(1200)})
    del world.s3.objects[f"{A}/x.csv"]
    world.s3.objects[f"{A}/run1/bag.mcap"] = b""
    body = _body(_run(_a1()))
    assert body["noTableReason"] == "dataFilesSkipped" and body["folderDataFileCount"] == 1


def test_a1_more_than_a_thousand_other_objects_stay_bounded_and_give_no_no_live_files(world):
    _ready_file_index_only(world, {f"{A}/img/{n:05d}.png": b"1" for n in range(2500)})
    del world.s3.objects[f"{A}/x.csv"]
    body = _body(_run(_a1()))
    assert body["noTableReason"] is None
    # The folder was listed (at least once), and no more often than the cap allows.
    listings = [kwargs for name, kwargs in world.s3.calls if name == "list_objects_v2"]
    assert 1 <= len(listings) <= svc.ROOT_LISTING_CALL_CAP


def test_a1_says_data_files_in_folders_were_skipped(world):
    # An empty or unreadable bag in a folder forms no table: the status says the last run skipped the folder's data
    # files instead of reporting a bare ready.
    _ready_file_index_only(world, {f"{A}/run1/bag.mcap": b"", f"{A}/run1/notes.txt": b"1",
                                   f"{A}/.vams-catalog/schema.json": b"{}", f"{A}/_scratch/x.parquet": b"1"})
    del world.s3.objects[f"{A}/x.csv"]
    body = _body(_run(_a1()))
    assert body["noTableReason"] == "dataFilesSkipped"
    assert body["folderDataFileCount"] == 1 and body["rootDataFileCount"] is None


def test_a1_says_no_live_files_when_every_file_is_archived(world):
    # Archived files are not listed; only the catalog's own files remain.
    _ready_file_index_only(world, {f"{A}/.vams-catalog/schema.json": b"{}"})
    del world.s3.objects[f"{A}/x.csv"]
    body = _body(_run(_a1()))
    assert body["noTableReason"] == "noLiveFiles"
    assert body["rootDataFileCount"] is None and body["folderDataFileCount"] is None


def test_a1_gives_no_reason_without_data_files(world):
    _ready_file_index_only(world, {f"{A}/sub/w.glb": b"1", f"{A}/model.glb": b"1"})
    del world.s3.objects[f"{A}/x.csv"]
    body = _body(_run(_a1()))
    assert body["noTableReason"] is None and body["rootDataFileCount"] is None
    assert body["folderDataFileCount"] is None


def test_a1_does_not_claim_no_live_files_from_a_partial_listing(world):
    _ready_file_index_only(world, {f"{A}/.vams-catalog/t{i:04d}.parquet": b"1" for i in range(svc.ROOT_DATA_FILE_COUNT_CAP)})
    world.s3.objects[f"{A}/zz/model.glb"] = b"1"
    del world.s3.objects[f"{A}/x.csv"]
    assert _body(_run(_a1()))["noTableReason"] is None


def test_a1_gives_no_reason_when_a_table_formed(world):
    _ready_file_index_only(world)
    world.table_row("events", source="inPlace")
    body = _body(_run(_a1()))
    assert body["noTableReason"] is None and body["rootDataFileCount"] is None
    assert world.s3.lists == 0


@pytest.mark.parametrize("record", [{"state": "enabled", "pendingWholeAssetRunId": "r"}, {"state": "deregistered"}])
def test_a1_lists_the_root_only_when_ready(world, record):
    _ready_file_index_only(world)
    world.record(**record)
    body = _body(_run(_a1()))
    assert body["noTableReason"] is None
    assert world.s3.lists == 0


def test_a1_root_listing_failure_leaves_the_status_unchanged(world):
    _ready_file_index_only(world)
    world.s3.list_objects_v2 = MagicMock(side_effect=_client_error("AccessDenied", "ListObjectsV2"))
    response = _run(_a1())
    assert response["statusCode"] == 200 and _body(response)["catalogStatus"] == "ready"
    assert _body(response)["noTableReason"] is None


def test_a1_gives_no_reason_for_a_single_file_asset(world):
    _ready_file_index_only(world, location=f"{A}/x.csv")
    assert _body(_run(_a1()))["noTableReason"] is None


def test_root_data_extensions_match_the_pipeline_inference():
    source = (Path(__file__).resolve().parents[5] / "backendPipelines" / "system" / "assetDataCatalog" / "lambda"
              / "catalogInference.py").read_text()
    kinds = re.search(r"_EXTENSION_KINDS = \{(.*?)\}", source, re.S).group(1)
    assert set(re.findall(r'"(\.[a-z0-9.]+)":', kinds)) == set(svc.ROOT_DATA_FILE_EXTENSIONS)


def test_a1_body_keys(world):
    world.asset()
    world.record(schemaHash="h", schemaSource="user", lastCatalogExecutionId="e1", lastCatalogCompletedAt="2026-01-01T00:00:00Z")
    body = _body(_run(_a1()))
    assert set(body) == {"databaseId", "assetId", "capabilityEnabled", "catalogStatus", "generation", "schemaHash",
                         "schemaSource", "lastCatalogExecutionId", "lastCatalogCompletedAt", "tables", "failureReason",
                         "failureDetail", "noTableReason", "rootDataFileCount", "folderDataFileCount"}
    assert body["generation"] == 3 and body["failureReason"] is None
    world.catalog.delete_item(Key=st.catalog_state_key(D, A, "ASSET"))
    absent = _body(_run(_a1()))
    assert set(absent) == set(body) and absent["generation"] is None and absent["schemaHash"] is None


def test_a1_and_a5_do_not_read_the_bucket_row(world):
    world.asset()
    world.record()
    broken = MagicMock()
    with patch.object(svc, "buckets_table", broken), \
            patch.object(scope.DatabaseAccessManager, "get_accessible_database", staticmethod(lambda d, c: d)), \
            patch.object(scope, "classify_database_asset_access", lambda enforcer, ids, act="GET": {D: "FULL"}):
        assert _run(_a1())["statusCode"] == 200
        assert _run(_a5())["statusCode"] == 200
    broken.query.assert_not_called()
    broken.get_item.assert_not_called()


# --------------------------------------------------------------------------------------------------------------
# The asset schema route
# --------------------------------------------------------------------------------------------------------------

def _schema_json(description="Event rows", nullable=False):
    return json.dumps({"schemaVersion": 1, "tables": [{
        "name": "events", "source": "catalog", "format": "parquet", "location": ".vams-catalog/tables/events/",
        "columns": [{"name": "ts", "type": "bigint", "nullable": nullable, "description": description}]}]}).encode()


def _a2_world(world, schema=None):
    world.asset()
    world.record(schemaHash="h1")
    world.table_row("file_index")
    world.table_row("events", source="catalog", glue_name="g_events")
    world.glue.tables = {
        "file_index": glue_table("file_index", [("database_id", "string"), ("asset_id", "string"), ("size_bytes", "bigint")]),
        "g_events": glue_table("g_events", [("ts", "bigint"), ("name", "string")]),
    }
    if schema is not None:
        world.s3.objects[f"{A}/.vams-catalog/schema.json"] = schema


def test_a2_capability_absent_400_not_enabled(world):
    world.asset(caps=())
    response = _run(_a2())
    assert response["statusCode"] == 400
    assert _body(response) == {"message": "Asset is not set for Data Catalog", "code": "DATA_CATALOG_NOT_ENABLED_FOR_ASSET"}


def test_a2_schema_types_from_glue_and_descriptions_from_live_schema_json(world):
    _a2_world(world, _schema_json())
    body = _body(_run(_a2()))
    assert body["schemaHash"] == "h1"
    by_table = {t["table"]: t for t in body["tables"]}
    assert [t["table"] for t in body["tables"]][0] == "file_index"
    ts = by_table["events"]["columns"][0]
    assert ts == {"name": "ts", "type": "bigint", "nullable": False, "description": "Event rows"}
    assert by_table["events"]["columns"][1] == {"name": "name", "type": "string", "nullable": True, "description": ""}
    assert by_table["events"]["source"] == "catalog"
    assert by_table["file_index"]["columns"][2]["description"] == svc.FILE_INDEX_COLUMN_DESCRIPTIONS["size_bytes"]
    assert world.glue.calls[0][0] == os.environ["ASSET_DATA_CATALOG_GLUE_DATABASE"]


def test_a2_never_returns_db_key_or_asset_key_columns(world):
    _a2_world(world, _schema_json())
    world.glue.tables["g_events"]["StorageDescriptor"]["Columns"] += [
        {"Name": "db_key", "Type": "string"}, {"Name": "asset_key", "Type": "string"}]
    names = {c["name"] for t in _body(_run(_a2()))["tables"] for c in t["columns"]}
    assert not names & {"db_key", "asset_key"}


@pytest.mark.parametrize("schema", [None, b"{not json"])
def test_a2_missing_or_invalid_schema_json_gives_nullable_true(world, schema):
    _a2_world(world, schema)
    response = _run(_a2())
    assert response["statusCode"] == 200
    for table in _body(response)["tables"]:
        for column in table["columns"]:
            assert column["nullable"] is True
            if table["table"] == "events":
                assert column["description"] == ""


def test_a2_skips_a_table_glue_does_not_have(world):
    _a2_world(world, None)
    del world.glue.tables["g_events"]
    assert [t["table"] for t in _body(_run(_a2()))["tables"]] == ["file_index"]


# --------------------------------------------------------------------------------------------------------------
# Disconnected bucket
# --------------------------------------------------------------------------------------------------------------

def test_a2_disconnected_bucket_409_not_the_schema_fallback(world):
    _a2_world(world, None)
    world.register(retired=True)
    with patch.object(svc, "bucket_not_connected_error", wraps=svc.bucket_not_connected_error) as spy:
        response = _run(_a2())
    assert response["statusCode"] == 409 and _body(response) == {"message": BUCKET_NOT_CONNECTED_MESSAGE}
    assert spy.call_count == 1 and spy.call_args.args[1]["requestContext"]["requestId"] == "r1"
    assert world.s3.calls == []


@pytest.mark.parametrize("body", [None, {"relativeFileKey": "/x.csv"}])
def test_a3_disconnected_bucket_409_queues_nothing(world, body):
    world.asset()
    world.record()
    world.register(retired=True)
    response = _run(_a3(body))
    assert response["statusCode"] == 409 and _body(response) == {"message": BUCKET_NOT_CONNECTED_MESSAGE}
    assert world.s3.calls == []
    world.sqs.send_message.assert_not_called()
    assert "pendingReprocessRunId" not in world.pending()


def test_disconnected_bucket_checked_after_tier2(world):
    world.asset()
    world.register(retired=True)
    world.enforcer.tier2 = False
    assert _run(_a2())["statusCode"] == 403
    assert _run(_a3())["statusCode"] == 403


# --------------------------------------------------------------------------------------------------------------
# The reprocess route
# --------------------------------------------------------------------------------------------------------------

def _sent(world):
    return json.loads(world.sqs.send_message.call_args.kwargs["MessageBody"])


def test_a3_whole_asset_queued(world):
    world.asset()
    world.record()
    response = _run(_a3())
    body = _body(response)
    assert response["statusCode"] == 200 and body["status"] == "queued"
    run_id = body["runId"]
    stored = world.pending()
    assert stored["pendingReprocessRunId"] == run_id and stored["pendingReprocessSince"] == NOW
    message = _sent(world)
    CatalogLaunchMessageModel(**message)
    assert message["relativeFileKey"] == "/" and message["versionId"] == "" and message["reason"] == "reprocess"
    assert message["chunk"] == 0 and message["deferCount"] == 0 and "triggerType" not in message
    assert body["executionGroupId"] == "ana-" + hashlib.sha1(run_id.encode()).hexdigest()[:16]
    assert world.sqs.send_message.call_args.kwargs["QueueUrl"] == os.environ["ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL"]


@pytest.mark.parametrize("body", [None, {}, {"relativeFileKey": "/"}])
def test_a3_empty_bodies_mean_the_whole_asset(world, body):
    world.asset()
    world.record()
    assert _body(_run(_a3(body)))["status"] == "queued"
    assert _sent(world)["relativeFileKey"] == "/"


def test_a3_already_queued_returns_pending_run_id(world):
    world.asset()
    world.record(pendingReprocessRunId="r-old", pendingReprocessSince="2026-11-07T11:00:00Z")
    response = _run(_a3())
    body = _body(response)
    assert response["statusCode"] == 200 and body == {"runId": "r-old", "status": "alreadyQueued"}
    world.sqs.send_message.assert_not_called()
    assert world.pending()["pendingReprocessRunId"] == "r-old"


def test_a3_single_file_reads_version_with_head_object_and_skips_dedupe(world):
    world.asset()
    world.record(pendingReprocessRunId="r-old")
    response = _run(_a3({"relativeFileKey": "/x.csv"}))
    assert _body(response)["status"] == "queued"
    assert ("head_object", {"Bucket": BUCKET, "Key": "a1/x.csv"}) in world.s3.calls
    message = _sent(world)
    assert message["versionId"] == "v1" and message["relativeFileKey"] == "/x.csv"
    assert world.pending()["pendingReprocessRunId"] == "r-old"  # the whole-asset dedupe is untouched


def test_a3_single_file_missing_object_404(world):
    world.asset()
    world.record()
    response = _run(_a3({"relativeFileKey": "/absent.csv"}))
    assert response["statusCode"] == 404 and _body(response) == {"message": "File not found"}
    world.sqs.send_message.assert_not_called()


@pytest.mark.parametrize("value,key,relative", [
    ("/runs/b.csv", "a1/runs/b.csv", "/runs/b.csv"),
    ("a1/runs/b.csv", "a1/runs/b.csv", "/runs/b.csv"),
    ("runs/b.csv", "a1/runs/b.csv", "/runs/b.csv"),
])
def test_a3_single_file_key_resolution(world, value, key, relative):
    world.asset()
    world.record()
    world.s3.objects[key] = b"1"
    assert _run(_a3({"relativeFileKey": value}))["statusCode"] == 200
    assert ("head_object", {"Bucket": BUCKET, "Key": key}) in world.s3.calls
    assert _sent(world)["relativeFileKey"] == relative


def test_a3_single_file_key_resolution_on_a_layout_registration(world):
    world.register(baseAssetsPrefix="team1/", assetLayout="{databaseId}/{assetId}")
    world.asset(asset_id="a9", database_id="dbA", location="team1/dbA/a9/")
    world.s3.objects["team1/dbA/a9/x.csv"] = b"1"
    assert _run(_a3({"relativeFileKey": "/x.csv"}, database="dbA", asset="a9"))["statusCode"] == 200
    assert ("head_object", {"Bucket": BUCKET, "Key": "team1/dbA/a9/x.csv"}) in world.s3.calls
    assert _sent(world)["relativeFileKey"] == "/x.csv"


@pytest.mark.parametrize("value", ["//x.csv", "a1//x.csv"])
def test_a3_empty_segment_path_400(world, value):
    world.asset()
    world.record()
    world.s3.objects["a1//x.csv"] = b"1"
    response = _run(_a3({"relativeFileKey": value}))
    assert response["statusCode"] == 400
    assert dataCatalogKeys.EMPTY_SEGMENT_REASON in _body(response)["message"]
    assert world.s3.heads == []
    world.sqs.send_message.assert_not_called()
    world.s3.objects["a1/x.csv"] = b"1"
    assert _run(_a3({"relativeFileKey": "/x.csv"}))["statusCode"] == 200  # control
    assert ("head_object", {"Bucket": BUCKET, "Key": "a1/x.csv"}) in world.s3.calls


def test_empty_segment_message_names_the_reason():
    assert dataCatalogKeys.EMPTY_SEGMENT_REASON in models.RELATIVE_FILE_KEY_EMPTY_SEGMENT_MESSAGE


def test_a3_path_that_names_no_key_400(world):
    world.asset()
    world.record()
    with patch.object(svc.assetLocations, "object_key_for_request", return_value=None):
        response = _run(_a3({"relativeFileKey": "/x.csv"}))
    assert response["statusCode"] == 400 and _body(response) == {"message": models.RELATIVE_FILE_KEY_NOT_IN_ASSET_MESSAGE}
    world.sqs.send_message.assert_not_called()


def test_a3_single_file_held_by_a_nested_asset_404(world):
    world.asset()
    world.record()
    world.s3.objects["a1/sub/x.csv"] = b"1"
    world.nested_holder = lambda key: "a1/sub/" if key == "a1/sub/x.csv" else None
    response = _run(_a3({"relativeFileKey": "/sub/x.csv"}))
    assert response["statusCode"] == 404 and _body(response) == {"message": "File not found"}
    assert world.s3.heads == []
    world.sqs.send_message.assert_not_called()
    world.nested_holder = lambda key: None  # control
    assert _run(_a3({"relativeFileKey": "/sub/x.csv"}))["statusCode"] == 200


def test_a3_preflight_conflict_400(world):
    world.asset()
    world.record()
    world.s3.objects.update({"a1/.vams-catalog/schema.json": VALID_SCHEMA, "a1/.vams-catalog/notes.txt": b"x"})
    response = _run(_a3())
    assert response["statusCode"] == 400
    assert _body(response) == {"message": models.DATA_CATALOG_ERROR_MESSAGES["DATA_CATALOG_CATALOG_FOLDER_CONFLICT"],
                               "code": "DATA_CATALOG_CATALOG_FOLDER_CONFLICT"}
    world.sqs.send_message.assert_not_called()
    assert "pendingReprocessRunId" not in world.pending()


def test_a3_preflight_validates_schema_with_the_backend_parser(world):
    world.asset()
    world.record()
    world.s3.objects["a1/.vams-catalog/schema.json"] = b'{"schemaVersion": 2, "tables": []}'
    assert _run(_a3())["statusCode"] == 400
    world.s3.objects["a1/.vams-catalog/schema.json"] = VALID_SCHEMA
    world.s3.objects["a1/.vams-catalog/tables/t/part-0.parquet"] = b"x"
    assert _run(_a3())["statusCode"] == 200  # control: a valid schema with objects only under .vams-catalog/tables/


def test_a3_preflight_counts_an_object_a_nested_asset_holds_under_catalog_as_foreign(world):
    """The pre-flight module is shared with the pipeline and takes no nested-location filter: an object another
    asset holds under this asset's .vams-catalog/ folder is foreign, which is the safe side."""
    world.asset()
    world.record()
    world.s3.objects.update({"a1/.vams-catalog/schema.json": VALID_SCHEMA, "a1/.vams-catalog/notes.txt": b"x"})
    world.nested_holder = lambda key: "a1/.vams-catalog/" if key.endswith("notes.txt") else None
    response = _run(_a3())
    assert response["statusCode"] == 400 and _body(response)["code"] == "DATA_CATALOG_CATALOG_FOLDER_CONFLICT"


def test_a3_a_long_tables_listing_does_not_hide_a_foreign_child_or_block_a_clean_catalog(world):
    world.asset()
    world.record()
    world.s3.objects["a1/.vams-catalog/schema.json"] = VALID_SCHEMA
    world.s3.objects.update({f"a1/.vams-catalog/tables/t/part-{i:05d}.parquet": b"x" for i in range(2500)})
    assert _body(_run(_a3()))["status"] == "queued"
    world.catalog.update_item(Key=st.catalog_state_key(D, A, "ASSET"), UpdateExpression="REMOVE pendingReprocessRunId, pendingReprocessSince")
    world.s3.objects["a1/.vams-catalog/zzz-foreign.txt"] = b"x"  # sorts after every table file
    assert _run(_a3())["statusCode"] == 400


def test_a3_an_unknown_listing_is_refused_as_a_folder_conflict_and_claims_nothing(world):
    """The check passes only when it can show the folder holds nothing foreign. A tables/ folder whose
    first 10,000 keys are all folder markers (no schema.json) cannot be shown empty, so the reprocess route answers the
    catalogFolderConflict 400, sends nothing and writes no marker."""
    world.asset()
    world.record()
    world.s3.objects.update({f"a1/.vams-catalog/tables/m{i:05d}/": b"" for i in range(10001)})
    response = _run(_a3())
    assert response["statusCode"] == 400
    assert _body(response)["code"] == "DATA_CATALOG_CATALOG_FOLDER_CONFLICT"
    world.sqs.send_message.assert_not_called()
    assert "pendingReprocessRunId" not in world.pending()
    # Control: the same folder with a real table file is a conflict too (files without a schema.json), and an
    # empty tables/ folder of a few markers is not.
    for key in [k for k in world.s3.objects if k.startswith("a1/.vams-catalog/tables/m")]:
        del world.s3.objects[key]
    world.s3.objects["a1/.vams-catalog/tables/m00000/"] = b""
    assert _body(_run(_a3()))["status"] == "queued"


def test_a3_capability_absent_400(world):
    world.asset(caps=())
    response = _run(_a3())
    assert response["statusCode"] == 400 and _body(response)["code"] == "DATA_CATALOG_NOT_ENABLED_FOR_ASSET"
    world.sqs.send_message.assert_not_called()


def test_a3_send_failure_clears_pending_and_returns_500(world):
    world.asset()
    world.record()
    world.sqs.send_message.side_effect = _client_error("ServiceUnavailable", "SendMessage")
    response = _run(_a3())
    assert response["statusCode"] == 500
    stored = world.pending()
    assert "pendingReprocessRunId" not in stored and "pendingReprocessSince" not in stored


def test_the_marker_release_is_conditioned_on_the_run_id(world):
    world.asset()
    world.record(pendingReprocessRunId="keep", pendingReprocessSince=NOW)
    svc._release_marker(st.catalog_state_key(D, A, "ASSET"), "not-the-run")
    assert world.pending()["pendingReprocessRunId"] == "keep"
    svc._release_marker(st.catalog_state_key(D, A, "ASSET"), "keep")
    assert "pendingReprocessRunId" not in world.pending()


def test_a3_without_asset_record_sends_unrecorded(world):
    world.asset()
    response = _run(_a3())
    assert response["statusCode"] == 200 and _body(response)["status"] == "queued"
    world.sqs.send_message.assert_called_once()
    assert world.pending() == {}
    changes = world.audit.call_args.kwargs.get("changes")
    assert changes is None


def test_a3_requires_asset_post(world):
    world.asset()
    world.enforcer.tier2 = False
    assert _run(_a3())["statusCode"] == 403
    world.sqs.send_message.assert_not_called()


def test_a3_invalid_body_is_400_and_after_tier2(world):
    world.asset()
    world.record()
    assert _run(_a3("not an object"))["statusCode"] == 400
    bad = _a3()
    bad["body"] = "{not json"
    assert _run(bad)["statusCode"] == 400
    world.enforcer.tier2 = False
    assert _run(bad)["statusCode"] == 403


# --------------------------------------------------------------------------------------------------------------
# The database schema route
# --------------------------------------------------------------------------------------------------------------

@pytest.fixture
def a5(world):
    """The database check and the classification of the scope module, with a class the test sets."""
    classes = {"value": "FULL"}
    with patch.object(scope.DatabaseAccessManager, "get_accessible_database", staticmethod(lambda d, c: d)) as manager, \
            patch.object(scope, "classify_database_asset_access",
                         lambda enforcer, ids, act="GET": {i: classes["value"] for i in ids}):
        world.glue.tables = {"file_index": glue_table("file_index", [("database_id", "string"), ("asset_id", "string")])}
        world.classes = classes
        world.manager = manager
        yield world


def _cataloged(world, asset_id, **fields):
    world.asset(asset_id=asset_id, **fields)
    world.catalog.put_item(Item={**st.catalog_state_key(D, asset_id, "ASSET"), "databaseId": D, "assetId": asset_id,
                                 "catalogedDatabaseId": D, "state": "enabled"})


def _count(world):
    return _body(_run(_a5()))["catalogedAssetCount"]


def test_a5_full_counts_only_live_assets_with_the_capability(a5):
    for asset_id in ("a1", "a2", "a3"):
        _cataloged(a5, asset_id)
    _cataloged(a5, "nocap", caps=())  # a catalog row whose asset lost the capability
    _cataloged(a5, "gone")
    a5.assets.delete_item(Key={"databaseId": D, "assetId": "gone"})  # archived: the live row is gone
    assert _count(a5) == 3


def test_a5_partial_counts_only_what_the_caller_may_read(a5):
    a5.classes["value"] = "PARTIAL"
    for asset_id in ("a1", "a2", "a3", "a4"):
        _cataloged(a5, asset_id)
    a5.enforcer.denied = {"a2", "a4"}
    assert _count(a5) == 2
    a5.enforcer.denied = set(a5.enforcer.denied) | {"a1", "a3"}
    assert _count(a5) == 0


def test_a5_never_counts_more_than_the_caller_may_read_for_any_denied_set(a5):
    a5.classes["value"] = "PARTIAL"
    ids = [f"a{i}" for i in range(6)]
    for asset_id in ids:
        _cataloged(a5, asset_id)
    for mask in range(1 << len(ids)):
        denied = {asset_id for bit, asset_id in enumerate(ids) if mask >> bit & 1}
        a5.enforcer.denied = denied
        assert _count(a5) == len(ids) - len(denied)


def test_a5_is_capped_at_the_deployment_limit(a5, monkeypatch):
    monkeypatch.setenv("DATA_CATALOG_QUERY_MAX_ASSETS_PER_DATABASE_QUERY", "2")
    for asset_id in ("a1", "a2", "a3", "a4"):
        _cataloged(a5, asset_id)
    assert _count(a5) == 2
    assert _body(_run(_a5()))["catalogedAssetCountTruncated"] is True


def test_a5_omits_the_truncated_flag_when_the_count_was_not_cut(a5, monkeypatch):
    # Exactly the cap is not cut: the flag fires only when more than the cap exist.
    monkeypatch.setenv("DATA_CATALOG_QUERY_MAX_ASSETS_PER_DATABASE_QUERY", "2")
    for asset_id in ("a1", "a2"):
        _cataloged(a5, asset_id)
    body = _body(_run(_a5()))
    assert body["catalogedAssetCount"] == 2
    assert "catalogedAssetCountTruncated" not in body


def test_a5_keeps_quarantined_assets_and_reads_no_compliance_state(a5):
    a5.classes["value"] = "PARTIAL"
    _cataloged(a5, "a1")
    with patch.object(scope, "quarantined_among") as quarantined:
        assert _count(a5) == 1
    quarantined.assert_not_called()


def test_a5_none_403(a5):
    a5.classes["value"] = "NONE"
    assert _run(_a5())["statusCode"] == 403


def test_a5_database_get_denied_403_and_no_gsi_read(a5):
    table = MagicMock()
    with patch.object(scope.DatabaseAccessManager, "get_accessible_database", staticmethod(lambda d, c: None)), \
            patch.object(svc, "catalog_state_table", table):
        assert _run(_a5())["statusCode"] == 403
    table.query.assert_not_called()


def test_a5_checks_database_access_and_classifies_once(a5):
    _cataloged(a5, "a1")
    with patch.object(scope, "classify_database_asset_access", wraps=scope.classify_database_asset_access) as classify:
        assert _count(a5) == 1
    assert classify.call_count == 1


def test_a5_unresolved_asset_rows_503(a5):
    a5.classes["value"] = "PARTIAL"
    _cataloged(a5, "a1")
    with patch.object(scope, "batch_get_items", return_value=([], [{"databaseId": D, "assetId": "a1"}])), \
            patch.object(svc, "service_unavailable", wraps=svc.service_unavailable) as spy:
        response = _run(_a5())
    assert response["statusCode"] == 503 and _body(response) == {"message": "Service unavailable"}
    assert spy.call_args.kwargs["event"]["requestContext"]["requestId"] == "r1"


def test_a5_lists_file_index_columns_with_fixed_descriptions(a5):
    body = _body(_run(_a5()))
    assert body["tables"][0]["table"] == "file_index"
    assert body["tables"][0]["columns"][0] == {"name": "database_id", "type": "string", "nullable": True,
                                               "description": svc.FILE_INDEX_COLUMN_DESCRIPTIONS["database_id"]}
    a5.glue.tables = {}
    assert _body(_run(_a5()))["tables"] == []


def test_the_scope_builder_has_no_quarantine_switch():
    """The count is its own function: no parameter of the builder skips the compliance read."""
    parameters = inspect.signature(scope.build_database_scope).parameters
    assert not [name for name in parameters if "quarantin" in name.lower() or name.startswith("exclude")]
    assert "exclude_quarantined" not in inspect.getsource(scope.build_database_scope)
    # The count builds no CompileScope, so nothing can start a query from it.
    assert "CompileScope" not in inspect.getsource(scope.count_readable_cataloged_assets)
    assert "quarantined_among" not in inspect.getsource(scope.count_readable_cataloged_assets)


def test_the_count_never_exceeds_the_scope_the_builder_would_give(a5, monkeypatch):
    monkeypatch.setenv(scope.QUARANTINE_SETTING_ENV, "false")
    a5.classes["value"] = "PARTIAL"
    for asset_id in ("a1", "a2", "a3", "a4", "a5"):
        _cataloged(a5, asset_id)
    a5.enforcer.denied = {"a3"}
    built = scope.build_database_scope(CLAIMS, D, "rows", max_assets=5000, catalog_table=a5.catalog,
                                       asset_table_name="t-assets", dynamodb=a5.ddb, enforcer=a5.enforcer)
    assert _count(a5) == built.asset_count == 4


def test_file_index_column_descriptions_match_the_infra_column_list():
    text = (Path(__file__).resolve().parents[5] / "infra/lib/nestedStacks/addon/assetDataCatalog/fileIndexColumns.ts").read_text()
    block = text.split("FILE_INDEX_COLUMNS", 1)[1].split("];", 1)[0]
    names = re.findall(r'name:\s*"([^"]+)"', block)
    assert list(svc.FILE_INDEX_COLUMN_DESCRIPTIONS) == names
    assert names[0] == "database_id" and "db_key" not in names and "asset_key" not in names


# --------------------------------------------------------------------------------------------------------------
# Errors, audit, logging
# --------------------------------------------------------------------------------------------------------------

def test_raw_glue_error_never_returned(world):
    _a2_world(world, None)
    world.glue.get_table = MagicMock(side_effect=_client_error("AccessDeniedException", "GetTable"))
    response = _run(_a2())
    assert response["statusCode"] == 500
    assert BUCKET not in response["body"] and "raw text" not in response["body"]


@pytest.mark.parametrize("event,action", [
    (_a1(), "assetDataCatalogStatusGet"), (_a2(), "assetDataCatalogSchemaGet"),
    (_a3(), "assetDataCatalogReprocess"), (_a5(), "databaseDataCatalogSchemaGet")])
def test_each_route_records_its_action_on_success(world, event, action):
    world.asset()
    world.record()
    world.glue.tables = {"file_index": glue_table("file_index", [("database_id", "string")])}
    world.table_row("file_index")
    with patch.object(scope.DatabaseAccessManager, "get_accessible_database", staticmethod(lambda d, c: d)), \
            patch.object(scope, "classify_database_asset_access", lambda enforcer, ids, act="GET": {D: "FULL"}):
        response = _run(event)
    assert response["statusCode"] == 200
    assert world.audit.call_count == 1
    call = world.audit.call_args
    assert call.args[0] is event and call.args[1] == action
    assert call.kwargs["database_id"] == D
    if action != "databaseDataCatalogSchemaGet":
        assert call.kwargs["asset_id"] == A


def test_a3_records_what_it_wrote(world):
    world.asset()
    world.record()
    body = _body(_run(_a3()))
    call = world.audit.call_args
    assert call.kwargs["changes"] == {"pendingReprocessRunId": body["runId"], "pendingReprocessSince": NOW}
    assert call.kwargs["details"] == {"relativeFileKey": "/", "result": "queued", "executionGroupId": body["executionGroupId"]}
    world.audit.reset_mock()
    _run(_a3())
    again = world.audit.call_args
    assert again.kwargs.get("changes") is None and again.kwargs["details"]["result"] == "alreadyQueued"


def test_error_answers_record_no_action_in_the_handler(world):
    world.asset(caps=())
    assert _run(_a2())["statusCode"] == 400
    assert _run(_a1(asset="missing"))["statusCode"] == 404
    with patch.object(svc, "count_readable_cataloged_assets", side_effect=scope.DataCatalogScopeUnavailable("x")):
        assert _run(_a5())["statusCode"] == 503
    world.audit.assert_not_called()


def test_entry_logs_the_event_summary(world):
    world.asset()
    world.record()
    secret = "runs/secret-name-that-must-not-be-logged.csv"
    world.s3.objects["a1/" + secret] = b"1"
    event = _a3({"relativeFileKey": "/" + secret})
    spy = MagicMock()
    with patch.object(svc, "logger", spy):
        assert _run(event)["statusCode"] == 200
    first = spy.info.call_args_list[0]
    assert event_log_summary(event) in str(first)
    assert secret not in str(spy.mock_calls)
    control = MagicMock()
    control.info("x", extra={"body": event["body"]})
    assert secret in str(control.mock_calls)  # the scan does find a logged body


def test_the_function_environment_names_the_handler_reads_are_seeded():
    for name in ("ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL", "ASSET_DATA_CATALOG_GLUE_DATABASE",
                 "DATA_CATALOG_QUERY_MAX_ASSETS_PER_DATABASE_QUERY"):
        assert os.environ.get(name)
    assert io is not None


# --------------------------------------------------------------------------------------------------------------
# The schema.json read, stale markers, single-file coalescing
# --------------------------------------------------------------------------------------------------------------

SCHEMA_KEY = f"{A}/.vams-catalog/schema.json"


def test_a2_reads_schema_json_with_the_preflight_limit(world):
    _a2_world(world, _schema_json())
    assert _run(_a2())["statusCode"] == 200
    gets = [kwargs for name, kwargs in world.s3.calls if name == "get_object"]
    assert gets and gets[0]["Range"] == f"bytes=0-{pf.SCHEMA_READ_LIMIT - 1}"
    assert pf.SCHEMA_READ_LIMIT == models.MAX_SCHEMA_BYTES + 1


def test_a2_oversize_schema_json_is_invalid_not_loaded_in_full(world):
    _a2_world(world, b" " * (models.MAX_SCHEMA_BYTES * 4))
    body = _body(_run(_a2()))
    assert all(column["nullable"] is True and column["description"] == ""
               for table in body["tables"] if table["table"] == "events" for column in table["columns"])
    read = svc._live_schema_columns(world.s3, BUCKET, SCHEMA_KEY)
    assert read == {}


def test_a2_access_denied_on_schema_json_is_raised_and_logged_not_swallowed(world):
    _a2_world(world, _schema_json())
    world.s3.errors[SCHEMA_KEY] = "AccessDenied"
    spy = MagicMock()
    with patch.object(svc, "logger", spy):
        response = _run(_a2())
    assert response["statusCode"] == 500
    assert "AccessDenied" in str(spy.error.call_args_list)
    assert BUCKET not in response["body"]


def test_a2_a_missing_schema_json_still_falls_back(world):
    _a2_world(world, None)
    assert _run(_a2())["statusCode"] == 200


def test_a1_ignores_a_stale_marker_and_a2_a1_table_lists_are_documented_to_differ(world):
    world.asset()
    world.record(pendingReprocessRunId="old", pendingReprocessSince=STALE)
    assert _body(_run(_a1()))["catalogStatus"] == "ready"
    world.record(pendingReprocessRunId="old", pendingReprocessSince=LIVE)
    assert _body(_run(_a1()))["catalogStatus"] == "building"


def test_a3_replaces_a_stale_whole_asset_marker(world):
    world.asset()
    world.record(pendingReprocessRunId="old", pendingReprocessSince=STALE)
    response = _run(_a3())
    body = _body(response)
    assert body["status"] == "queued" and body["runId"] != "old"
    assert world.pending()["pendingReprocessRunId"] == body["runId"]
    assert world.pending()["pendingReprocessSince"] == NOW
    assert _body(_run(_a3()))["status"] == "alreadyQueued"


def test_a3_a_live_marker_just_inside_the_window_still_coalesces(world):
    world.asset()
    world.record(pendingReprocessRunId="old", pendingReprocessSince=LIVE)
    assert _body(_run(_a3())) == {"runId": "old", "status": "alreadyQueued"}
    world.sqs.send_message.assert_not_called()
    assert world.s3.calls == []  # coalesced before the pre-flight


def test_a3_a_conflict_or_a_missing_file_releases_the_claim(world):
    world.asset()
    world.record()
    world.s3.objects.update({"a1/.vams-catalog/schema.json": VALID_SCHEMA, "a1/.vams-catalog/notes.txt": b"x"})
    assert _run(_a3())["statusCode"] == 400
    assert "pendingReprocessRunId" not in world.pending()
    del world.s3.objects["a1/.vams-catalog/notes.txt"]
    assert _run(_a3({"relativeFileKey": "/absent.csv"}))["statusCode"] == 404
    assert _run(_a3({"relativeFileKey": "/x.csv"}))["statusCode"] == 200  # the 404 left no marker behind
    assert _body(_run(_a3()))["status"] == "queued"


def _file_marker(world, relative):
    return world.catalog.get_item(Key=svc._file_marker_key(D, A, relative)).get("Item", {})


def test_a3_single_file_requests_coalesce_per_file(world):
    world.asset()
    world.record()
    world.s3.objects.update({"a1/x.csv": b"1", "a1/y.csv": b"1"})
    first = _body(_run(_a3({"relativeFileKey": "/x.csv"})))
    assert first["status"] == "queued"
    assert _file_marker(world, "/x.csv")["pendingReprocessRunId"] == first["runId"]
    lists_before = world.s3.lists
    assert lists_before == 1  # the first request ran the pre-flight
    second = _body(_run(_a3({"relativeFileKey": "x.csv"})))  # another spelling of the same file
    assert second == {"runId": first["runId"], "status": "alreadyQueued"}
    assert world.sqs.send_message.call_count == 1
    assert world.s3.lists == lists_before  # no second pre-flight
    assert _body(_run(_a3({"relativeFileKey": "/y.csv"})))["status"] == "queued"  # another file is its own marker
    assert _body(_run(_a3()))["status"] == "queued"  # and the whole asset is another again


def test_a3_single_file_marker_goes_stale_and_is_replaced(world):
    world.asset()
    world.record()
    world.s3.objects["a1/x.csv"] = b"1"
    world.catalog.put_item(Item={**svc._file_marker_key(D, A, "/x.csv"), "pendingReprocessRunId": "old",
                                 "pendingReprocessSince": STALE})
    body = _body(_run(_a3({"relativeFileKey": "/x.csv"})))
    assert body["status"] == "queued" and body["runId"] != "old"
    assert int(_file_marker(world, "/x.csv")["expiresAt"]) > NOW_EPOCH  # the table TTL removes the record later


def test_a3_single_file_send_failure_releases_the_file_marker(world):
    world.asset()
    world.record()
    world.s3.objects["a1/x.csv"] = b"1"
    world.sqs.send_message.side_effect = _client_error("ServiceUnavailable", "SendMessage")
    assert _run(_a3({"relativeFileKey": "/x.csv"}))["statusCode"] == 500
    assert "pendingReprocessRunId" not in _file_marker(world, "/x.csv")
    world.sqs.send_message.side_effect = None
    assert _body(_run(_a3({"relativeFileKey": "/x.csv"})))["status"] == "queued"


def test_a3_single_file_needs_no_asset_record_for_its_marker(world):
    world.asset()
    world.s3.objects["a1/x.csv"] = b"1"
    assert _body(_run(_a3({"relativeFileKey": "/x.csv"})))["status"] == "queued"
    assert _body(_run(_a3({"relativeFileKey": "/x.csv"})))["status"] == "alreadyQueued"


@pytest.mark.parametrize("body", [None, {"relativeFileKey": "/x.csv"}])
def test_a3_concurrent_calls_queue_exactly_one_run(world, body):
    world.asset()
    world.record()
    world.s3.objects["a1/x.csv"] = b"1"
    barrier = threading.Barrier(6)
    # DynamoDB applies one conditional write to an item at a time; moto does not lock, so the test does.
    lock = threading.Lock()
    real_update = world.catalog.update_item

    def locked_update(**kwargs):
        with lock:
            return real_update(**kwargs)

    world.catalog.update_item = locked_update

    def call(_):
        barrier.wait()
        return _body(_run(_a3(body)))

    with ThreadPoolExecutor(max_workers=6) as pool:
        answers = list(pool.map(call, range(6)))
    assert sorted(a["status"] for a in answers) == ["alreadyQueued"] * 5 + ["queued"]
    assert world.sqs.send_message.call_count == 1
    assert len({a["runId"] for a in answers}) == 1


def test_the_marker_window_covers_the_launchers_redelivery(world):
    """960 s visibility x 5 receives plus 900 s: the numbers come from the launcher construct."""
    text = (Path(__file__).resolve().parents[5]
            / "infra/lib/nestedStacks/addon/assetDataCatalog/constructs/catalogLauncher-construct.ts").read_text()
    assert f"QUEUE_MAX_RECEIVE_COUNT = {st.LAUNCHER_MAX_RECEIVE_COUNT};" in text
    assert f"cdk.Duration.seconds({st.LAUNCHER_VISIBILITY_TIMEOUT_SECONDS})" in text
    assert st.REPROCESS_MARKER_TTL_SECONDS == 960 * 5 + 900


def test_a_stamped_launch_is_presumed_lost_only_after_every_receive():
    """The lost-launch bound covers the launcher's bounded slot wait plus every receive of its queue."""
    from backend.backend.handlers.addon.assetDataCatalog import catalogLaunch
    assert st.LAUNCH_MAX_LIFETIME_SECONDS == (
        catalogLaunch.MAX_SLOT_WAITS * 120 + st.LAUNCHER_VISIBILITY_TIMEOUT_SECONDS * st.LAUNCHER_MAX_RECEIVE_COUNT)


# --------------------------------------------------------------------------------------------------------------
# A refused request never writes a marker, so no concurrent caller is told a run is queued
# --------------------------------------------------------------------------------------------------------------

def _slow(world, delay=0.25):
    """Hold each S3 read for a moment so that concurrent callers overlap in the pre-flight and the HeadObject,
    which is where the earlier code held a claim that a refusal then released."""
    real_list, real_head = world.s3.list_objects_v2, world.s3.head_object

    def list_objects_v2(**kwargs):
        time.sleep(delay)
        return real_list(**kwargs)

    def head_object(**kwargs):
        time.sleep(delay)
        return real_head(**kwargs)

    world.s3.list_objects_v2, world.s3.head_object = list_objects_v2, head_object


def _concurrent(world, body, calls=8):
    barrier = threading.Barrier(calls)
    lock = threading.Lock()
    real_update = world.catalog.update_item

    def locked_update(**kwargs):
        with lock:  # DynamoDB applies one conditional write to an item at a time; moto does not lock
            return real_update(**kwargs)

    world.catalog.update_item = locked_update

    def call(_):
        barrier.wait()
        return _run(_a3(body))

    with ThreadPoolExecutor(max_workers=calls) as pool:
        return list(pool.map(call, range(calls)))


def _marker_records(world):
    items = world.catalog.scan()["Items"]
    return [item for item in items if item["recordKey"].startswith("REPROCESS#")]


def _assert_nothing_claimed(world):
    assert world.sqs.send_message.call_count == 0
    assert _marker_records(world) == []
    assert "pendingReprocessRunId" not in world.pending()
    assert _body(_run(_a1()))["catalogStatus"] == "ready"


def test_d1_concurrent_whole_asset_with_an_invalid_schema_json_is_all_refused(world):
    world.asset()
    world.record()
    world.s3.objects["a1/.vams-catalog/schema.json"] = b'{"schemaVersion": 2, "tables": []}'
    _slow(world)
    answers = _concurrent(world, None)
    assert [a["statusCode"] for a in answers] == [400] * 8
    assert all(_body(a)["code"] == "DATA_CATALOG_CATALOG_FOLDER_CONFLICT" for a in answers)
    _assert_nothing_claimed(world)


def test_d1_concurrent_single_file_with_a_folder_conflict_is_all_refused(world):
    world.asset()
    world.record()
    world.s3.objects.update({"a1/x.csv": b"1", "a1/.vams-catalog/schema.json": VALID_SCHEMA, "a1/.vams-catalog/notes.txt": b"x"})
    _slow(world)
    answers = _concurrent(world, {"relativeFileKey": "/x.csv"})
    assert [a["statusCode"] for a in answers] == [400] * 8
    _assert_nothing_claimed(world)


def test_d1_concurrent_single_missing_file_is_all_404(world):
    world.asset()
    world.record()
    _slow(world)
    answers = _concurrent(world, {"relativeFileKey": "/absent.csv"})
    assert [a["statusCode"] for a in answers] == [404] * 8
    assert all(_body(a) == {"message": "File not found"} for a in answers)
    _assert_nothing_claimed(world)


@pytest.mark.parametrize("body", [None, {"relativeFileKey": "/x.csv"}])
def test_d1_two_concurrent_valid_calls_send_exactly_once_even_with_slow_reads(world, body):
    world.asset()
    world.record()
    world.s3.objects["a1/x.csv"] = b"1"
    _slow(world)
    answers = _concurrent(world, body, calls=2)
    bodies = [_body(a) for a in answers]
    assert sorted(b["status"] for b in bodies) == ["alreadyQueued", "queued"]
    assert world.sqs.send_message.call_count == 1
    assert len({b["runId"] for b in bodies}) == 1


def test_d1_distinct_missing_file_names_write_no_marker_and_send_nothing(world):
    world.asset()
    world.record()
    for index in range(200):
        assert _run(_a3({"relativeFileKey": f"/missing-{index}.csv"}))["statusCode"] == 404
    assert _marker_records(world) == []
    world.sqs.send_message.assert_not_called()


def test_d1_a_live_marker_answers_from_one_read_without_the_preflight(world):
    world.asset()
    world.record()
    world.s3.objects["a1/x.csv"] = b"1"
    first = _body(_run(_a3({"relativeFileKey": "/x.csv"})))
    calls_before = len(world.s3.calls)
    again = _body(_run(_a3({"relativeFileKey": "/x.csv"})))
    assert again == {"runId": first["runId"], "status": "alreadyQueued"}
    assert len(world.s3.calls) == calls_before
    assert world.sqs.send_message.call_count == 1

def test_a1_lists_no_table_for_stored_rows_that_are_not_registered_in_glue(world):
    world.asset()
    world.record(tablesNotRegisteredAt="2026-12-01T10:00:00Z")
    world.table_row("file_index")
    world.table_row("events", source="inPlace")
    body = _body(_run(_a1()))
    assert body["tables"] == []


def test_a1_lists_the_tables_again_once_a_commit_followed(world):
    world.asset()
    world.record(tablesNotRegisteredAt="2026-12-01T10:00:00Z", lastCatalogCompletedAt="2026-12-01T11:00:00Z")
    world.table_row("file_index")
    assert _body(_run(_a1()))["tables"] == [{"table": "file_index", "source": "extract"}]


# --------------------------------------------------------------------------------------------------------------
# Logical tables on the database schema route (#3181, review Q1)
# --------------------------------------------------------------------------------------------------------------

IMU = [("relative_key", "string"), ("version_id", "string"), ("log_time_ns", "bigint"), ("ax", "double")]


def _holder(world, asset_id, name="imu", columns=IMU, source="extract", columns_hash="h1"):
    glue_name = f"a_{asset_id}_{name}"
    world.catalog.put_item(Item={**st.catalog_state_key(D, asset_id, f"TABLE#{name}"), "glueTableName": glue_name,
                                 "source": source, "columnsHash": columns_hash})
    world.glue.tables[glue_name] = glue_table(glue_name, columns)


def _logical(body):
    return {t["table"]: t for t in body["tables"] if t["table"] != "file_index"}


def test_a5_lists_logical_tables_with_readable_holder_counts(a5):
    for asset_id in ("a1", "a2", "a3"):
        _cataloged(a5, asset_id)
    _holder(a5, "a1")
    _holder(a5, "a2")
    _holder(a5, "a3", name="gps", columns=[("lat", "double")])
    body = _body(_run(_a5()))
    assert body["tables"][0]["table"] == "file_index" and "assetCount" not in body["tables"][0]
    logical = _logical(body)
    assert sorted(logical) == ["gps", "imu"]
    assert logical["imu"]["assetCount"] == 2 and logical["gps"]["assetCount"] == 1
    assert [c["name"] for c in logical["imu"]["columns"]] == ["relative_key", "version_id", "log_time_ns", "ax"]
    assert "logicalTablesTruncated" not in body and "assetCountTruncated" not in logical["imu"]


def test_a5_never_counts_or_lists_tables_of_assets_the_caller_may_not_read(a5):
    a5.classes["value"] = "PARTIAL"
    for asset_id in ("a1", "a2"):
        _cataloged(a5, asset_id)
    _holder(a5, "a1")
    _holder(a5, "a2", name="secret_topic")
    a5.enforcer.denied = {"a2"}
    logical = _logical(_body(_run(_a5())))
    assert list(logical) == ["imu"] and logical["imu"]["assetCount"] == 1


def test_a5_merges_columns_by_name_with_the_majority_type_and_widening(a5):
    for asset_id in ("a1", "a2", "a3", "a4"):
        _cataloged(a5, asset_id)
    _holder(a5, "a1", columns=IMU)
    _holder(a5, "a2", columns=IMU)
    _holder(a5, "a3", columns=IMU[:3] + [("ax", "float"), ("az", "double")], columns_hash="h2")
    _holder(a5, "a4", columns=IMU[:3] + [("ax", "string")], columns_hash="h3")
    imu = _logical(_body(_run(_a5())))["imu"]
    types = {c["name"]: c["type"] for c in imu["columns"]}
    assert imu["assetCount"] == 4
    assert types["ax"] == "double" and types["az"] == "double"
    assert all(c["nullable"] is True and c["description"] == "" for c in imu["columns"])


def test_a5_counts_in_place_holders_but_lists_only_tables_a_union_reads(a5):
    for asset_id in ("a1", "a2"):
        _cataloged(a5, asset_id)
    _holder(a5, "a1")
    _holder(a5, "a2", source="inPlace")
    _holder(a5, "a2", name="frames", source="inPlace", columns=[("x", "bigint")])
    logical = _logical(_body(_run(_a5())))
    assert list(logical) == ["imu"] and logical["imu"]["assetCount"] == 2


def test_a5_hides_the_columns_every_union_row_carries(a5):
    _cataloged(a5, "a1")
    _holder(a5, "a1", columns=IMU + [("asset_id", "string"), ("database_id", "string")])
    names = [c["name"] for c in _logical(_body(_run(_a5())))["imu"]["columns"]]
    assert "asset_id" not in names and "database_id" not in names


def test_a5_marks_counts_as_lower_bounds_when_the_readable_list_was_cut(a5, monkeypatch):
    monkeypatch.setenv("DATA_CATALOG_QUERY_MAX_ASSETS_PER_DATABASE_QUERY", "2")
    for asset_id in ("a1", "a2", "a3"):
        _cataloged(a5, asset_id)
        _holder(a5, asset_id)
    body = _body(_run(_a5()))
    assert body["logicalTablesTruncated"] is True
    imu = _logical(body)["imu"]
    assert imu["assetCount"] == 2 and imu["assetCountTruncated"] is True


def test_a5_a_lost_glue_table_is_not_listed(a5):
    _cataloged(a5, "a1")
    _holder(a5, "a1")
    a5.glue.tables.pop("a_a1_imu")
    assert _logical(_body(_run(_a5()))) == {}


def test_a5_a_table_row_read_failure_is_503_not_an_undercount(a5):
    _cataloged(a5, "a1")
    _holder(a5, "a1")
    with patch.object(svc, "_table_rows", side_effect=_client_error("ProvisionedThroughputExceededException")):
        assert _run(_a5())["statusCode"] == 503
