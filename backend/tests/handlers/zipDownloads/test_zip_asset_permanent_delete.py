# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A permanent delete of an asset removes every user's Download as Zip jobs of it (#2185).

Each job is a row of the zip download requests table (PK userId, so every user who zipped the asset
has rows) and objects under ``vams.preparedDownloads/<databaseId>/<assetId>/`` in the auxiliary bucket:
the request manifest, the resolved manifest and the archive, every version, and an open multipart
upload while the archive is written. The permanent delete reads the rows from the table's asset index,
deletes them, aborts the open uploads and deletes every object version under the asset's prefix, and
starts the delayed sweep of each job that had not finished. A cleanup that leaves something behind
answers 400 with the asset kept, and a retry finishes it.

The real ``assetService.delete_asset_permanent`` runs against a versioned moto auxiliary bucket and a
moto job table with its two indexes, through the real ``common/zipDownloads.py``. A job still running
is checked with the real zipArchive container status writer (``zip_archive_pipeline/status.py``) on the
same table: once its row is gone the container uploads no further part and records nothing.
"""

import importlib.util
import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError, EndpointConnectionError
from moto import mock_aws

from backend.tests.pagingStub import Pager
from tests.handlers.assets.test_assetService_history import _asset, _load

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))


def _load_by_path(name, rel_path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(REPO, rel_path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Private copies: the root harness's `common` is a mock package, so nothing else in the run resolves
# these objects, and the tests patch them freely.
zd = _load_by_path("zipDownloads_asset_delete_under_test", "backend/backend/common/zipDownloads.py")
container_status = _load_by_path("zipArchiveStatus_asset_delete_under_test",
                                 "backendPipelines/utility/zipArchive/container/zip_archive_pipeline/status.py")

REGION = "us-east-1"
AUX = "test-asset-auxiliary-bucket"
TABLE = "zipDownloadRequestsTable"
DB, ASSET = "db1", "asset1"
SWEEP_ARN = "arn:aws:states:us-east-1:111122223333:stateMachine:ZipDownloadSweep-vams-test"
ASSET_PREFIX = f"{zd.PREPARED_DOWNLOADS_PREFIX}{DB}/{ASSET}/"


class RecordingSfn:
    """The delayed sweep's Step Functions client: records each start."""

    def __init__(self):
        self.started = []

    def start_execution(self, stateMachineArn, name, input):
        self.started.append({"arn": stateMachineArn, "name": name, "input": input})
        return {"executionArn": stateMachineArn + ":" + name}


def _transport_error(service):
    """What botocore raises when a request never gets an answer (after its own retries)."""
    return EndpointConnectionError(endpoint_url="https://" + service + ".us-east-1.amazonaws.com")


class FaultyTable:
    """The moto job table with chosen faults: a refused index query, refused row deletes, or row deletes
    whose request gets no answer."""

    def __init__(self, table):
        self._table = table
        self.deny_query = False
        self.deny_delete_keys = set()
        self.unanswered_delete_keys = set()

    def query(self, **kwargs):
        if self.deny_query:
            raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, "Query")
        return self._table.query(**kwargs)

    def delete_item(self, **kwargs):
        key = (kwargs["Key"]["userId"], kwargs["Key"]["requestId"])
        if key in self.deny_delete_keys:
            raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException",
                                         "Message": "throttled"}}, "DeleteItem")
        if key in self.unanswered_delete_keys:
            raise _transport_error("dynamodb")
        return self._table.delete_item(**kwargs)

    def __getattr__(self, name):
        return getattr(self._table, name)


class _UnansweredPaginator:
    def paginate(self, **kwargs):
        raise _transport_error("s3")


class FaultyS3:
    """The moto client, with DeleteObjects answering an error for chosen keys (as for a version an
    object lock or bucket policy protects), and chosen operations (``unanswered``: a listing paginator's
    name, or ``delete_objects``) whose request gets no answer."""

    def __init__(self, client):
        self._client = client
        self.refuse_keys = set()
        self.unanswered = set()

    def get_paginator(self, name):
        if name in self.unanswered:
            return _UnansweredPaginator()
        return self._client.get_paginator(name)

    def delete_objects(self, Bucket, Delete):
        if "delete_objects" in self.unanswered:
            raise _transport_error("s3")
        refused = [o for o in Delete["Objects"] if o["Key"] in self.refuse_keys]
        allowed = [o for o in Delete["Objects"] if o["Key"] not in self.refuse_keys]
        response = {}
        if allowed:
            response = self._client.delete_objects(Bucket=Bucket, Delete=dict(Delete, Objects=allowed))
        if refused:
            response.setdefault("Errors", []).extend(
                {"Key": o["Key"], "VersionId": o.get("VersionId"), "Code": "AccessDenied",
                 "Message": "Access Denied"} for o in refused)
        return response

    def __getattr__(self, name):
        return getattr(self._client, name)


def _create_table(ddb):
    return ddb.create_table(
        TableName=TABLE,
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"},
                   {"AttributeName": "requestId", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"}
                              for n in ("userId", "requestId", "userAssetKey", "assetKey")],
        GlobalSecondaryIndexes=[
            {"IndexName": "UserAssetIndex",
             "KeySchema": [{"AttributeName": "userAssetKey", "KeyType": "HASH"},
                           {"AttributeName": "requestId", "KeyType": "RANGE"}],
             "Projection": {"ProjectionType": "ALL"}},
            {"IndexName": "AssetIndex",
             "KeySchema": [{"AttributeName": "assetKey", "KeyType": "HASH"},
                           {"AttributeName": "requestId", "KeyType": "RANGE"}],
             "Projection": {"ProjectionType": "ALL"}},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def world(monkeypatch):
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=AUX)
        s3.put_bucket_versioning(Bucket=AUX, VersioningConfiguration={"Status": "Enabled"})
        table = _create_table(boto3.resource("dynamodb", region_name=REGION))
        faulty_table, faulty_s3 = FaultyTable(table), FaultyS3(s3)

        sfn = RecordingSfn()
        monkeypatch.setattr(zd, "_sweep_sfn_client", sfn)
        monkeypatch.setattr(zd, "_sleep", lambda seconds: None)
        monkeypatch.setenv(zd.SWEEP_STATE_MACHINE_ARN_ENV, SWEEP_ARN)

        m = _load()
        asset = _asset(db=DB, aid=ASSET, assetLocation={"Key": "xasset1/"})
        state = SimpleNamespace(rows_at_asset_row_delete=None)

        def asset_row_deleted(**kwargs):
            # The asset's record goes after its zip downloads: what the table still held then.
            if state.rows_at_asset_row_delete is None:
                state.rows_at_asset_row_delete = _asset_rows(table)

        asset_table = MagicMock()
        asset_table.delete_item.side_effect = asset_row_deleted
        for name, value in {
            "zd": zd,
            "zip_download_requests_table": faulty_table,
            "s3": faulty_s3,
            "s3_assetAuxiliary_bucket": AUX,
            "asset_table": asset_table,
            "get_asset_details": lambda database_id, asset_id, showArchived=False: dict(asset),
            "authorize_single_asset": lambda *args, **kwargs: True,
            "is_pending_move": lambda record: False,
            "get_asset_bucket_details": lambda record: {"bucketName": "asset-bucket"},
            "build_asset_snapshot": lambda record: {},
            "_delete_asset_objects_for_permanent_deletion": MagicMock(),
            "delete_asset_metadata_for_permanent_deletion": MagicMock(),
            "sns_client": MagicMock(),
            "subscription_table": None,
            "asset_file_metadata_table": None,
            "file_attribute_table": None,
            "asset_links_table": None,
            "asset_upload_table": None,
            "comment_table": None,
            "versions_table": None,
            "asset_versions_files_table": None,
            "asset_file_metadata_versions_table": None,
            "update_asset_count": MagicMock(),
            "write_asset_history_record": MagicMock(),
        }.items():
            monkeypatch.setattr(m, name, value, raising=False)
        yield SimpleNamespace(m=m, s3=s3, table=table, faulty_table=faulty_table, faulty_s3=faulty_s3,
                              sfn=sfn, asset_table=asset_table, state=state)


def _asset_rows(table, database_id=DB, asset_id=ASSET):
    return table.query(IndexName="AssetIndex",
                       KeyConditionExpression=Key("assetKey").eq(f"{database_id}#{asset_id}")).get("Items", [])


def _versions(s3, prefix):
    listed = s3.list_object_versions(Bucket=AUX, Prefix=prefix)
    return ([(v["Key"], v["VersionId"]) for v in listed.get("Versions", [])]
            + [(v["Key"], v["VersionId"]) for v in listed.get("DeleteMarkers", [])])


def _uploads(s3, prefix):
    return [u["UploadId"] for u in s3.list_multipart_uploads(Bucket=AUX, Prefix=prefix).get("Uploads", [])]


def _put_job(world, user, status, database_id=DB, asset_id=ASSET, archive=False, upload=False):
    """One job as the service and the container write it: the row and its objects."""
    request_id = zd.new_request_id()
    archive_key = zd.archive_key(database_id, asset_id, user, request_id, "Engine.zip")
    row = {
        "userId": user, "requestId": request_id, "databaseId": database_id, "assetId": asset_id,
        "assetName": "Engine", "status": status, "archiveFormat": "zip", "compression": "store",
        "archiveFileName": "Engine.zip", "archiveKey": archive_key,
        "manifestKey": zd.manifest_key(database_id, asset_id, user, request_id),
        "createdAt": "2026-12-01T10:00:00Z", "expiresAt": 4102444800,
        "userAssetKey": zd.user_asset_key(user, database_id, asset_id),
        "assetKey": zd.asset_key(database_id, asset_id),
        "workflowExecutionId": f"exec-{user}-{request_id[-6:]}",
    }
    world.s3.put_object(Bucket=AUX, Key=row["manifestKey"], Body=b"{}")
    world.s3.put_object(Bucket=AUX, Key=row["manifestKey"], Body=b'{"v": 2}')
    resolved = zd.resolved_manifest_key(database_id, asset_id, user, request_id)
    world.s3.put_object(Bucket=AUX, Key=resolved, Body=b'{"relativePath": "/a.glb"}\n')
    if archive:
        row["archiveUploadToken"] = "tok-" + request_id[-6:]
        world.s3.put_object(Bucket=AUX, Key=archive_key, Body=b"PK..",
                            Metadata={zd.ARCHIVE_UPLOAD_TOKEN_METADATA: row["archiveUploadToken"]})
    if upload:
        row["archiveUploadToken"] = "tok-" + request_id[-6:]
        upload_id = world.s3.create_multipart_upload(Bucket=AUX, Key=archive_key)["UploadId"]
        world.s3.upload_part(Bucket=AUX, Key=archive_key, UploadId=upload_id, PartNumber=1, Body=b"x" * 16)
        row["archiveUploadIds"] = {upload_id}
        row["resolvedManifestKey"] = resolved
    world.table.put_item(Item=row)
    return row


def _seed(world):
    """Three users' jobs of the asset (a finished archive, a running one, a failed one), an object left
    under the asset's prefix without a row, and jobs of other assets that must stay."""
    jobs = SimpleNamespace(
        ready=_put_job(world, "alice", zd.STATUS_SUCCEEDED, archive=True),
        running=_put_job(world, "bob", zd.STATUS_RUNNING, upload=True),
        failed=_put_job(world, "carol", zd.STATUS_FAILED),
        other_asset=_put_job(world, "alice", zd.STATUS_SUCCEEDED, asset_id="asset2", archive=True),
        prefix_sibling=_put_job(world, "alice", zd.STATUS_SUCCEEDED, asset_id="asset10", archive=True),
        other_database=_put_job(world, "dave", zd.STATUS_SUCCEEDED, database_id="db2", archive=True),
    )
    # A delete marker over a working object, as a cancel leaves when it races a write.
    world.s3.delete_object(Bucket=AUX, Key=zd.resolved_manifest_key(DB, ASSET, "carol",
                                                                    jobs.failed["requestId"]))
    jobs.orphan_key = f"{ASSET_PREFIX}{zd.user_hash('erin')}/{zd.new_request_id()}/manifest.json"
    world.s3.put_object(Bucket=AUX, Key=jobs.orphan_key, Body=b"{}")
    return jobs


def _delete(world):
    return world.m.delete_asset_permanent(DB, ASSET, SimpleNamespace(confirmPermanentDelete=True),
                                          {"tokens": ["admin"], "roles": ["admin"]})


def _job_prefix(row):
    return zd.request_prefix(row["databaseId"], row["assetId"], row["userId"], row["requestId"])


def _row(world, row):
    return world.table.get_item(Key={"userId": row["userId"], "requestId": row["requestId"]},
                                ConsistentRead=True).get("Item")


@pytest.mark.unit
class TestPermanentDeleteRemovesTheAssetsZipDownloads:

    def test_every_users_jobs_rows_and_objects_go_with_the_asset(self, world):
        jobs = _seed(world)
        assert len(_asset_rows(world.table)) == 3 and _versions(world.s3, ASSET_PREFIX)

        _delete(world)

        assert _asset_rows(world.table) == []
        for row in (jobs.ready, jobs.running, jobs.failed):
            assert _row(world, row) is None
        assert _versions(world.s3, ASSET_PREFIX) == []
        assert _uploads(world.s3, ASSET_PREFIX) == []
        # The rows went before the asset's own record.
        assert world.state.rows_at_asset_row_delete == []

    def test_other_assets_jobs_stay(self, world):
        jobs = _seed(world)

        _delete(world)

        for row in (jobs.other_asset, jobs.prefix_sibling, jobs.other_database):
            assert _row(world, row)["status"] == zd.STATUS_SUCCEEDED
            assert len(_versions(world.s3, _job_prefix(row))) == 4  # two manifests, resolved, archive

    def test_a_running_job_stops_and_its_upload_is_swept(self, world):
        jobs = _seed(world)
        writer = container_status.StatusWriter(world.table, "bob", jobs.running["requestId"],
                                               jobs.running["workflowExecutionId"])
        assert writer.must_stop() is False

        _delete(world)

        # The container's next read before a part finds the job gone, and every write it makes loses:
        # it records no progress or success, records no new upload, and never re-creates the row.
        assert writer.must_stop() is True
        assert writer.progress(5, 500, force=True) is False and writer.lost
        assert writer.succeeded(1000, 5, 500) is False
        with pytest.raises(ClientError):
            writer.record_upload("an-upload-created-after-the-delete")
        assert _row(world, jobs.running) is None
        # Each unfinished job gets its delayed sweep, carrying the archive key and recorded upload ids
        # it needs once the row is gone; a finished archive has no upload to sweep.
        started = {s["name"]: s for s in world.sfn.started}
        name = zd.sweep_execution_name_for("bob", jobs.running["requestId"])
        assert set(started) == {name, zd.sweep_execution_name_for("carol", jobs.failed["requestId"])}
        assert started[name]["arn"] == SWEEP_ARN
        snapshot = json.loads(started[name]["input"])["zipSweep"]
        assert snapshot["archiveKey"] == jobs.running["archiveKey"]
        assert snapshot["uploadIds"] == sorted(jobs.running["archiveUploadIds"])

    def test_an_asset_without_zip_downloads_deletes_as_before(self, world):
        kept = _put_job(world, "alice", zd.STATUS_SUCCEEDED, asset_id="asset2", archive=True)

        result = _delete(world)

        assert result.success is True
        world.asset_table.delete_item.assert_called()
        assert _row(world, kept)["status"] == zd.STATUS_SUCCEEDED
        assert world.sfn.started == []

    def test_a_job_row_that_cannot_be_deleted_keeps_the_asset_and_a_retry_finishes(self, world):
        jobs = _seed(world)
        world.faulty_table.deny_delete_keys = {("bob", jobs.running["requestId"])}

        with pytest.raises(world.m.VAMSGeneralErrorResponse) as refused:
            _delete(world)

        assert "zip downloads could not all be removed" in str(refused.value)
        world.asset_table.delete_item.assert_not_called()
        assert [r["userId"] for r in _asset_rows(world.table)] == ["bob"]

        world.faulty_table.deny_delete_keys = set()
        _delete(world)

        assert _asset_rows(world.table) == []
        assert _versions(world.s3, ASSET_PREFIX) == []
        world.asset_table.delete_item.assert_called()

    def test_an_object_s3_keeps_fails_the_delete_and_a_retry_finishes(self, world):
        jobs = _seed(world)
        world.faulty_s3.refuse_keys = {jobs.ready["archiveKey"]}

        with pytest.raises(world.m.VAMSGeneralErrorResponse):
            _delete(world)

        world.asset_table.delete_item.assert_not_called()
        assert {k for k, _ in _versions(world.s3, ASSET_PREFIX)} == {jobs.ready["archiveKey"]}

        world.faulty_s3.refuse_keys = set()
        _delete(world)

        assert _versions(world.s3, ASSET_PREFIX) == []
        world.asset_table.delete_item.assert_called()

    @pytest.mark.parametrize("step", ["list_multipart_uploads", "list_object_versions", "delete_objects"])
    def test_an_unanswered_s3_request_keeps_the_asset_and_still_starts_the_sweeps(self, world, step):
        """The rows are gone before the S3 steps run, and a retry finds none, so the sweeps of the jobs
        whose rows went must start whatever the S3 steps raise."""
        jobs = _seed(world)
        world.faulty_s3.unanswered = {step}

        with pytest.raises(world.m.VAMSGeneralErrorResponse) as refused:
            _delete(world)

        world.asset_table.delete_item.assert_not_called()
        assert _asset_rows(world.table) == []
        assert {s["name"] for s in world.sfn.started} == {
            zd.sweep_execution_name_for("bob", jobs.running["requestId"]),
            zd.sweep_execution_name_for("carol", jobs.failed["requestId"])}
        assert "zip downloads could not all be removed" in str(refused.value)

        world.faulty_s3.unanswered = set()
        _delete(world)

        assert _versions(world.s3, ASSET_PREFIX) == []
        assert _uploads(world.s3, ASSET_PREFIX) == []
        world.asset_table.delete_item.assert_called()

    def test_an_unanswered_row_delete_keeps_the_asset_and_sweeps_the_rows_that_went(self, world):
        jobs = _seed(world)
        world.faulty_table.unanswered_delete_keys = {("bob", jobs.running["requestId"])}

        with pytest.raises(world.m.VAMSGeneralErrorResponse) as refused:
            _delete(world)

        world.asset_table.delete_item.assert_not_called()
        assert [r["userId"] for r in _asset_rows(world.table)] == ["bob"]
        assert {s["name"] for s in world.sfn.started} == {
            zd.sweep_execution_name_for("carol", jobs.failed["requestId"])}
        assert "zip downloads could not all be removed" in str(refused.value)

        world.faulty_table.unanswered_delete_keys = set()
        _delete(world)

        assert _asset_rows(world.table) == []
        assert zd.sweep_execution_name_for("bob", jobs.running["requestId"]) in {
            s["name"] for s in world.sfn.started}
        world.asset_table.delete_item.assert_called()

    def test_with_zip_downloads_off_jobs_left_from_before_go_and_no_sweep_starts(self, world, monkeypatch):
        """A deployment that turned Download as Zip off has no sweep state machine, and its jobs from when
        the feature was on still go with their asset."""
        monkeypatch.delenv(zd.SWEEP_STATE_MACHINE_ARN_ENV)
        running = _put_job(world, "alice", zd.STATUS_RUNNING, upload=True)
        queued = _put_job(world, "bob", zd.STATUS_QUEUED)
        ready = _put_job(world, "carol", zd.STATUS_SUCCEEDED, archive=True)
        assert len(_asset_rows(world.table)) == 3 and _uploads(world.s3, ASSET_PREFIX)

        result = _delete(world)

        assert result.success is True
        world.asset_table.delete_item.assert_called()
        assert _asset_rows(world.table) == []
        for row in (running, queued, ready):
            assert _row(world, row) is None
        assert _versions(world.s3, ASSET_PREFIX) == []
        assert _uploads(world.s3, ASSET_PREFIX) == []
        assert world.sfn.started == []

    def test_an_unreadable_job_index_removes_nothing_and_keeps_the_asset(self, world):
        _seed(world)
        before = _versions(world.s3, ASSET_PREFIX)
        world.faulty_table.deny_query = True

        with pytest.raises(world.m.VAMSGeneralErrorResponse):
            _delete(world)

        world.asset_table.delete_item.assert_not_called()
        assert len(_asset_rows(world.table)) == 3
        assert sorted(_versions(world.s3, ASSET_PREFIX)) == sorted(before)


@pytest.mark.unit
class TestDeleteAssetDownloadsBounds:

    def test_the_asset_index_is_read_to_exhaustion(self):
        rows = [{"userId": f"u{i}", "requestId": zd.new_request_id(), "databaseId": DB, "assetId": ASSET,
                 "status": zd.STATUS_SUCCEEDED} for i in range(3)]
        pager = Pager({"Items": rows[:2], "LastEvaluatedKey": {"assetKey": f"{DB}#{ASSET}", "userId": "u1",
                                                               "requestId": rows[1]["requestId"]}},
                      {"Items": rows[2:]}, name="AssetIndex query")
        table = MagicMock()
        table.query.side_effect = pager
        s3 = MagicMock()

        result = zd.delete_asset_downloads(table, s3, AUX, DB, ASSET)

        pager.assert_paged_to_exhaustion()
        assert {call.kwargs["IndexName"] for call in table.query.call_args_list} == {zd.ASSET_INDEX}
        deleted = {c.kwargs["Key"]["userId"] for c in table.delete_item.call_args_list}
        assert deleted == {"u0", "u1", "u2"} and result["jobs"] == 3

    def test_the_prefix_is_exactly_one_assets(self):
        assert zd.asset_downloads_prefix(DB, ASSET) == ASSET_PREFIX
        for prefix in (zd.PREPARED_DOWNLOADS_PREFIX, f"{zd.PREPARED_DOWNLOADS_PREFIX}{DB}/",
                       f"{zd.PREPARED_DOWNLOADS_PREFIX}{DB}//", f"{DB}/{ASSET}/",
                       zd.request_prefix(DB, ASSET, "alice", zd.new_request_id())):
            with pytest.raises(ValueError):
                zd._require_asset_prefix(prefix)

    def test_a_blank_asset_id_touches_nothing(self):
        table, s3 = MagicMock(), MagicMock()

        with pytest.raises(ValueError):
            zd.delete_asset_downloads(table, s3, AUX, DB, "")

        assert table.mock_calls == [] and s3.mock_calls == []
