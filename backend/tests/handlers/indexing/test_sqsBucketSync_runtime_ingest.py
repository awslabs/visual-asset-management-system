# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bucket sync on the run-time ingest path and between the two paths (#1735).

- The run-time function (no ASSET_BUCKET_NAME) reads the EventBridge events of the run-time queues, finds
  the registration of each record from its bucket name and key, and processes only run-time rows that are
  active. Every other record (pending, disabled, deleted, retired, a configuration row, no row, an event it
  cannot read) is dropped and counted, never forwarded. Each message it forwards carries the stamp of the
  record's own registration.
- A validation probe key is recorded on its row under `validation` and never forwarded.
- The static function (ASSET_BUCKET_NAME set) drops the records of a run-time row of its pair when run-time
  registration is on, and works as before when it is off.
- The sync ledger row names the path that wrote it, so one object version that arrives on both paths while a
  registration is adopted is processed once, and a redelivery on the same path still goes through.
- The delete handler and the folder import resolve the registration the same way.

The S3 asset buckets table and the sync ledger are moto tables built from the CDK definitions; the rest of
bucket sync's collaborators are the stand-ins the other bucket sync tests use.
"""

import copy
import json
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from backend.tests.handlers.compliance import _cdkTables
from common import s3EventBridge as eb
from tests.handlers.indexing.test_sqsBucketSync_recreation_guard import _load

SORT = "bucketName:baseAssetsPrefix"
BUCKETS_TABLE = "test-s3-asset-buckets"
LEDGER_TABLE = "test-file-version-history"
QUEUE_ARN = "arn:aws:sqs:us-east-1:123456789012:runtimeBucketSyncCreated"
RUN_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
OTHER_RUN_ID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"

_PATCHED = (
    "asset_bucket_name", "asset_bucket_prefix", "database_id", "dynamodb", "s3_asset_buckets_table",
    "asset_file_version_history_table", "validate_asset_id", "lookup_asset", "lookup_archived_asset",
    "restore_archived_asset", "get_or_create_database_for_bucket", "create_new_asset", "object_still_exists",
    "tag_version", "update_asset_type", "is_versioning_enabled", "delete_s3_object", "resolve_owner",
    "index_ready", "find_conflicts", "s3_client", "sqs_client", "sns_client", "file_indexer_sns_topic_arn",
    "events_client", "orchestration_bus_name", "orchestration_event_source_prefix", "rejected_queue_url",
    "is_object_permanently_deleted", "delete_file_metadata_on_s3_delete", "created_queue_url",
)


def _row(bucket_id, bucket_name, prefix, **extra):
    return {"bucketId": bucket_id, SORT: f"{bucket_name}:{prefix}", "bucketName": bucket_name,
            "baseAssetsPrefix": prefix, "isVersioningEnabled": True, **extra}


def _runtime(bucket_id, bucket_name, prefix, status="active", **extra):
    return _row(bucket_id, bucket_name, prefix, source="runtime", status=status, bucketRegion="us-east-1",
                defaultSyncDatabaseId="db1", **extra)


ACTIVE = _runtime("rt-active", "rt-bucket", "assets/")
ACTIVE_ROOT = _runtime("rt-root", "rt-root-bucket", "/")
PENDING = _runtime("rt-pending", "rt-pending-bucket", "assets/", status="pending",
                   validation={"runId": RUN_ID, "state": "running", "checks": []})
DISABLED = _runtime("rt-disabled", "rt-disabled-bucket", "/", status="disabled")
DELETED = _runtime("rt-deleted", "rt-deleted-bucket", "/", status="disabled", retired=True)
RETIRED_STATIC = _row("st-retired", "st-retired-bucket", "/", retired=True)
STATIC = _row("st-active", "st-bucket", "/")


class _Tables:
    """`dynamodb` for bucket sync: the moto buckets table and ledger by name, a stand-in for any other."""

    def __init__(self, resource):
        self.resource = resource
        self.other = MagicMock()

    def Table(self, name):
        if name in (BUCKETS_TABLE, LEDGER_TABLE):
            return self.resource.Table(name)
        return self.other.Table(name)


@pytest.fixture
def world(monkeypatch):
    m = _load()
    saved = {name: getattr(m, name) for name in _PATCHED if hasattr(m, name)}
    m.s3_buckets_cache.clear()
    m.database_cache.clear()
    m._queue_urls.clear()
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
            "databaseId": "db1", "assetId": asset_id, "bucketId": bucket_id, "assetType": ".glb"})
        m.lookup_archived_asset = MagicMock(return_value=None)
        m.restore_archived_asset = MagicMock(return_value="db1")
        m.get_or_create_database_for_bucket = MagicMock(return_value="db1")
        m.create_new_asset = MagicMock(return_value="a1")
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
        monkeypatch.setenv("RUNTIME_BUCKET_REGISTRATION_ENABLED", "true")
        yield m, resource.Table(BUCKETS_TABLE), resource.Table(LEDGER_TABLE)
    for name, value in saved.items():
        setattr(m, name, value)
    m.s3_buckets_cache.clear()


def _put(table, *rows):
    for row in rows:
        table.put_item(Item=copy.deepcopy(row))


def _created(bucket, key, version="v1", reason="PutObject"):
    return {"version": "0", "id": "e-" + version, "detail-type": "Object Created", "source": "aws.s3",
            "account": "123456789012", "time": "2026-12-22T10:00:00Z", "region": "us-east-1",
            "resources": [f"arn:aws:s3:::{bucket}"],
            "detail": {"version": "0", "bucket": {"name": bucket},
                       "object": {"key": key, "size": 12, "etag": "etag-1", "version-id": version,
                                  "sequencer": "0055AED6DCD90281E5"},
                       "request-id": "R1", "requester": "123456789012", "reason": reason}}


def _deleted(bucket, key, version="dm1", deletion_type="Delete Marker Created"):
    return {"version": "0", "id": "d-" + version, "detail-type": "Object Deleted", "source": "aws.s3",
            "account": "123456789012", "time": "2026-12-22T10:05:00Z", "region": "us-east-1",
            "resources": [f"arn:aws:s3:::{bucket}"],
            "detail": {"version": "0", "bucket": {"name": bucket},
                       "object": {"key": key, "version-id": version, "sequencer": "0055AED6DCD90281E6"},
                       "request-id": "R2", "requester": "123456789012", "reason": "DeleteObject",
                       "deletion-type": deletion_type}}


def _sqs(message_id, body, receive_count=1):
    return {"messageId": message_id, "receiptHandle": f"rh-{message_id}", "eventSource": "aws:sqs",
            "eventSourceARN": QUEUE_ARN, "attributes": {"ApproximateReceiveCount": str(receive_count)},
            "body": json.dumps(body)}


def _static_sqs(message_id, bucket, key, version="v1"):
    """The static path's delivery: an S3 notification through SNS, then SQS."""
    record = {"eventVersion": "2.1", "eventSource": "aws:s3", "eventName": "ObjectCreated:Put",
              "eventTime": "2026-12-22T10:00:00Z",
              "s3": {"bucket": {"name": bucket}, "object": {"key": key, "size": 12, "versionId": version}}}
    return {"messageId": message_id, "receiptHandle": f"rh-{message_id}", "eventSource": "aws:sqs",
            "eventSourceARN": QUEUE_ARN, "attributes": {"ApproximateReceiveCount": "1"},
            "body": json.dumps({"Type": "Notification", "Message": json.dumps({"Records": [record]})})}


def _published(m):
    """(message stamp, S3 records) of each file indexer publish."""
    out = []
    for call in m.sns_client.publish.call_args_list:
        message = json.loads(call.kwargs["Message"])
        records = []
        for sqs_record in message["Records"]:
            body = json.loads(sqs_record["body"])
            if "Message" in body:
                body = json.loads(body["Message"])
            records.extend(body["Records"])
        stamp = {k: message.get(k) for k in ("ASSET_BUCKET_NAME", "ASSET_BUCKET_PREFIX", "ASSET_BUCKET_ID")}
        out.append((stamp, records))
    return out


def _bus_stamps(m):
    return [{k: json.loads(c.kwargs["Entries"][0]["Detail"]).get(k)
             for k in ("ASSET_BUCKET_NAME", "ASSET_BUCKET_PREFIX", "ASSET_BUCKET_ID")}
            for c in m.events_client.put_events.call_args_list]


def _dropped_metrics(output):
    counts = {}
    for line in output.splitlines():
        if line.startswith("{") and '"RecordsDropped"' in line:
            data = json.loads(line)
            counts[data["Reason"]] = counts.get(data["Reason"], 0) + data["RecordsDropped"]
    return counts


def _ledger_rows(ledger):
    return ledger.scan()["Items"]


def _adopt(buckets, row):
    """What the deploy writes on adoption: a configuration row with the same bucketId (WP1.8)."""
    buckets.update_item(Key={"bucketId": row["bucketId"], SORT: row[SORT]},
                        UpdateExpression="SET #source = :static, adoptedAt = :at REMOVE #status",
                        ExpressionAttributeNames={"#source": "source", "#status": "status"},
                        ExpressionAttributeValues={":static": "static", ":at": "2026-12-22T10:01:00Z"})


@pytest.mark.unit
class TestTheRuntimePathServesOnlyActiveRuntimeRows:
    def test_a_mixed_batch_forwards_only_the_active_runtime_record(self, world, capsys):
        m, buckets, ledger = world
        _put(buckets, ACTIVE, PENDING, DISABLED, DELETED, RETIRED_STATIC, STATIC)
        unreadable = _created("rt-bucket", "assets/a1/x.glb")
        unreadable["detail"]["object"]["key"] = ""
        batch = {"Records": [
            _sqs("active", _created("rt-bucket", "assets/a1/model.glb")),
            _sqs("pending", _created("rt-pending-bucket", "assets/a1/model.glb")),
            _sqs("disabled", _created("rt-disabled-bucket", "a1/model.glb")),
            _sqs("deleted", _created("rt-deleted-bucket", "a1/model.glb")),
            _sqs("retired", _created("st-retired-bucket", "a1/model.glb")),
            _sqs("static", _created("st-bucket", "a1/model.glb")),
            _sqs("unknown", _created("no-such-registration", "a1/model.glb")),
            _sqs("outside", _created("rt-bucket", "other/a1/model.glb")),
            _sqs("unreadable", unreadable),
        ]}

        response = m.lambda_handler_created(batch, MagicMock())

        assert response["batchItemFailures"] == []
        [(stamp, records)] = _published(m)
        assert stamp == {"ASSET_BUCKET_NAME": "rt-bucket", "ASSET_BUCKET_PREFIX": "assets/",
                         "ASSET_BUCKET_ID": "rt-active"}
        assert [r["s3"]["object"]["key"] for r in records] == ["assets/a1/model.glb"]
        assert records[0]["eventName"] == "ObjectCreated:Put"
        assert records[0]["vamsBinding"]["bucketId"] == "rt-active"
        assert _bus_stamps(m) == [stamp]
        assert [r["versionId"] for r in _ledger_rows(ledger)] == ["v1"]
        assert _ledger_rows(ledger)[0]["ingestPath"] == "runtime"
        output = capsys.readouterr().out
        assert _dropped_metrics(output) == {
            "pending": 1, "disabled": 1, "deleted": 1, "retired": 1, "staticRegistration": 1,
            "noRegistration": 2, eb.DROP_UNREADABLE: 1}
        m.create_new_asset.assert_not_called()

    def test_each_registration_gets_its_own_message_stamp(self, world):
        m, buckets, _ = world
        _put(buckets, ACTIVE, ACTIVE_ROOT)
        batch = {"Records": [_sqs("one", _created("rt-bucket", "assets/a1/m.glb")),
                             _sqs("two", _created("rt-root-bucket", "a2/m.glb")),
                             _sqs("three", _created("rt-bucket", "assets/a3/m.glb", version="v3"))]}

        assert m.lambda_handler_created(batch, MagicMock())["batchItemFailures"] == []

        by_id = {stamp["ASSET_BUCKET_ID"]: (stamp, [r["s3"]["object"]["key"] for r in records])
                 for stamp, records in _published(m)}
        assert by_id == {
            "rt-active": ({"ASSET_BUCKET_NAME": "rt-bucket", "ASSET_BUCKET_PREFIX": "assets/",
                           "ASSET_BUCKET_ID": "rt-active"}, ["assets/a1/m.glb", "assets/a3/m.glb"]),
            "rt-root": ({"ASSET_BUCKET_NAME": "rt-root-bucket", "ASSET_BUCKET_PREFIX": "/",
                         "ASSET_BUCKET_ID": "rt-root"}, ["a2/m.glb"]),
        }

    def test_a_key_that_needs_encoding_reaches_s3_and_the_ledger_as_stored(self, world):
        m, buckets, ledger = world
        _put(buckets, ACTIVE)
        key = "assets/a1/red flower+1 \u00e9t\u00e9 100%.glb"
        assert m.lambda_handler_created({"Records": [_sqs("k", _created("rt-bucket", key))]},
                                        MagicMock())["batchItemFailures"] == []
        assert m.s3_client.head_object.call_args.kwargs["Key"] == key
        assert _ledger_rows(ledger)[0]["filePath"] == "/red flower+1 \u00e9t\u00e9 100%.glb"
        [(_, [record])] = _published(m)
        assert m.decode_s3_event_key(record["s3"]["object"]["key"]) == key

    def test_a_registration_enabled_while_the_container_was_warm_is_seen_at_once(self, world):
        m, buckets, _ = world
        pending = _runtime("rt-x", "rt-x-bucket", "/", status="pending")
        _put(buckets, pending)
        m.lambda_handler_created({"Records": [_sqs("p", _created("rt-x-bucket", "a1/m.glb"))]}, MagicMock())
        assert _published(m) == []
        _put(buckets, {**pending, "status": "active"})

        # The cached rows still say pending; a drop decided from the cache is checked against the table.
        m.lambda_handler_created({"Records": [_sqs("a", _created("rt-x-bucket", "a1/m.glb", version="v2"))]},
                                 MagicMock())
        assert [stamp["ASSET_BUCKET_ID"] for stamp, _ in _published(m)] == ["rt-x"]

    def test_a_row_revived_at_run_time_while_cached_as_static_is_read_again(self, world):
        m, buckets, _ = world
        static = _row("same-id", "move-bucket", "/")
        _put(buckets, static)
        m.lambda_handler_created({"Records": [_sqs("s", _created("move-bucket", "a1/m.glb"))]}, MagicMock())
        assert _published(m) == []
        _put(buckets, _runtime("same-id", "move-bucket", "/"))

        m.lambda_handler_created({"Records": [_sqs("r", _created("move-bucket", "a1/m.glb", version="v2"))]},
                                 MagicMock())
        assert [stamp["ASSET_BUCKET_ID"] for stamp, _ in _published(m)] == ["same-id"]

    def test_a_failed_registration_read_is_received_again_not_dropped(self, world):
        m, _, _ = world
        m.s3_asset_buckets_table = "missing-table"
        m.dynamodb.Table = lambda name: m.dynamodb.resource.Table(name)
        response = m.lambda_handler_created({"Records": [_sqs("x", _created("rt-bucket", "assets/a1/m.glb"))]},
                                            MagicMock())
        assert response["batchItemFailures"] == [{"itemIdentifier": "x"}]
        assert _published(m) == []


@pytest.mark.unit
class TestValidationProbes:
    def _probe(self, m, buckets, key, row=PENDING):
        _put(buckets, row)
        response = m.lambda_handler_created({"Records": [_sqs("probe", _created(row["bucketName"], key))]},
                                            MagicMock())
        assert response["batchItemFailures"] == []
        return buckets.get_item(Key={"bucketId": row["bucketId"], SORT: row[SORT]})["Item"]

    def test_the_probe_of_the_current_run_is_recorded_on_its_row_and_not_forwarded(self, world, capsys):
        m, buckets, ledger = world
        stored = self._probe(m, buckets, f"assets/.vams-validation/{RUN_ID}")
        probe = stored["validation"]["probeCreated"]
        assert (probe["eventName"], probe["versionId"], probe["eventTime"]) == (
            "ObjectCreated:Put", "v1", "2026-12-22T10:00:00Z")
        assert probe["at"].endswith("Z")
        # Nothing else on the row changed.
        assert {k: v for k, v in stored.items() if k != "validation"} == {
            k: v for k, v in PENDING.items() if k != "validation"}
        assert stored["validation"]["state"] == "running"
        assert _published(m) == [] and _ledger_rows(ledger) == []
        assert _dropped_metrics(capsys.readouterr().out) == {"validationProbe": 1}

    def test_a_probe_on_an_active_row_is_recorded_and_not_forwarded(self, world):
        m, buckets, _ = world
        active = {**ACTIVE, "validation": {"runId": RUN_ID, "state": "running"}}
        stored = self._probe(m, buckets, f"assets/.vams-validation/{RUN_ID}", row=active)
        assert "probeCreated" in stored["validation"]
        assert _published(m) == []
        m.create_new_asset.assert_not_called()

    def test_the_probe_of_another_run_is_not_recorded(self, world, capsys):
        m, buckets, _ = world
        stored = self._probe(m, buckets, f"assets/.vams-validation/{OTHER_RUN_ID}")
        assert "probeCreated" not in stored["validation"]
        assert _published(m) == []
        assert _dropped_metrics(capsys.readouterr().out) == {"validationProbe": 1}

    def test_a_key_in_the_probe_folder_that_names_no_run_is_dropped(self, world, capsys):
        m, buckets, _ = world
        stored = self._probe(m, buckets, "assets/.vams-validation/not-a-run/../x")
        assert "probeCreated" not in stored["validation"]
        assert _published(m) == []
        assert _dropped_metrics(capsys.readouterr().out) == {"validationProbe": 1}

    def test_the_probe_of_a_root_registration(self, world):
        m, buckets, _ = world
        root = _runtime("rt-root-p", "rt-root-p-bucket", "/", status="pending",
                        validation={"runId": RUN_ID, "state": "running"})
        stored = self._probe(m, buckets, f".vams-validation/{RUN_ID}", row=root)
        assert "probeCreated" in stored["validation"]

    def test_the_probe_delete_is_recorded_too(self, world):
        m, buckets, _ = world
        _put(buckets, PENDING)
        m.lambda_handler_deleted({"Records": [_sqs("d", _deleted("rt-pending-bucket",
                                                                  f"assets/.vams-validation/{RUN_ID}",
                                                                  deletion_type="Permanently Deleted"))]},
                                 MagicMock())
        stored = buckets.get_item(Key={"bucketId": PENDING["bucketId"], SORT: PENDING[SORT]})["Item"]
        assert stored["validation"]["probeDeleted"]["eventName"] == "ObjectRemoved:Delete"
        assert _published(m) == []

    def test_the_write_names_only_the_validation_attribute(self):
        from common import runtimeBucketEvents as rbe
        update = rbe.probe_update(PENDING, SORT, RUN_ID, rbe.PROBE_CREATED_FIELD, {"at": "t"})
        assert set(update) == {"Key", "UpdateExpression", "ConditionExpression", "ExpressionAttributeNames",
                               "ExpressionAttributeValues"}
        assert set(update["ExpressionAttributeNames"].values()) == {"validation", "probeCreated", "runId"}
        assert set(update["Key"]) == {"bucketId", SORT}
        assert "#validation" in update["UpdateExpression"] and "#validation" in update["ConditionExpression"]


@pytest.mark.unit
class TestTheDeleteHandlerOnTheRuntimePath:
    def test_only_the_active_runtime_delete_is_forwarded_with_its_stamp(self, world, capsys):
        m, buckets, ledger = world
        _put(buckets, ACTIVE, PENDING, STATIC)
        batch = {"Records": [_sqs("a", _deleted("rt-bucket", "assets/a1/m.glb")),
                             _sqs("p", _deleted("rt-pending-bucket", "assets/a1/m.glb")),
                             _sqs("s", _deleted("st-bucket", "a1/m.glb"))]}

        assert m.lambda_handler_deleted(batch, MagicMock())["batchItemFailures"] == []

        [(stamp, records)] = _published(m)
        assert stamp["ASSET_BUCKET_ID"] == "rt-active"
        assert [(r["eventName"], r["s3"]["object"]["key"]) for r in records] == [
            ("ObjectRemoved:DeleteMarkerCreated", "assets/a1/m.glb")]
        # The marker is recorded as a direct change on the registration's own path.
        [marker] = _ledger_rows(ledger)
        assert (marker["databaseId:assetId:filePath"], marker["versionId"]) == ("db1:a1:/m.glb", "dm1")
        assert _dropped_metrics(capsys.readouterr().out) == {"pending": 1, "staticRegistration": 1}

    @pytest.mark.parametrize("deletion_type", ["Delete Marker Created", "Permanently Deleted"])
    def test_a_lifecycle_expiration_is_dropped_as_the_configuration_path_never_sees_it(
            self, world, capsys, deletion_type):
        # The configuration path's bucket notification subscribes to s3:ObjectRemoved:*, which carries no
        # lifecycle expiration, so the run-time path drops them too: a location behaves the same on both.
        m, buckets, ledger = world
        _put(buckets, ACTIVE)
        expired = _deleted("rt-bucket", "assets/a1/old.glb", version="exp1", deletion_type=deletion_type)
        expired["detail"]["reason"] = "Lifecycle Expiration"
        batch = {"Records": [_sqs("x", expired), _sqs("d", _deleted("rt-bucket", "assets/a1/m.glb"))]}

        assert m.lambda_handler_deleted(batch, MagicMock())["batchItemFailures"] == []

        # Control: the user's delete of the same registration is forwarded and recorded.
        [(stamp, records)] = _published(m)
        assert [r["s3"]["object"]["key"] for r in records] == ["assets/a1/m.glb"]
        assert [row["versionId"] for row in _ledger_rows(ledger)] == ["dm1"]
        assert _dropped_metrics(capsys.readouterr().out) == {"lifecycleExpiration": 1}

    def test_a_batch_of_only_lifecycle_expirations_forwards_nothing(self, world, capsys):
        m, buckets, ledger = world
        _put(buckets, ACTIVE)
        expired = _deleted("rt-bucket", "assets/a1/old.glb", version="exp1")
        expired["detail"]["reason"] = "Lifecycle Expiration"

        assert m.lambda_handler_deleted({"Records": [_sqs("x", expired)]}, MagicMock())["batchItemFailures"] == []

        assert _published(m) == [] and _ledger_rows(ledger) == []
        assert _dropped_metrics(capsys.readouterr().out) == {"lifecycleExpiration": 1}


@pytest.mark.unit
class TestTheStaticPathAndRuntimeRows:
    def _static(self, m, bucket="st-bucket", prefix=""):
        m.asset_bucket_name = bucket
        m.asset_bucket_prefix = prefix
        m.database_id = "db1"

    def test_a_runtime_row_of_its_pair_is_dropped_not_forwarded(self, world, capsys):
        m, buckets, _ = world
        self._static(m, "pair-bucket", "assets/")
        _put(buckets, _runtime("pair", "pair-bucket", "assets/"))
        m.lambda_handler_created({"Records": [_static_sqs("s", "pair-bucket", "assets/a1/m.glb")]}, MagicMock())
        assert _published(m) == []
        assert _dropped_metrics(capsys.readouterr().out) == {"runtimeRegistration": 1}

    def test_a_pending_runtime_row_of_its_pair_is_dropped_not_forwarded(self, world):
        m, buckets, _ = world
        self._static(m, "pair-bucket", "assets/")
        _put(buckets, _runtime("pair", "pair-bucket", "assets/", status="pending"))
        m.lambda_handler_created({"Records": [_static_sqs("s", "pair-bucket", "assets/a1/m.glb")]}, MagicMock())
        assert _published(m) == []

    def test_a_row_adopted_while_cached_as_runtime_is_read_again_and_processed(self, world):
        m, buckets, _ = world
        self._static(m, "pair-bucket", "assets/")
        row = _runtime("pair", "pair-bucket", "assets/")
        _put(buckets, row)
        m.lambda_handler_created({"Records": [_static_sqs("s1", "pair-bucket", "assets/a1/m.glb")]}, MagicMock())
        _adopt(buckets, row)
        m.lambda_handler_created({"Records": [_static_sqs("s2", "pair-bucket", "assets/a1/m.glb", "v2")]},
                                 MagicMock())
        [(stamp, records)] = _published(m)
        assert stamp["ASSET_BUCKET_ID"] == "pair"
        assert records[0]["s3"]["object"]["versionId"] == "v2"

    def test_a_configuration_row_next_to_a_runtime_row_of_the_pair_answers(self, world):
        m, buckets, _ = world
        self._static(m, "pair-bucket", "assets/")
        _put(buckets, _runtime("rt-twin", "pair-bucket", "assets/"), _row("static-twin", "pair-bucket", "assets/"))
        m.lambda_handler_created({"Records": [_static_sqs("s", "pair-bucket", "assets/a1/m.glb")]}, MagicMock())
        [(stamp, _)] = _published(m)
        assert stamp["ASSET_BUCKET_ID"] == "static-twin"

    def test_control_with_the_switch_off_the_ledger_write_is_as_before(self, world, monkeypatch):
        m, buckets, _ = world
        monkeypatch.setenv("RUNTIME_BUCKET_REGISTRATION_ENABLED", "false")
        self._static(m, "st-bucket", "")
        _put(buckets, STATIC)
        m.asset_file_version_history_table = MagicMock()
        m.lambda_handler_created({"Records": [_static_sqs("s", "st-bucket", "a1/m.glb")]}, MagicMock())
        [put] = m.asset_file_version_history_table.put_item.call_args_list
        assert set(put.kwargs) == {"Item"} and "ingestPath" not in put.kwargs["Item"]
        assert len(_published(m)) == 1

    def test_control_a_configuration_row_is_processed_as_before(self, world):
        m, buckets, ledger = world
        self._static(m, "st-bucket", "")
        _put(buckets, STATIC)
        m.lambda_handler_created({"Records": [_static_sqs("s", "st-bucket", "a1/m.glb")]}, MagicMock())
        [(stamp, _)] = _published(m)
        assert stamp == {"ASSET_BUCKET_NAME": "st-bucket", "ASSET_BUCKET_PREFIX": "", "ASSET_BUCKET_ID": "st-active"}
        assert _ledger_rows(ledger)[0]["ingestPath"] == "static"


@pytest.mark.unit
class TestOneVersionArrivesOnBothPaths:
    """A location adopted mid-stream: the run-time rule still lists the bucket and the deploy's notification is
    live, so one object version can arrive on both paths. It is processed once."""

    PAIR = _runtime("moving", "moving-bucket", "assets/")

    def _paths(self, m):
        def runtime(message_id, version="v1", receive_count=1):
            m.asset_bucket_name, m.asset_bucket_prefix, m.database_id = None, None, None
            return m.lambda_handler_created(
                {"Records": [_sqs(message_id, _created("moving-bucket", "assets/a1/m.glb", version),
                                  receive_count)]}, MagicMock())

        def static(message_id, version="v1"):
            m.asset_bucket_name, m.asset_bucket_prefix, m.database_id = "moving-bucket", "assets/", "db1"
            return m.lambda_handler_created(
                {"Records": [_static_sqs(message_id, "moving-bucket", "assets/a1/m.glb", version)]}, MagicMock())
        return runtime, static

    def test_runtime_first_then_the_static_delivery_after_adoption(self, world, capsys):
        m, buckets, ledger = world
        _put(buckets, self.PAIR)
        runtime, static = self._paths(m)
        runtime("rt-1")
        _adopt(buckets, self.PAIR)
        static("st-1")

        assert len(_published(m)) == 1 and len(_bus_stamps(m)) == 1
        [row] = _ledger_rows(ledger)
        assert (row["versionId"], row["ingestPath"]) == ("v1", "runtime")
        assert m.tag_version.call_count == 2  # the static path tagged before its ledger claim failed
        assert _dropped_metrics(capsys.readouterr().out) == {"otherIngestPath": 1}

    def test_static_first_then_the_runtime_delivery_from_a_warm_cache(self, world):
        m, buckets, ledger = world
        _put(buckets, self.PAIR)
        runtime, static = self._paths(m)
        runtime("rt-0", version="v0")          # the run-time path's cache now holds the row as run time
        _adopt(buckets, self.PAIR)
        static("st-1")
        runtime("rt-1")                        # read from the cache, still active run time

        versions = sorted((r["versionId"], r["ingestPath"]) for r in _ledger_rows(ledger))
        assert versions == [("v0", "runtime"), ("v1", "static")]
        assert [records[0]["s3"]["object"]["versionId"] for _, records in _published(m)] == ["v0", "v1"]

    def test_a_redelivery_on_the_same_path_still_goes_through(self, world):
        m, buckets, ledger = world
        _put(buckets, self.PAIR)
        runtime, _ = self._paths(m)
        runtime("rt-1")
        runtime("rt-1", receive_count=2)
        assert len(_published(m)) == 2
        assert len(_ledger_rows(ledger)) == 1

    def test_a_new_version_on_the_other_path_is_processed(self, world):
        m, buckets, ledger = world
        _put(buckets, self.PAIR)
        runtime, static = self._paths(m)
        runtime("rt-1")
        _adopt(buckets, self.PAIR)
        static("st-2", version="v2")
        assert len(_published(m)) == 2
        assert sorted(r["versionId"] for r in _ledger_rows(ledger)) == ["v1", "v2"]

    def test_a_row_vams_wrote_without_a_path_does_not_block(self, world):
        m, buckets, ledger = world
        _put(buckets, self.PAIR)
        ledger.put_item(Item={"databaseId:assetId:filePath": "db1:a1:/m.glb", "versionId": "v1",
                              "changeSource": "upload", "changeUserId": "alice"})
        runtime, _ = self._paths(m)
        runtime("rt-1")
        assert len(_published(m)) == 1
        assert _ledger_rows(ledger)[0]["ingestPath"] == "runtime"


@pytest.mark.unit
class TestTheFolderImportOnTheRuntimePath:
    def _request(self, bucket_id, bucket, location):
        return {"bucket": bucket, "location": location, "start": True,
                "owner": {"databaseId": "db1", "assetId": "a1", "bucketId": bucket_id}}

    def _asset(self, m, bucket_id, location):
        m.dynamodb.other.Table.return_value.get_item.return_value = {"Item": {
            "databaseId": "db1", "assetId": "a1", "bucketId": bucket_id, "assetLocation": {"Key": location}}}

    def test_an_asset_of_an_active_runtime_registration_is_imported_under_its_prefix(self, world):
        m, buckets, _ = world
        _put(buckets, ACTIVE)
        self._asset(m, "rt-active", "assets/a1/")
        row, reason = m.validate_import_request(self._request("rt-active", "rt-bucket", "assets/a1/"))
        assert reason == "" and row["assetId"] == "a1"
        m.s3_client.list_object_versions.return_value = {"Versions": [], "IsTruncated": False}
        m.continue_import(self._request("rt-active", "rt-bucket", "assets/a1/"))
        assert m.s3_client.list_object_versions.call_args.kwargs["Prefix"] == "assets/a1/"

    # PENDING is also refused by the code before #1735 (its prefix differs from the unset environment
    # prefix), a control; STATIC at the bucket root was accepted there.
    @pytest.mark.parametrize("row", [PENDING, STATIC])
    def test_an_asset_of_another_registration_is_refused(self, world, row):
        m, buckets, _ = world
        _put(buckets, row)
        self._asset(m, row["bucketId"], "a1/")
        _, reason = m.validate_import_request(self._request(row["bucketId"], row["bucketName"], "a1/"))
        assert "is not this function's registration" in reason

    def test_the_static_path_refuses_a_runtime_row_of_its_pair(self, world):
        m, buckets, _ = world
        m.asset_bucket_name, m.asset_bucket_prefix = "rt-bucket", "assets/"
        _put(buckets, ACTIVE)
        self._asset(m, "rt-active", "assets/a1/")
        _, reason = m.validate_import_request(self._request("rt-active", "rt-bucket", "assets/a1/"))
        assert "is not this function's registration" in reason


@pytest.mark.unit
class TestADisabledRegistrationsFilesAreCounted:
    """A file written while its registration is disabled is not added: its event arrives (the rules reconcile
    lists disabled buckets), is dropped under the reason `disabled` and counted in RecordsDropped with one
    summary log line, and nothing is forwarded, created or recorded."""

    def test_the_rules_list_the_bucket_whose_events_bucket_sync_drops_as_disabled(self, world, capsys):
        from backend.backend.handlers.buckets import runtimeBucketRules as rules
        m, buckets, ledger = world
        _put(buckets, DISABLED)
        # The reconcile lists the disabled registration's bucket, so its events reach this function.
        assert rules.listed_buckets([DISABLED]) == {"us-east-1": ["rt-disabled-bucket"]}

        batch = {"Records": [_sqs("d1", _created("rt-disabled-bucket", "a1/model.glb")),
                             _sqs("d2", _created("rt-disabled-bucket", "a1/other.glb", version="v2"))]}
        infos = []
        real_info = m.logger.info
        m.logger.info = lambda message, *a, **k: infos.append(str(message))
        try:
            response = m.lambda_handler_created(batch, MagicMock())
        finally:
            m.logger.info = real_info

        assert response["batchItemFailures"] == []
        assert _published(m) == []
        assert _ledger_rows(ledger) == []
        m.create_new_asset.assert_not_called()
        output = capsys.readouterr().out
        assert _dropped_metrics(output) == {"disabled": 2}
        # The one summary line of the invocation.
        assert infos.count(
            "lambda_handler_created: dropped 2 record(s) on the runtime ingest path: disabled 2") == 1
