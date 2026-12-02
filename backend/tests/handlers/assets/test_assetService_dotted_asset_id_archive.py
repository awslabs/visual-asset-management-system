# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An asset whose id holds two dots in a row is archived, unarchived and cleaned up (#2184).

The shared asset ID rule admits an id such as ``..vp2089`` or ``a..b``, so an earlier release could create one,
and its location is ``..vp2089/`` or ``{prefix}/..vp2089/``. The location models check keys VAMS wrote and refuse
only a ``..`` path segment, so such a location is valid while ``../x`` and ``a/../b`` are not. An archive, an
unarchive or a permanent delete of an asset whose stored location the models refuse answers an error with
nothing changed; none of them reports success with the files left as they were.

The archive and unarchive run against a versioned moto bucket, so the delete markers are the ones Amazon S3
writes and removes.
"""

from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from tests.handlers.assets.test_assetService_history import _asset, _load

BUCKET = "vams-test-assets"
INVALID_LOCATION_MESSAGE = ("The asset's storage location is not valid, so its files cannot be changed. "
                            "Nothing was changed.")
TRAVERSAL_MESSAGE = "Key cannot contain path traversal sequences"
LOCATION_MODELS = ["AssetLocationModel", "AssetPreviewLocationModel"]
STORED_KEYS = ["..vp2089/", "db/..vp2089/", "a..b/", "db/a..b/model.glb", "..vp2089/sub/x.glb", "...x/"]
TRAVERSAL_KEYS = ["../x", "a/../b", "..", "a/..", "a/../", "../"]
TWO_DOT_ASSETS = [("..vp2089", "..vp2089/"), ("a..b", "proj/a..b/")]


class _HistoryTable:
    """The file version history table's put and its DatabaseIdAssetIdIndex query, in memory."""

    def __init__(self):
        self.items = []

    def put_item(self, Item, **_):
        self.items.append(dict(Item))

    def query(self, KeyConditionExpression, **_):
        value = KeyConditionExpression.get_expression()["values"][1]
        return {"Items": [item for item in self.items if item["databaseId:assetId"] == value]}


def _versioned_bucket():
    client = boto3.client("s3", region_name="us-east-1")
    client.create_bucket(Bucket=BUCKET)
    client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    return client


def _latest_delete_markers(client, prefix):
    listing = client.list_object_versions(Bucket=BUCKET, Prefix=prefix)
    return sorted(marker["Key"] for marker in listing.get("DeleteMarkers", []) if marker["IsLatest"])


def _wire_routes(m, monkeypatch, row, s3_client=None):
    """assetService over one stored asset row (`stored["row"]`, replaced by each whole-row put)."""
    stored = {"row": dict(row)}
    asset_table = MagicMock()
    asset_table.get_item.side_effect = lambda Key, **_: (
        {"Item": dict(stored["row"])} if Key["databaseId"] == stored["row"]["databaseId"] else {})
    asset_table.put_item.side_effect = lambda Item, **_: stored.update(row=dict(Item))
    db_table = MagicMock()
    db_table.get_item.return_value = {"Item": {"databaseId": "db1"}}
    history = _HistoryTable()
    for name, value in {
        "asset_table": asset_table, "db_table": db_table, "s3": s3_client or MagicMock(),
        "asset_file_version_history_table": history,
        "authorize_single_asset": MagicMock(return_value=True),
        "get_asset_bucket_details": MagicMock(return_value={"bucketName": BUCKET}),
        "nested_locations_for": MagicMock(return_value=None),
        "unarchive_conflicts": MagicMock(return_value=[]),
        "write_asset_history_record": MagicMock(), "send_subscription_email": MagicMock(),
        "update_asset_count": MagicMock(), "MAX_PARALLEL_S3_WORKERS": 1,
    }.items():
        monkeypatch.setattr(m, name, value)
    return stored, asset_table


@pytest.mark.unit
class TestTheLocationModels:
    @pytest.mark.parametrize("model", LOCATION_MODELS)
    @pytest.mark.parametrize("key", STORED_KEYS)
    def test_a_name_with_two_dots_in_a_row_is_a_valid_stored_key(self, model, key):
        m = _load()
        assert getattr(m, model)(Key=key).Key == key

    @pytest.mark.parametrize("model", LOCATION_MODELS)
    @pytest.mark.parametrize("key", TRAVERSAL_KEYS)
    def test_a_dot_dot_segment_is_refused(self, model, key):
        m = _load()
        with pytest.raises(m.ValidationError) as excinfo:
            getattr(m, model)(Key=key)
        assert TRAVERSAL_MESSAGE in str(excinfo.value)

    def test_the_asset_response_carries_such_a_location(self):
        """The GET body validates as the response model, not as the stored-record fallback."""
        m = _load()
        record = _asset(aid="..vp2089", assetLocation={"Key": "..vp2089/"},
                        previewLocation={"Key": "previews/..vp2089/p.png"})
        body = m.AssetResponseModel(**record).dict()
        assert body["assetLocation"] == {"Key": "..vp2089/"}
        assert body["previewLocation"] == {"Key": "previews/..vp2089/p.png"}


@pytest.mark.unit
class TestArchiveAndUnarchiveOfATwoDotAsset:
    @pytest.mark.parametrize("asset_id,location", TWO_DOT_ASSETS, ids=["leading-dots", "inner-dots"])
    def test_archive_writes_the_delete_markers_and_unarchive_removes_them(self, asset_id, location, monkeypatch):
        m = _load()
        with mock_aws():
            client = _versioned_bucket()
            files = [f"{location}model.glb", f"{location}sub/part.obj"]
            for key in files:
                client.put_object(Bucket=BUCKET, Key=key, Body=b"x")
            client.put_object(Bucket=BUCKET, Key="neighbour/keep.txt", Body=b"x")
            stored, _ = _wire_routes(m, monkeypatch, _asset(aid=asset_id, assetLocation={"Key": location}), client)

            archived = m.archive_asset("db1", asset_id, MagicMock(reason=None), {"tokens": ["u1"]})

            assert archived.success and archived.operation == "archive"
            assert _latest_delete_markers(client, location) == sorted(files)
            assert _latest_delete_markers(client, "neighbour/") == []
            assert stored["row"]["databaseId"] == "db1#deleted"

            unarchived = m.unarchive_asset("db1", asset_id, MagicMock(reason=None, unarchiveFiles=True),
                                           {"tokens": ["u1"]})

            assert unarchived.success and "2 file(s)" in unarchived.message
            assert _latest_delete_markers(client, location) == []
            assert stored["row"]["databaseId"] == "db1"

    def test_the_preview_is_archived_and_restored(self, monkeypatch):
        m = _load()
        with mock_aws():
            client = _versioned_bucket()
            client.put_object(Bucket=BUCKET, Key="..vp2089/model.glb", Body=b"x")
            client.put_object(Bucket=BUCKET, Key="previews/..vp2089/p.png", Body=b"x")
            row = _asset(aid="..vp2089", assetLocation={"Key": "..vp2089/"},
                         previewLocation={"Key": "previews/..vp2089/p.png"})
            _wire_routes(m, monkeypatch, row, client)

            m.archive_asset("db1", "..vp2089", MagicMock(reason=None), {"tokens": ["u1"]})
            assert _latest_delete_markers(client, "previews/") == ["previews/..vp2089/p.png"]

            m.unarchive_asset("db1", "..vp2089", MagicMock(reason=None, unarchiveFiles=True), {"tokens": ["u1"]})
            assert _latest_delete_markers(client, "previews/") == []

    def test_the_auxiliary_files_are_deleted(self, monkeypatch):
        m = _load()
        with mock_aws():
            client = _versioned_bucket()
            client.put_object(Bucket=BUCKET, Key="db1/..vp2089/model.glb/thumb.png", Body=b"x")
            monkeypatch.setattr(m, "s3", client)
            monkeypatch.setattr(m, "s3_assetAuxiliary_bucket", BUCKET)

            m.delete_assetAuxiliary_files("db1", {"Key": "..vp2089/"})

            listing = client.list_object_versions(Bucket=BUCKET, Prefix="db1/")
            assert listing.get("Versions", []) == [] and listing.get("DeleteMarkers", []) == []


@pytest.mark.unit
class TestAnInvalidStoredLocationIsAnError:
    """Each helper that once logged and returned now raises, so the route answers 400."""

    @pytest.mark.parametrize("helper,args", [
        ("archive_multi_assetFiles", ({"Key": "a/../b/"}, BUCKET, "db1", "a1", "u1")),
        ("unarchive_multi_assetFiles", ({"Key": "a/../b/"}, BUCKET, "db1", "a1", "u1")),
        ("archive_file_preview", ({"Key": "previews/../p.png"}, BUCKET)),
        ("unarchive_file_preview", ({"Key": "previews/../p.png"}, BUCKET)),
        ("delete_assetAuxiliary_files", ("db1", {"Key": "a/../b/"})),
    ])
    @pytest.mark.parametrize("bad", ["traversal", "empty-key", "not-a-location"])
    def test_the_helper_raises(self, helper, args, bad, monkeypatch):
        m = _load()
        s3 = MagicMock()
        monkeypatch.setattr(m, "s3", s3)
        location_index = 1 if helper == "delete_assetAuxiliary_files" else 0
        args = list(args)
        if bad == "empty-key":
            args[location_index] = {"Key": ""}
        elif bad == "not-a-location":
            args[location_index] = "a1/"
        with pytest.raises(m.VAMSGeneralErrorResponse) as excinfo:
            getattr(m, helper)(*args)
        assert excinfo.value.user_message == INVALID_LOCATION_MESSAGE
        assert s3.method_calls == []

    @pytest.mark.parametrize("helper", ["archive_multi_assetFiles", "unarchive_multi_assetFiles",
                                        "archive_file_preview", "unarchive_file_preview"])
    def test_control_no_location_is_nothing_to_do(self, helper, monkeypatch):
        m = _load()
        s3 = MagicMock()
        monkeypatch.setattr(m, "s3", s3)
        getattr(m, helper)(None, BUCKET)
        assert s3.method_calls == []

    @pytest.mark.parametrize("field,value", [
        ("assetLocation", {"Key": "a/../b/"}),
        ("previewLocation", {"Key": "previews/../p.png"}),
    ])
    def test_archive_answers_the_error_with_nothing_changed(self, field, value, monkeypatch):
        m = _load()
        row = _asset(previewLocation={"Key": "previews/a1/p.png"})
        row[field] = value
        stored, asset_table = _wire_routes(m, monkeypatch, row)

        with pytest.raises(m.VAMSGeneralErrorResponse) as excinfo:
            m.archive_asset("db1", "a1", MagicMock(reason=None), {"tokens": ["u1"]})

        assert excinfo.value.user_message == INVALID_LOCATION_MESSAGE
        assert m.s3.method_calls == []
        asset_table.put_item.assert_not_called()
        asset_table.delete_item.assert_not_called()
        assert stored["row"]["databaseId"] == "db1"

    @pytest.mark.parametrize("field,value", [
        ("assetLocation", {"Key": "a/../b/"}),
        ("previewLocation", {"Key": "previews/../p.png"}),
    ])
    def test_unarchive_with_files_answers_the_error_with_nothing_changed(self, field, value, monkeypatch):
        m = _load()
        row = _asset(db="db1#deleted", status="archived", previewLocation={"Key": "previews/a1/p.png"})
        row[field] = value
        stored, asset_table = _wire_routes(m, monkeypatch, row)

        with pytest.raises(m.VAMSGeneralErrorResponse) as excinfo:
            m.unarchive_asset("db1", "a1", MagicMock(reason=None, unarchiveFiles=True), {"tokens": ["u1"]})

        assert excinfo.value.user_message == INVALID_LOCATION_MESSAGE
        assert m.s3.method_calls == []
        asset_table.put_item.assert_not_called()
        asset_table.delete_item.assert_not_called()
        assert stored["row"]["databaseId"] == "db1#deleted"

    def test_control_unarchive_without_files_does_not_read_the_location(self, monkeypatch):
        m = _load()
        row = _asset(db="db1#deleted", status="archived", assetLocation={"Key": "a/../b/"})
        stored, _ = _wire_routes(m, monkeypatch, row)

        m.unarchive_asset("db1", "a1", MagicMock(reason=None, unarchiveFiles=False), {"tokens": ["u1"]})

        assert stored["row"]["databaseId"] == "db1"
        assert m.s3.method_calls == []

    def test_permanent_delete_answers_the_error_before_anything_is_deleted(self, monkeypatch):
        m = _load()
        row = _asset(assetLocation={"Key": "a/../b/"})
        _, asset_table = _wire_routes(m, monkeypatch, row)
        for name in ("delete_s3_prefix_all_versions", "delete_moved_source_versions",
                     "delete_asset_metadata_for_permanent_deletion"):
            monkeypatch.setattr(m, name, MagicMock(return_value=[]))
        monkeypatch.setattr(m, "sns_client", MagicMock())

        with pytest.raises(m.VAMSGeneralErrorResponse) as excinfo:
            m.delete_asset_permanent("db1", "a1", MagicMock(confirmPermanentDelete=True), {"tokens": ["u1"]})

        assert excinfo.value.user_message == INVALID_LOCATION_MESSAGE
        m.delete_moved_source_versions.assert_not_called()
        m.delete_s3_prefix_all_versions.assert_not_called()
        m.delete_asset_metadata_for_permanent_deletion.assert_not_called()
        asset_table.delete_item.assert_not_called()
        assert m.s3.method_calls == []
