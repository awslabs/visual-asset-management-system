# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""What bucket sync forwards for one object change in a configured bucket and in a run-time registered
bucket, built by running bucket sync itself (#1735).

A configured bucket's change reaches bucket sync's queue as the S3 event notification inside the SNS
`Notification` of the bucket's topic; a run-time registered bucket's change as the bucket's Amazon
EventBridge event. `bucket_sync_messages` runs the static function (`ASSET_BUCKET_NAME` set) over the
first and the run-time function over the second, for the same object of the same registration, and
returns what each published: the file indexer topic messages and the orchestration-bus details
(`asset.file.uploaded`). Every consumer's parity test feeds both to the consumer's own handler, so the
run-time message is checked as bucket sync builds it, not as a test author imagines it.

`bucket_sync_world` is the stand-in set of the bucket sync tests: the S3 asset buckets table and the
sync ledger are moto tables built from the CDK definitions, every other collaborator a stub.
"""

import contextlib
import copy
import json
import os
from typing import Any, Dict, Iterator, List, Tuple
from unittest.mock import MagicMock

import boto3
from moto import mock_aws

from backend.tests.handlers.compliance import _cdkTables
from common import s3EventBridge as eb
from tests.handlers.indexing.test_sqsBucketSync_recreation_guard import _load

SORT = "bucketName:baseAssetsPrefix"
BUCKETS_TABLE = "test-s3-asset-buckets"
LEDGER_TABLE = "test-file-version-history"
QUEUE_ARN = "arn:aws:sqs:us-east-1:123456789012:runtimeBucketSyncCreated"

# One registration of one bucket at its root, holding asset a1 of database db1.
BUCKET = "parity-bucket"
PREFIX = "/"
REGISTRATION_ID = "parity-registration"
DATABASE_ID = "db1"
ASSET_ID = "a1"
# A key that needs encoding in an S3 event notification (a space, a plus sign, a non-ASCII letter).
KEY = "a1/red flower+1 \u00e9t\u00e9.glb"

CHANGES = ("created", "deleted")

_PATCHED = (
    "asset_bucket_name", "asset_bucket_prefix", "database_id", "dynamodb", "s3_asset_buckets_table",
    "asset_file_version_history_table", "validate_asset_id", "lookup_asset", "lookup_archived_asset",
    "restore_archived_asset", "get_or_create_database_for_bucket", "create_new_asset", "object_still_exists",
    "tag_version", "update_asset_type", "is_versioning_enabled", "delete_s3_object", "resolve_owner",
    "index_ready", "find_conflicts", "s3_client", "sqs_client", "sns_client", "file_indexer_sns_topic_arn",
    "events_client", "orchestration_bus_name", "orchestration_event_source_prefix", "rejected_queue_url",
    "is_object_permanently_deleted", "delete_file_metadata_on_s3_delete", "created_queue_url",
)


class _Tables:
    """`dynamodb` for bucket sync: the moto buckets table and ledger by name, a stand-in for any other."""

    def __init__(self, resource):
        self.resource = resource
        self.other = MagicMock()

    def Table(self, name):
        if name in (BUCKETS_TABLE, LEDGER_TABLE):
            return self.resource.Table(name)
        return self.other.Table(name)


@contextlib.contextmanager
def bucket_sync_world() -> Iterator[Tuple[Any, Any, Any]]:
    """(bucket sync module, buckets table, ledger table) with run-time registration on and the run-time
    path selected (`asset_bucket_name` None); everything is restored on exit."""
    m = _load()
    saved = {name: getattr(m, name) for name in _PATCHED if hasattr(m, name)}
    saved_switch = os.environ.get("RUNTIME_BUCKET_REGISTRATION_ENABLED")
    m.s3_buckets_cache.clear()
    m.database_cache.clear()
    m._queue_urls.clear()
    try:
        with mock_aws():
            resource = boto3.resource("dynamodb", region_name="us-east-1")
            tables = _cdkTables.storage_tables()
            resource.create_table(**tables["dynamoTables/s3AssetBucketsStorage"].create_table_kwargs(BUCKETS_TABLE))
            resource.create_table(**tables["dynamoTables/assetFileVersionHistoryStorage"].create_table_kwargs(
                LEDGER_TABLE))
            m.dynamodb = _Tables(resource)
            m.s3_asset_buckets_table = BUCKETS_TABLE
            m.asset_file_version_history_table = resource.Table(LEDGER_TABLE)
            m.asset_bucket_name = None
            m.asset_bucket_prefix = None
            m.database_id = None
            m.validate_asset_id = MagicMock(return_value=True)
            m.lookup_asset = MagicMock(side_effect=lambda bucket_id, asset_id: {
                "databaseId": DATABASE_ID, "assetId": asset_id, "bucketId": bucket_id, "assetType": ".glb"})
            m.lookup_archived_asset = MagicMock(return_value=None)
            m.restore_archived_asset = MagicMock(return_value=DATABASE_ID)
            m.get_or_create_database_for_bucket = MagicMock(return_value=DATABASE_ID)
            m.create_new_asset = MagicMock(return_value=ASSET_ID)
            m.object_still_exists = MagicMock(return_value=True)
            m.tag_version = MagicMock(return_value=None)
            m.update_asset_type = MagicMock(return_value=True)
            m.is_versioning_enabled = MagicMock(return_value=True)
            m.delete_s3_object = MagicMock(return_value=True)
            m.resolve_owner = MagicMock(return_value=None)
            m.index_ready = MagicMock(return_value=False)
            m.find_conflicts = MagicMock(return_value=[])
            m.s3_client = MagicMock()
            m.s3_client.head_object.side_effect = lambda **kw: {
                "VersionId": kw.get("VersionId", "v-current"), "Metadata": {}, "LastModified": None,
                "ETag": '"etag-1"', "ContentLength": 12}
            m.s3_client.list_objects_v2.return_value = {"Contents": []}
            m.sqs_client = MagicMock()
            m.sns_client = MagicMock()
            m.sns_client.publish.return_value = {"MessageId": "sns-1"}
            m.file_indexer_sns_topic_arn = "arn:aws:sns:us-east-1:123456789012:file-indexer"
            m.events_client = MagicMock()
            m.events_client.put_events.return_value = {"Entries": [{"EventId": "e1"}]}
            m.orchestration_bus_name = "bus"
            m.orchestration_event_source_prefix = "vams"
            m.rejected_queue_url = ""
            m.is_object_permanently_deleted = MagicMock(return_value=False)
            m.delete_file_metadata_on_s3_delete = MagicMock()
            m.created_queue_url = "https://sqs.us-east-1.amazonaws.com/123456789012/runtimeBucketSyncCreated"
            os.environ["RUNTIME_BUCKET_REGISTRATION_ENABLED"] = "true"
            yield m, resource.Table(BUCKETS_TABLE), resource.Table(LEDGER_TABLE)
    finally:
        if saved_switch is None:
            os.environ.pop("RUNTIME_BUCKET_REGISTRATION_ENABLED", None)
        else:
            os.environ["RUNTIME_BUCKET_REGISTRATION_ENABLED"] = saved_switch
        for name, value in saved.items():
            setattr(m, name, value)
        m.s3_buckets_cache.clear()


def _row(source: str) -> Dict[str, Any]:
    row = {"bucketId": REGISTRATION_ID, SORT: f"{BUCKET}:{PREFIX}", "bucketName": BUCKET,
           "baseAssetsPrefix": PREFIX, "isVersioningEnabled": True}
    if source == "runtime":
        row.update(source="runtime", status="active", bucketRegion="us-east-1",
                   defaultSyncDatabaseId=DATABASE_ID)
    return row


def eventbridge_event(change: str) -> Dict[str, Any]:
    """The bucket's EventBridge event of the change (`Object Created` by PutObject, or `Object Deleted`
    that created a delete marker)."""
    if change == "created":
        return {"version": "0", "id": "e-v1", "detail-type": "Object Created", "source": "aws.s3",
                "account": "123456789012", "time": "2026-12-25T10:00:00Z", "region": "us-east-1",
                "resources": [f"arn:aws:s3:::{BUCKET}"],
                "detail": {"version": "0", "bucket": {"name": BUCKET},
                           "object": {"key": KEY, "size": 12, "etag": "etag-1", "version-id": "v1",
                                      "sequencer": "0055AED6DCD90281E5"},
                           "request-id": "R1", "requester": "123456789012", "reason": "PutObject"}}
    return {"version": "0", "id": "d-dm1", "detail-type": "Object Deleted", "source": "aws.s3",
            "account": "123456789012", "time": "2026-12-25T10:05:00Z", "region": "us-east-1",
            "resources": [f"arn:aws:s3:::{BUCKET}"],
            "detail": {"version": "0", "bucket": {"name": BUCKET},
                       "object": {"key": KEY, "version-id": "dm1", "sequencer": "0055AED6DCD90281E6"},
                       "request-id": "R2", "requester": "123456789012", "reason": "DeleteObject",
                       "deletion-type": "Delete Marker Created"}}


def s3_notification_record(change: str) -> Dict[str, Any]:
    """The S3 event notification record Amazon S3 sends a configured bucket's topic for the same change:
    the record bucket sync builds from the EventBridge event, without the field that marks that origin."""
    record = eb.s3_record_from_eventbridge(eventbridge_event(change))
    record.pop(eb.RECORD_ORIGIN_FIELD)
    return record


def _sqs_record(body: Dict[str, Any]) -> Dict[str, Any]:
    return {"messageId": "bucket-sync-1", "receiptHandle": "rh-1", "eventSource": "aws:sqs",
            "eventSourceARN": QUEUE_ARN, "attributes": {"ApproximateReceiveCount": "1"},
            "body": json.dumps(body)}


def configured_delivery(change: str) -> Dict[str, Any]:
    """The SQS record a configured bucket's change reaches bucket sync in: S3 -> SNS -> SQS."""
    return _sqs_record({"Type": "Notification", "Message": json.dumps({"Records": [s3_notification_record(change)]})})


def runtime_delivery(change: str) -> Dict[str, Any]:
    """The SQS record a run-time registered bucket's change reaches bucket sync in: EventBridge -> SQS."""
    return _sqs_record(eventbridge_event(change))


def _run(path: str, change: str) -> Dict[str, List[str]]:
    with bucket_sync_world() as (m, buckets, _):
        buckets.put_item(Item=copy.deepcopy(_row("runtime" if path == "runtime" else "static")))
        if path == "configured":
            m.asset_bucket_name, m.asset_bucket_prefix, m.database_id = BUCKET, PREFIX, DATABASE_ID
            delivery = configured_delivery(change)
        else:
            delivery = runtime_delivery(change)
        handler = m.lambda_handler_created if change == "created" else m.lambda_handler_deleted
        response = handler({"Records": [delivery]}, MagicMock())
        assert response["batchItemFailures"] == [], (path, change, response)
        return {
            "file_indexer": [c.kwargs["Message"] for c in m.sns_client.publish.call_args_list],
            "bus": [c.kwargs["Entries"][0]["Detail"] for c in m.events_client.put_events.call_args_list],
        }


_messages: Dict[str, Dict[str, Dict[str, List[str]]]] = {}


def bucket_sync_messages(change: str) -> Dict[str, Dict[str, List[str]]]:
    """For one change ("created" or "deleted"): {"configured": ..., "runtime": ...}, each
    {"file_indexer": [the Message of each file indexer topic publish], "bus": [the Detail of each
    asset.file.uploaded entry]}, as bucket sync published them (JSON text). Built once per process.

    Call it from a test or a function-scoped fixture: the backend conftest registers the shared modules
    bucket sync imports for each test (`setup_mock_imports`), so a module-scoped fixture runs too early."""
    if change not in _messages:
        _messages[change] = {"configured": _run("configured", change), "runtime": _run("runtime", change)}
    return copy.deepcopy(_messages[change])


def from_topic(message: str, message_id: str = "m-1") -> Dict[str, Any]:
    """The SQS record a consumer's queue receives for a file indexer topic message: SNS -> SQS."""
    return {"messageId": message_id, "receiptHandle": f"rh-{message_id}", "eventSource": "aws:sqs",
            "body": json.dumps({"Type": "Notification", "Message": message})}


def from_bus(detail: str, message_id: str = "m-1", source: str = "vams.trigger.fileUpload") -> Dict[str, Any]:
    """The SQS record the workflow trigger buffer receives for an asset.file.uploaded entry: EventBridge -> SQS."""
    return {"messageId": message_id, "receiptHandle": f"rh-{message_id}", "eventSource": "aws:sqs",
            "body": json.dumps({"version": "0", "id": "bus-1", "detail-type": "asset.file.uploaded",
                                "source": source, "account": "123456789012", "time": "2026-12-25T10:00:00Z",
                                "region": "us-east-1", "resources": [], "detail": json.loads(detail)})}


def without_origin(value: Any) -> Any:
    """`value` (a record a consumer was handed, or a whole message with its nested JSON text parsed) with
    the field that marks an EventBridge origin removed at every level, so a run-time record compares equal
    to the configured one it must be."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return value
        return without_origin(parsed) if isinstance(parsed, (dict, list)) else value
    if isinstance(value, dict):
        return {k: without_origin(v) for k, v in value.items() if k != eb.RECORD_ORIGIN_FIELD}
    if isinstance(value, (list, tuple)):
        return type(value)(without_origin(v) for v in value)
    return value


# A nested SQS body no consumer can read, with a value and an object key that must never be logged.
UNREADABLE_VALUE = "user-data-7f2a-value"
UNREADABLE_KEY = "secret folder/private-file-7f2a.glb"


def unreadable_message() -> str:
    """A file indexer topic message whose one nested SQS body is not an event: a JSON object of unknown
    fields carrying a value and an object key."""
    body = {"unexpectedField": UNREADABLE_VALUE, "objectKey": UNREADABLE_KEY}
    return json.dumps({"Records": [{"eventSource": "aws:sqs", "body": json.dumps(body)}],
                       "ASSET_BUCKET_NAME": BUCKET, "ASSET_BUCKET_PREFIX": PREFIX,
                       "ASSET_BUCKET_ID": REGISTRATION_ID})


def unreadable_counts(output: str, consumer: str) -> List[int]:
    """The UnreadableIndexerMessages datapoints a consumer wrote to stdout (embedded-metric lines)."""
    counts = []
    for line in output.splitlines():
        if line.startswith("{") and '"UnreadableIndexerMessages"' in line:
            data = json.loads(line)
            if data.get("Consumer") == consumer:
                counts.append(data["UnreadableIndexerMessages"])
    return counts
