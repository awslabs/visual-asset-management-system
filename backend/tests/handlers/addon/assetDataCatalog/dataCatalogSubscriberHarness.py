# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Helpers the Asset Data Catalog subscriber tests share (Tasks 41 to 45). Not a test module.

``install_world`` (called by the ``data_catalog_env`` fixture of ``conftest.py``, under ``moto.mock_aws``) builds
two versioned buckets, the bucket-registration, asset and catalog-state tables and the launcher queue, and points
the handler and router at them. The helpers read ``ENV``, which the fixture rebinds per test: read it as
``h.ENV``.
"""

import importlib
import json
import sys
import urllib.parse
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import boto3

PACKAGE = "backend.backend.handlers.addon.assetDataCatalog"
ENV: Optional["DataCatalogEnv"] = None

BUCKET = "vams-assets"
OTHER_BUCKET = "vams-other"
UPLOAD_ID_STAMP = "upload"


@dataclass
class DataCatalogEnv:
    s3: Any
    sqs: Any
    asset_table: Any
    bucket_table: Any
    state_table: Any
    launcher_queue_url: str
    clock: Any
    index_ready: bool
    sent: List[dict] = field(default_factory=list)


def _mod(name):
    return importlib.import_module(f"{PACKAGE}.{name}")


def _al():
    return sys.modules["common.assetLocations"]


def _fa():
    return sys.modules["common.fileAttribution"]


def _create_tables(region: str):
    ddb = boto3.resource("dynamodb", region_name=region)

    def gsi(name, hash_key, range_key=None):
        schema = [{"AttributeName": hash_key, "KeyType": "HASH"}]
        if range_key:
            schema.append({"AttributeName": range_key, "KeyType": "RANGE"})
        return {"IndexName": name, "KeySchema": schema, "Projection": {"ProjectionType": "ALL"}}

    assets = ddb.create_table(
        TableName="t-assets", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"},
                   {"AttributeName": "assetId", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in
                              ("databaseId", "assetId", "bucketId", "locationBucket", "locationKey")],
        GlobalSecondaryIndexes=[gsi("BucketIdGSI", "bucketId", "assetId"), gsi("assetIdGSI", "assetId"),
                                gsi("AssetLocationGSI", "locationBucket", "locationKey")])
    buckets = ddb.create_table(
        TableName="t-buckets", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "bucketId", "KeyType": "HASH"},
                   {"AttributeName": "bucketName:baseAssetsPrefix", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in
                              ("bucketId", "bucketName:baseAssetsPrefix", "bucketName")],
        GlobalSecondaryIndexes=[gsi("bucketNameGSI", "bucketName")])
    state = ddb.create_table(
        TableName="t-catalog-state", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "databaseId:assetId", "KeyType": "HASH"},
                   {"AttributeName": "recordKey", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in
                              ("databaseId:assetId", "recordKey", "catalogedDatabaseId", "assetId",
                               "allListPartition", "dateModified", "deregisteredListPartition")],
        GlobalSecondaryIndexes=[gsi("CatalogedAssetsByDatabaseGSI", "catalogedDatabaseId", "assetId"),
                                gsi("CatalogedAssetsGSI", "allListPartition", "dateModified"),
                                gsi("DeregisteredAssetsGSI", "deregisteredListPartition", "dateModified")])
    return assets, buckets, state


def install_world(monkeypatch, clock, file_sync, routing, s3, region) -> None:
    """The moto world of one test (see the module docstring)."""
    global ENV
    for bucket in (BUCKET, OTHER_BUCKET):
        s3.create_bucket(Bucket=bucket)
        s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
    assets, buckets, state = _create_tables(region)
    for bucket_id, bucket in (("b1", BUCKET), ("b2", OTHER_BUCKET)):
        buckets.put_item(Item={"bucketId": bucket_id, "bucketName": bucket, "baseAssetsPrefix": "/",
                               "bucketName:baseAssetsPrefix": f"{bucket}:/"})
    sqs = boto3.client("sqs", region_name=region)
    queue_url = sqs.create_queue(QueueName="launcher")["QueueUrl"]
    monkeypatch.setenv("ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL", queue_url)
    monkeypatch.setenv("ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME", "assetDataCatalogPrune")
    ENV = DataCatalogEnv(s3, sqs, assets, buckets, state, queue_url, clock, True)

    def ready(_table_name, *args, **kwargs):
        return ENV.index_ready

    monkeypatch.setattr(_fa(), "index_ready", ready)
    monkeypatch.setattr(_al(), "index_ready", ready)
    s3_module = sys.modules[routing.bucket_region_for_name.__module__]
    for name, empty in (("_buckets_table", None), ("_bucket_regions_by_name", {}), ("_bucket_regions_misses", {}),
                        ("_bucket_accelerated_by_name", {}), ("_logged_at", {})):
        if hasattr(s3_module, name):  # the shipped module has all five; the test double only some
            monkeypatch.setattr(s3_module, name, empty)
    monkeypatch.setattr(file_sync, "s3_client", s3)
    monkeypatch.setattr(file_sync, "sqs_client", sqs)
    monkeypatch.setattr(file_sync, "asset_table", assets)
    monkeypatch.setattr(file_sync, "bucket_table", buckets)
    monkeypatch.setattr(file_sync, "state_table", state)
    monkeypatch.setattr(file_sync, "lambda_client", boto3.client("lambda", region_name=region))
    seed_data_catalog_asset()


# --------------------------------------------------------------------------------------------------------------
# Stamps and bindings
# --------------------------------------------------------------------------------------------------------------

def stamp(change_source: Optional[str], workflow_id: str = "", database_id: str = "db1",
          asset_id: str = "a1") -> Dict[str, str]:
    metadata = {"databaseid": database_id, "assetid": asset_id}
    if change_source is not None:
        metadata["vams-changesource"] = change_source
    if workflow_id:
        metadata["vams-changeworkflowid"] = workflow_id
    return metadata


UPLOAD_STAMP = stamp("upload")


def binding(database_id="db1", asset_id="a1", bucket_id="b1", resolved_by="locationIndex") -> Dict[str, str]:
    return {"databaseId": database_id, "assetId": asset_id, "bucketId": bucket_id, "relativePath": "/x",
            "resolvedBy": resolved_by}


def set_index_ready(ready: bool) -> None:
    ENV.index_ready = ready


# --------------------------------------------------------------------------------------------------------------
# Seeding
# --------------------------------------------------------------------------------------------------------------

def _clear_location_caches() -> None:
    al = _al()
    al.clear_location_cache()
    al.clear_nested_locations_cache()


def seed_registration(bucket_id, bucket_name=BUCKET, base_prefix="/", **attributes) -> dict:
    item = {"bucketId": bucket_id, "bucketName": bucket_name, "baseAssetsPrefix": base_prefix,
            "bucketName:baseAssetsPrefix": f"{bucket_name}:{base_prefix}"}
    item.update(attributes)
    ENV.bucket_table.put_item(Item=item)
    _fa().clear_registration_cache()
    return item


def seed_data_catalog_asset(db="db1", asset="a1", capabilities=("dataCatalogued",), state="enabled", generation=4,
                            schema_hash="h1", bucket_id="b1", bucket_name=BUCKET, root_key=None, indexed=True,
                            **record) -> None:
    keys = _mod("dataCatalogKeys")
    st = _mod("dataCatalogState")
    root = root_key or f"{asset}/"
    row = {"databaseId": db, "assetId": asset, "bucketId": bucket_id, "assetLocation": {"Key": root},
           "assetCapabilities": list(capabilities)}
    if indexed:
        row.update(_al().location_attributes(bucket_name, root))
    ENV.asset_table.put_item(Item=row)
    key = st.catalog_state_key(db, asset, st.ASSET_RECORD_KEY)
    if state is None:
        ENV.state_table.delete_item(Key=key)
    else:
        item = {**key, "databaseId": db, "assetId": asset, "state": state, "generation": generation,
                "schemaHash": schema_hash, "dbKey": keys.db_key(db), "assetKey": keys.asset_key(db, asset),
                "dateModified": _mod("dataCatalogLaunches").utc_iso(ENV.clock.now)}
        if state in (st.STATE_ENABLING, st.STATE_ENABLED):
            item.update({"catalogedDatabaseId": db, "allListPartition": st.CATALOG_LIST_PARTITION})
        item.update(record)
        ENV.state_table.put_item(Item=item)
    _clear_location_caches()


def archive_asset_row(db, asset) -> None:
    live = ENV.asset_table.get_item(Key={"databaseId": db, "assetId": asset}, ConsistentRead=True)["Item"]
    ENV.asset_table.put_item(Item={**live, "databaseId": f"{db}#deleted", "status": "archived"})
    ENV.asset_table.delete_item(Key={"databaseId": db, "assetId": asset})
    _clear_location_caches()


def delete_asset_rows(db, asset) -> None:
    for database in (db, f"{db}#deleted"):
        ENV.asset_table.delete_item(Key={"databaseId": database, "assetId": asset})
    _clear_location_caches()


def seed_table_record(table, run_key, source="extract", db="db1", asset="a1") -> str:
    """The ``TABLE#{table}`` row. ``location`` is relative to the asset root, as the commit step stores it.
    Returns the folder's key prefix in the bucket."""
    st = _mod("dataCatalogState")
    relative = f"catalog/tables/{table}/{run_key}/" if run_key else f"catalog/tables/{table}/"
    ENV.state_table.put_item(Item={**st.catalog_state_key(db, asset, st.table_record_key(table)),
                                   "glueTableName": f"g_{table}", "source": source, "location": relative})
    return f"{asset}/{relative}"


def seed_file_record(relative_file_key, version_id, table_names=("t",), state="current", hints=None, db="db1",
                     asset="a1") -> None:
    keys = _mod("dataCatalogKeys")
    st = _mod("dataCatalogState")
    item = {**st.catalog_state_key(db, asset, keys.file_record_key(relative_file_key, version_id)),
            "relativeFileKey": relative_file_key, "versionId": version_id, "sourceKey": keys.source_key(
                relative_file_key), "tableNames": list(table_names), "state": state}
    item.update(hints or {})
    ENV.state_table.put_item(Item=item)


# --------------------------------------------------------------------------------------------------------------
# S3
# --------------------------------------------------------------------------------------------------------------

def put_object(key, body: bytes, metadata: Dict[str, str], bucket=BUCKET) -> str:
    return ENV.s3.put_object(Bucket=bucket, Key=key, Body=body, Metadata=metadata)["VersionId"]


def archive_object(key, bucket=BUCKET) -> str:
    return ENV.s3.delete_object(Bucket=bucket, Key=key)["VersionId"]


def restore_object(key, marker_version_id, bucket=BUCKET) -> None:
    ENV.s3.delete_object(Bucket=bucket, Key=key, VersionId=marker_version_id)


def delete_object_version(key, version_id, bucket=BUCKET) -> None:
    ENV.s3.delete_object(Bucket=bucket, Key=key, VersionId=version_id)


# --------------------------------------------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------------------------------------------

def s3_event(event_name, key, version_id, event_time="2026-11-07T10:00:00.000Z", bucket=BUCKET, binding=None,
             bucket_id=None) -> dict:
    record = {"eventSource": "aws:s3", "eventName": event_name, "eventTime": event_time,
              "s3": {"bucket": {"name": bucket},
                     "object": {"key": urllib.parse.quote_plus(key, safe="/"), "versionId": version_id}}}
    if binding is not None:
        record["vamsBinding"] = binding
    if bucket_id is not None:
        record["ASSET_BUCKET_ID"] = bucket_id
    return record


def route(record, **ctx_overrides):
    routing = _mod("dataCatalogFileRouting")
    fields = {"s3_client": ENV.s3, "asset_table": ENV.asset_table, "bucket_table": ENV.bucket_table,
              "state_table": ENV.state_table}
    fields.update(ctx_overrides)
    return routing.route_s3(record, routing.RouteContext(**fields))


_SENT_TIMESTAMPS = iter(range(1794045600000, 1794045600000 + 10**6))


def _sqs_message(index: int, body: str, sent_timestamp: str) -> dict:
    return {"messageId": f"m{index}", "eventSource": "aws:sqs", "body": body,
            "attributes": {"SentTimestamp": sent_timestamp}}


def file_sync_event(s3_records, records_per_message=1, extra_messages=()) -> dict:
    """One SQS event as ``invoke_file_sync`` builds it. Every call gives its messages new ``SentTimestamp`` values,
    as separate sends; deliver the same event dict twice to model a redelivery."""
    messages = []
    for start in range(0, len(s3_records), records_per_message):
        chunk = s3_records[start:start + records_per_message]
        notification = {"Type": "Notification", "Message": json.dumps({"Records": chunk})}
        messages.append(_sqs_message(len(messages), json.dumps(notification), str(next(_SENT_TIMESTAMPS))))
    for body in extra_messages:
        messages.append(_sqs_message(len(messages), body, str(next(_SENT_TIMESTAMPS))))
    return {"Records": messages}


def deliver(event: dict) -> dict:
    file_sync = _mod("assetDataCatalogFileSync")
    context = SimpleNamespace(function_name="assetDataCatalogFileSync", aws_request_id="r1",
                              get_remaining_time_in_millis=lambda: 900000)
    return file_sync.lambda_handler(event, context)


def invoke_file_sync(s3_records, records_per_message=1, extra_messages=()) -> dict:
    return deliver(file_sync_event(s3_records, records_per_message, extra_messages))


def stream_message(event_name, table_name, keys) -> str:
    record = {"eventSource": "aws:dynamodb", "eventName": event_name,
              "eventSourceARN": f"arn:aws:dynamodb:us-east-1:123456789012:table/{table_name}/stream/2026",
              "dynamodb": {"Keys": {name: {"S": value} for name, value in keys.items()}}}
    return json.dumps({"Type": "Notification", "Message": json.dumps(record)})


def launch_ctx(now=None):
    launches = _mod("dataCatalogLaunches")
    return launches.LaunchContext(ENV.sqs, ENV.launcher_queue_url, ENV.state_table,
                                  ENV.clock.now if now is None else now, set())


def sent_messages() -> List[dict]:
    """Every launch message sent so far in this test: receives and deletes what is on the queue now, appends
    the parsed bodies, and returns the whole list."""
    while True:
        response = ENV.sqs.receive_message(QueueUrl=ENV.launcher_queue_url, MaxNumberOfMessages=10,
                                           WaitTimeSeconds=0, VisibilityTimeout=60)
        batch = response.get("Messages") or []
        if not batch:
            return list(ENV.sent)
        for message in batch:
            ENV.sent.append(json.loads(message["Body"]))
            ENV.sqs.delete_message(QueueUrl=ENV.launcher_queue_url, ReceiptHandle=message["ReceiptHandle"])


def asset_record(db="db1", asset="a1") -> dict:
    st = _mod("dataCatalogState")
    return st.get_asset_record(ENV.state_table, db, asset)
