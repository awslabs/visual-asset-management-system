# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bucket sync records a change source for every version of a file and every delete marker (#2151).

-   A folder import records every version and delete marker of each imported key: the current version as an
    imported file (tagged, recorded and forwarded to the indexers, as before), each older version from its own
    metadata and each marker as ``direct``, with nothing else done for them.
-   A delete marker made straight in Amazon S3 is recorded as a direct change, with a conditional put, so the row
    VAMS writes for a marker it made is never replaced.
-   A delete by version id removes a version rather than adding one, and VAMS makes such deletes itself
    (permanent deletes, unarchives), so it writes no row.
"""

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from tests.handlers.indexing.test_sqsBucketSync_location_attribution import (  # noqa: F401
    BUCKET,
    _history_rows,
    _restore_module_attrs,
    _row,
    _sns_records,
    _sqs,
    _wire,
)
from tests.handlers.indexing.test_sqsBucketSync_recreation_guard import _load

OWN_QUEUE = "https://sqs.us-east-1.amazonaws.com/123456789012/bucketSyncCreated--0"
OWNER = {"databaseId": "db1", "assetId": "a1", "bucketId": "bucket-1"}
_EXTRA = ("created_queue_url", "IMPORT_RECORDS_PER_MESSAGE", "_time_left_ms", "tag_version", "logger")


@pytest.fixture(autouse=True)
def _restore_extra(_restore_module_attrs):  # noqa: F811
    m = _load()
    saved = {name: getattr(m, name) for name in _EXTRA}
    yield
    for name, value in saved.items():
        setattr(m, name, value)


def _when(minute):
    return datetime(2026, 11, 30, 10, minute, tzinfo=timezone.utc)


def _version(key, version_id, latest=False, minute=0):
    return {"Key": key, "VersionId": version_id, "IsLatest": latest, "Size": 3, "ETag": '"e"',
            "LastModified": _when(minute)}


def _marker(key, version_id, latest=False, minute=0):
    return {"Key": key, "VersionId": version_id, "IsLatest": latest, "LastModified": _when(minute)}


def _sent_records(m):
    records = []
    for c in m.sqs_client.send_message.call_args_list:
        body = json.loads(c.kwargs["MessageBody"])
        if c.kwargs.get("QueueUrl") == OWN_QUEUE and body.get("Type") == "Notification":
            records.extend(json.loads(body["Message"])["Records"])
    return records


def _page_message(records, message_id="page-1"):
    return {"messageId": message_id, "receiptHandle": "rh", "eventSource": "aws:sqs",
            "attributes": {"ApproximateReceiveCount": "1"},
            "body": json.dumps({"Type": "Notification", "Message": json.dumps({"Records": records})})}


def _wire_import(m, versions, markers):
    _wire(m, live=_row())
    m.created_queue_url = OWN_QUEUE
    m.s3_client.list_object_versions.side_effect = [
        {"Versions": versions, "DeleteMarkers": markers, "IsTruncated": False}]


THREE_VERSIONS = [_version("a1/model.glb", "v3", latest=True, minute=3), _version("a1/model.glb", "v2", minute=2),
                  _version("a1/model.glb", "v1", minute=1)]
METADATA = {"v3": {}, "v2": {"vams-changesource": "upload", "vams-changeuserid": "alice"}, "v1": {}}


@pytest.mark.unit
class TestAnImportRecordsEveryVersionOfAKey:
    def test_the_listing_queues_each_version_and_marker_of_the_key(self):
        m = _load()
        _wire_import(m, THREE_VERSIONS + [_version("a1/gone.bin", "g1", minute=4)],
                     [_marker("a1/gone.bin", "gm1", latest=True, minute=5)])
        m.import_folder(BUCKET, "a1/", dict(OWNER), "")

        queued = {(r["s3"]["object"]["key"], r["s3"]["object"]["versionId"]): r.get("vamsImportHistoryOnly")
                  for r in _sent_records(m)}
        assert queued == {
            ("a1/model.glb", "v3"): None,
            ("a1/model.glb", "v2"): "version",
            ("a1/model.glb", "v1"): "version",
            ("a1/gone.bin", "g1"): "version",
            ("a1/gone.bin", "gm1"): "deleteMarker",
        }
        assert all(r["vamsImport"] == OWNER for r in _sent_records(m))

    def test_each_version_gets_a_row_and_only_the_current_one_is_tagged_and_indexed(self):
        m = _load()
        _wire_import(m, THREE_VERSIONS, [_marker("a1/model.glb", "m0", minute=0)])
        m.import_folder(BUCKET, "a1/", dict(OWNER), "")
        records = _sent_records(m)

        m.tag_version = MagicMock(return_value=None)
        m.dynamodb.Table.return_value.get_item.return_value = {"Item": _row()}
        m.asset_file_version_history_table.get_item.return_value = {}
        m.s3_client.head_object.side_effect = lambda **kw: {
            "VersionId": kw.get("VersionId", "v3"), "Metadata": METADATA.get(kw.get("VersionId", "v3"), {}),
            "LastModified": _when(0), "ETag": '"e"', "ContentLength": 3}
        response = m.lambda_handler_created({"Records": [_page_message(records)]}, MagicMock())

        assert response["batchItemFailures"] == []
        rows = {row["versionId"]: row for row in _history_rows(m)}
        assert {v: r["changeSource"] for v, r in rows.items()} == {
            "v3": "direct", "v2": "upload", "v1": "direct", "m0": "direct"}
        assert rows["v2"]["changeUserId"] == "alice"
        assert all(r["filePath"] == "/model.glb" and r["resolvedBy"] == "import" for r in rows.values())
        # The marker's put is conditional (TestTheMarkerRowNeverReplacesARow proves what the condition does)
        marker_put = [c for c in m.asset_file_version_history_table.put_item.call_args_list
                      if c.kwargs["Item"]["versionId"] == "m0"]
        assert "ConditionExpression" in marker_put[0].kwargs
        m.tag_version.assert_called_once()
        assert [r["s3"]["object"]["versionId"] for r in _sns_records(m)] == ["v3"]

    def test_an_older_version_the_ledger_has_is_skipped(self):
        m = _load()
        _wire(m, live=_row())
        m.dynamodb.Table.return_value.get_item.return_value = {"Item": _row()}
        m.asset_file_version_history_table.get_item.return_value = {"Item": {"versionId": "v1"}}
        record = m.import_record(BUCKET, _version("a1/model.glb", "v1"), dict(OWNER), history_only="version")
        m.lambda_handler_created({"Records": [_page_message([record])]}, MagicMock())

        assert _history_rows(m) == []
        m.s3_client.head_object.assert_not_called()

    def test_an_older_null_version_is_read_by_its_id(self):
        """D8: the version written before the bucket had versioning is read as VersionId "null"; without an id the
        read would get the current version, a later upload."""
        m = _load()
        _wire(m, live=_row())
        m.dynamodb.Table.return_value.get_item.return_value = {"Item": _row()}
        m.asset_file_version_history_table.get_item.return_value = {}
        current = {"VersionId": "v2", "Metadata": {"vams-changesource": "upload", "vams-changeuserid": "alice"}}
        m.s3_client.head_object.side_effect = lambda **kw: {
            **(current if "VersionId" not in kw else {"VersionId": kw["VersionId"], "Metadata": {}}),
            "LastModified": _when(0), "ETag": '"e"', "ContentLength": 3}
        record = m.import_record(BUCKET, _version("a1/model.glb", "null"), dict(OWNER), history_only="version")
        m.lambda_handler_created({"Records": [_page_message([record])]}, MagicMock())

        rows = {row["versionId"]: row for row in _history_rows(m)}
        assert set(rows) == {"null"}
        assert rows["null"]["changeSource"] == "direct" and "changeUserId" not in rows["null"]
        assert [c.kwargs.get("VersionId") for c in m.s3_client.head_object.call_args_list] == ["null"]


MARKER_CREATED = "ObjectRemoved:DeleteMarkerCreated"


def _deleted(key, version_id, event_name):
    return {"eventSource": "aws:s3", "eventName": event_name, "eventTime": "2026-11-30T10:00:00.000Z",
            "s3": {"bucket": {"name": BUCKET}, "object": {"key": key, "versionId": version_id}}}


@pytest.mark.unit
class TestADeleteMadeStraightInS3:
    def _wire_deleted(self, m):
        _wire(m, live=_row())
        m.is_object_permanently_deleted = MagicMock(return_value=False)
        m.delete_file_metadata_on_s3_delete = MagicMock()

    def test_a_delete_marker_is_recorded_as_a_direct_change(self):
        m = _load()
        self._wire_deleted(m)
        m.lambda_handler_deleted({"Records": [_sqs("d1", _deleted("a1/model.glb", "dm1", "ObjectRemoved:DeleteMarkerCreated"))]},
                                 MagicMock())

        [put] = m.asset_file_version_history_table.put_item.call_args_list
        row = put.kwargs["Item"]
        assert (row["databaseId:assetId:filePath"], row["versionId"], row["changeSource"]) == (
            "db1:a1:/model.glb", "dm1", "direct")
        assert "changeUserId" not in row
        assert "ConditionExpression" in put.kwargs
        assert len(_sns_records(m)) == 1

    def test_a_marker_vams_recorded_keeps_its_row(self):
        m = _load()
        self._wire_deleted(m)
        m.asset_file_version_history_table.put_item.side_effect = ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException", "Message": "exists"}}, "PutItem")
        m.lambda_handler_deleted({"Records": [_sqs("d1", _deleted("a1/model.glb", "dm1", "ObjectRemoved:DeleteMarkerCreated"))]},
                                 MagicMock())

        # The record still reaches the indexers; the row VAMS wrote is left as it is
        assert len(_sns_records(m)) == 1
        m.asset_file_version_history_table.update_item.assert_not_called()

    def test_a_delete_by_version_id_writes_no_row(self):
        m = _load()
        self._wire_deleted(m)
        m.lambda_handler_deleted({"Records": [_sqs("d1", _deleted("a1/model.glb", "v2", "ObjectRemoved:Delete"))]}, MagicMock())

        m.asset_file_version_history_table.put_item.assert_not_called()
        assert len(_sns_records(m)) == 1


@pytest.mark.unit
class TestTheRowBuilderSharesTheReadRule:
    def test_a_version_without_metadata_is_direct_with_no_provenance(self):
        m = _load()
        row = m.build_history_record("db1", "a1", "/x", "v1", {"vams-changeuserid": "stale"}, "")
        assert row["changeSource"] == "direct" and "changeUserId" not in row

    def test_a_vams_version_carries_its_provenance(self):
        m = _load()
        row = m.build_history_record("db1", "a1", "/x", "v1", {
            "vams-changesource": "workflowExecution", "vams-changeuserid": "SYSTEM_USER",
            "vams-changeworkflowid": "wf", "vams-changeworkflowexecutionid": "ex", "vams-changeassetidfrom": ""}, "")
        assert (row["changeSource"], row["changeUserId"], row["changeWorkflowId"],
                row["changeWorkflowExecutionId"]) == ("workflowExecution", "SYSTEM_USER", "wf", "ex")
        assert "changeAssetIdFrom" not in row



@pytest.mark.unit
class TestTheMarkerRowNeverReplacesARow:
    """Against a DynamoDB table: the direct row lands only where no row is, so a row VAMS wrote for its own marker
    (fileArchive, fileMove, ...) survives bucket sync's event whichever arrives first."""

    def _table(self):
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        return ddb.create_table(
            TableName="history", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "databaseId:assetId:filePath", "AttributeType": "S"},
                                  {"AttributeName": "versionId", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "databaseId:assetId:filePath", "KeyType": "HASH"},
                       {"AttributeName": "versionId", "KeyType": "RANGE"}])

    def test_a_vams_row_is_kept_and_a_missing_one_is_written(self, monkeypatch):
        m = _load()
        with mock_aws():
            table = self._table()
            table.put_item(Item={"databaseId:assetId:filePath": "db1:a1:/model.glb", "versionId": "dm1",
                                 "changeSource": "fileArchive", "changeUserId": "bob"})
            monkeypatch.setattr(m, "asset_file_version_history_table", table)

            assert m.write_direct_delete_marker_history("db1", "a1", "/model.glb", "dm1") is False
            assert m.write_direct_delete_marker_history("db1", "a1", "/model.glb", "dm2") is True

            kept = table.get_item(Key={"databaseId:assetId:filePath": "db1:a1:/model.glb", "versionId": "dm1"})
            written = table.get_item(Key={"databaseId:assetId:filePath": "db1:a1:/model.glb", "versionId": "dm2"})
            assert (kept["Item"]["changeSource"], kept["Item"]["changeUserId"]) == ("fileArchive", "bob")
            assert written["Item"]["changeSource"] == "direct"
