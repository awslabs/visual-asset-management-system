# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An archived asset is not made live again while a live asset of the same database in ANOTHER bucket holds an
overlapping auxiliary base (#2355).

The auxiliary bucket keys preview and viewer data `{databaseId}/{file key}/` with no bucket in the key, so the
two assets would share it. The API unarchive refuses before any file, preview or record is touched, with a
message that names neither the other asset nor its bucket. Bucket sync does not restore such an asset for a file
written into its folder either: the record goes to the rejected-record queue. An archived holder does not count,
another database does not count, and before the location index is ready both go ahead as before.
"""

import json
import sys
from unittest.mock import MagicMock

import pytest

from tests.common.fileAttributionFakes import AttributionAssetTable, asset_row  # noqa: E402
from tests.handlers.assets.test_assetService_unarchive_deleted_database import _request  # noqa: E402
from tests.handlers.assets.test_assetService_history import _load as _load_service  # noqa: E402
from tests.handlers.indexing import test_sqsBucketSync_location_attribution as bs  # noqa: E402
from tests.handlers.indexing.test_sqsBucketSync_location_attribution import _restore_module_attrs  # noqa: E402,F401

al = sys.modules['common.assetLocations']
aux = sys.modules['common.auxBaseCollisions']

BUCKET = "bucket-1"
OTHER_BUCKET = "bucket-two"
LOCATION = "p/shared/"
ARCHIVED = {**asset_row("db1", "asset-1", "b1", LOCATION, BUCKET, archived=True), "assetName": "N1",
            "status": "archived"}


class _Table(AttributionAssetTable):
    def __init__(self, rows, page_size=None):
        super().__init__(rows, page_size=page_size)
        self.put_item = MagicMock()
        self.delete_item = MagicMock()


@pytest.fixture(autouse=True)
def _ready(monkeypatch):
    bs._load()
    monkeypatch.setattr(al, "index_ready", lambda name: True)
    monkeypatch.setattr(aux, "index_ready", lambda name: True)
    yield


@pytest.fixture
def svc(monkeypatch):
    m = _load_service()
    monkeypatch.setattr(m, "db_table", MagicMock())
    m.db_table.get_item.return_value = {"Item": {"databaseId": "db1"}}
    monkeypatch.setattr(m, "get_asset_bucket_details", MagicMock(return_value={"bucketName": BUCKET}))
    monkeypatch.setattr(m, "buckets_table", MagicMock())
    m.buckets_table.scan.return_value = {"Items": [{"bucketName": BUCKET}, {"bucketName": OTHER_BUCKET}]}
    for name in ("unarchive_multi_assetFiles", "unarchive_file_preview", "write_asset_history_record",
                 "update_asset_count", "send_subscription_email"):
        monkeypatch.setattr(m, name, MagicMock(return_value=0))
    monkeypatch.setattr(m, "claims_and_roles", {"tokens": ["u1"]})

    def wire(*others):
        monkeypatch.setattr(m, "asset_table", _Table([ARCHIVED, *others]))
        return m
    return wire


def _unarchive(m):
    return m.unarchive_asset("db1", "asset-1", _request(m, unarchiveFiles=True), {"tokens": ["u1"]})


def _holder(location, database="db1", archived=False, asset_id="holder-1"):
    return asset_row(database, asset_id, "b2", location, OTHER_BUCKET, archived=archived)


@pytest.mark.unit
class TestTheApiUnarchive:
    @pytest.mark.parametrize("held", [LOCATION, "p/", "p/shared/x/", "p/shared/x.glb"],
                             ids=["equal", "folder-above", "nested", "file-inside"])
    def test_an_overlapping_live_holder_in_another_bucket_refuses_it_before_any_write(self, svc, held):
        m = svc(_holder(held))
        with pytest.raises(m.VAMSGeneralErrorResponse) as refused:
            _unarchive(m)
        assert str(refused.value).endswith(": " + aux.AUX_OVERLAP_MESSAGE)
        for leak in ("holder-1", OTHER_BUCKET):
            assert leak not in str(refused.value)
        m.unarchive_multi_assetFiles.assert_not_called()
        m.unarchive_file_preview.assert_not_called()
        m.asset_table.put_item.assert_not_called()
        m.asset_table.delete_item.assert_not_called()
        m.write_asset_history_record.assert_not_called()

    def test_an_archived_holder_another_database_or_a_neighbour_does_not_refuse_it(self, svc):
        m = svc(_holder(LOCATION, archived=True, asset_id="h-archived"),
                _holder(LOCATION, database="db2", asset_id="h-other-db"),
                _holder("p/shared-old/", asset_id="h-neighbour"))
        assert _unarchive(m).success is True
        m.asset_table.put_item.assert_called_once()

    @pytest.mark.parametrize("first", [
        dict(database="db1", archived=True, asset_id="h-archived"),
        dict(database="db2", asset_id="h-other-db"),
    ], ids=["archived-row-first", "another-database-first"])
    def test_a_row_it_does_not_count_that_sorts_first_does_not_hide_a_live_holder(self, svc, first):
        m = svc(_holder(LOCATION + "a/", **first), _holder(LOCATION + "b/"))
        with pytest.raises(m.VAMSGeneralErrorResponse) as refused:
            _unarchive(m)
        assert str(refused.value).endswith(": " + aux.AUX_OVERLAP_MESSAGE)
        m.asset_table.put_item.assert_not_called()
        m.unarchive_multi_assetFiles.assert_not_called()

    def test_rows_it_does_not_count_under_the_location_do_not_refuse_it(self, svc):
        m = svc(_holder(LOCATION + "a/", database="db2", asset_id="h-other-db"),
                _holder(LOCATION + "b/", archived=True, asset_id="h-archived"))
        assert _unarchive(m).success is True

    def test_a_bucket_past_the_bound_is_skipped_and_the_next_buckets_holder_refuses_it(self, svc, monkeypatch):
        monkeypatch.setattr(al, "AUX_OVERLAP_PAGE_SIZE", 2, raising=False)
        crowd = [asset_row("db2", f"o-{i}", "b3", f"{LOCATION}{i}/", "a-other") for i in range(10, 22)]
        m = svc(*crowd, _holder(LOCATION))
        m.buckets_table.scan.return_value = {"Items": [{"bucketName": n} for n in (BUCKET, "a-other", OTHER_BUCKET)]}
        with pytest.raises(m.VAMSGeneralErrorResponse) as refused:
            _unarchive(m)
        assert str(refused.value).endswith(": " + aux.AUX_OVERLAP_MESSAGE)
        m.asset_table.put_item.assert_not_called()
        m.unarchive_multi_assetFiles.assert_not_called()

    def test_a_bucket_past_the_bound_alone_does_not_refuse_it(self, svc, monkeypatch):
        monkeypatch.setattr(al, "AUX_OVERLAP_PAGE_SIZE", 2, raising=False)
        crowd = [asset_row("db2", f"o-{i}", "b3", f"{LOCATION}{i}/", "a-other") for i in range(10, 22)]
        m = svc(*crowd)
        m.buckets_table.scan.return_value = {"Items": [{"bucketName": n} for n in (BUCKET, "a-other", OTHER_BUCKET)]}
        assert _unarchive(m).success is True

    def test_before_the_index_is_ready_it_unarchives_as_before(self, svc, monkeypatch):
        monkeypatch.setattr(aux, "index_ready", lambda name: False)
        m = svc(_holder(LOCATION))
        assert _unarchive(m).success is True


class _SyncTable(AttributionAssetTable):
    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        mock = MagicMock(name=name)
        setattr(self, name, mock)
        return mock


def _rejected(m):
    return [json.loads(c.kwargs["MessageBody"]) for c in m.sqs_client.send_message.call_args_list]


@pytest.mark.unit
class TestBucketSyncDoesNotRestoreIt:
    ARCHIVED_ENTRY = bs._entry(database_id="db1#deleted", asset_id="owner-1", location="projects/alpha/")

    def _run(self, rows, buckets=(OTHER_BUCKET,)):
        m = bs._load()
        bs._wire(m, resolve=[bs._found(self.ARCHIVED_ENTRY)], ready=True)
        m.dynamodb.Table.return_value = _SyncTable(
            [asset_row("db1", "owner-1", "bucket-1", "projects/alpha/", bs.BUCKET, archived=True), *rows])
        m.dynamodb.Table.return_value.scan = MagicMock(
            return_value={"Items": [{"bucketName": n} for n in (bs.BUCKET, *buckets)]})
        aux_calls = MagicMock()
        real = aux.assert_no_cross_bucket_aux_overlap
        aux_calls.side_effect = lambda table, buckets, *a, **k: real(table, buckets, *a, **k)
        m.assert_no_cross_bucket_aux_overlap = aux_calls
        response = m.lambda_handler_created({"Records": [bs._sqs("msg-1", bs._record("projects/alpha/x.glb"))]},
                                            MagicMock())
        return m, response

    def test_a_live_overlapping_holder_in_another_bucket_sends_the_record_to_the_rejected_queue(self):
        holder = asset_row("db1", "holder-1", "b2", "projects/alpha/inner/", OTHER_BUCKET)
        m, response = self._run([holder])
        assert response["batchItemFailures"] == []
        m.restore_archived_asset.assert_not_called()
        [message] = _rejected(m)
        assert message["reason"] == "archivedOwnerLocationInUse" and message["key"] == "projects/alpha/x.glb"
        assert bs._history_rows(m) == [] and bs._tagged(m) == []

    @pytest.mark.parametrize("database, archived", [("db2", False), ("db1", True)],
                             ids=["another-database-first", "archived-row-first"])
    def test_a_row_it_does_not_count_that_sorts_first_does_not_hide_a_live_holder(self, database, archived):
        first = asset_row(database, "first-1", "b2", "projects/alpha/a/", OTHER_BUCKET, archived=archived)
        holder = asset_row("db1", "holder-1", "b2", "projects/alpha/b/", OTHER_BUCKET)
        m, response = self._run([first, holder])
        assert response["batchItemFailures"] == []
        m.restore_archived_asset.assert_not_called()
        [message] = _rejected(m)
        assert message["reason"] == "archivedOwnerLocationInUse" and message["key"] == "projects/alpha/x.glb"

    def test_control_rows_it_does_not_count_under_the_location_do_not_stop_the_restore(self):
        rows = [asset_row("db2", "first-1", "b2", "projects/alpha/a/", OTHER_BUCKET),
                asset_row("db1", "gone-1", "b2", "projects/alpha/b/", OTHER_BUCKET, archived=True)]
        m, _ = self._run(rows)
        assert m.restore_archived_asset.call_args.args[:2] == ("bucket-1", "owner-1")
        assert _rejected(m) == []

    def test_a_bucket_past_the_bound_is_skipped_and_the_next_buckets_holder_stops_the_restore(self, monkeypatch):
        monkeypatch.setattr(al, "AUX_OVERLAP_PAGE_SIZE", 2, raising=False)
        crowd = [asset_row("db2", f"o-{i}", "b3", f"projects/alpha/{i}/", "a-other") for i in range(10, 22)]
        holder = asset_row("db1", "holder-1", "b2", "projects/alpha/", OTHER_BUCKET)
        m, response = self._run([*crowd, holder], buckets=("a-other", OTHER_BUCKET))
        assert response["batchItemFailures"] == []
        m.restore_archived_asset.assert_not_called()
        [message] = _rejected(m)
        assert message["reason"] == "archivedOwnerLocationInUse" and message["key"] == "projects/alpha/x.glb"

    def test_control_a_bucket_past_the_bound_alone_does_not_stop_the_restore(self, monkeypatch):
        monkeypatch.setattr(al, "AUX_OVERLAP_PAGE_SIZE", 2, raising=False)
        crowd = [asset_row("db2", f"o-{i}", "b3", f"projects/alpha/{i}/", "a-other") for i in range(10, 22)]
        m, _ = self._run(crowd, buckets=("a-other", OTHER_BUCKET))
        assert m.restore_archived_asset.call_args.args[:2] == ("bucket-1", "owner-1")
        assert _rejected(m) == []

    def test_control_another_database_holder_does_not_stop_the_restore(self):
        holder = asset_row("db2", "holder-1", "b2", "projects/alpha/", OTHER_BUCKET)
        m, _ = self._run([holder])
        assert m.restore_archived_asset.call_args.args[:2] == ("bucket-1", "owner-1")
        assert _rejected(m) == []
