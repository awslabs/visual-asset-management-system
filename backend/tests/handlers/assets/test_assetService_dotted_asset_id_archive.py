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

    @pytest.mark.parametrize("asset_id,location", TWO_DOT_ASSETS, ids=["leading-dots", "inner-dots"])
    def test_permanent_delete_removes_the_files_records_and_auxiliary_data(self, asset_id, location, monkeypatch):
        m = _load()
        real_delete_auxiliary_files = m.delete_assetAuxiliary_files
        with mock_aws():
            client = _versioned_bucket()
            aux_key = f"db1/{location.strip('/')}/model.glb/thumb.png"
            client.put_object(Bucket=BUCKET, Key=aux_key, Body=b"x")
            client.put_object(Bucket=BUCKET, Key="db1/neighbour/keep.png", Body=b"x")
            _, asset_table = _wire_routes(m, monkeypatch, _asset(aid=asset_id, assetLocation={"Key": location}), client)
            _wire_permanent_delete(m, monkeypatch)
            monkeypatch.setattr(m, "delete_assetAuxiliary_files", real_delete_auxiliary_files)
            monkeypatch.setattr(m, "s3_assetAuxiliary_bucket", BUCKET)

            deleted = m.delete_asset_permanent("db1", asset_id, MagicMock(confirmPermanentDelete=True),
                                               {"tokens": ["u1"]})

            assert deleted.success and deleted.operation == "delete"
            assert [call.args[1] for call in m.delete_s3_prefix_all_versions.call_args_list] == [location]
            assert {call.kwargs["Key"]["databaseId"] for call in asset_table.delete_item.call_args_list} == {
                "db1", "db1#deleted"}
            assert {call.kwargs["Key"]["assetId"] for call in asset_table.delete_item.call_args_list} == {asset_id}
            remaining = client.list_object_versions(Bucket=BUCKET, Prefix="db1/")
            assert [v["Key"] for v in remaining.get("Versions", [])] == ["db1/neighbour/keep.png"]
            assert remaining.get("DeleteMarkers", []) == []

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
    @pytest.mark.parametrize("bad", ["traversal", "not-a-location"])
    def test_the_helper_raises(self, helper, args, bad, monkeypatch):
        m = _load()
        s3 = MagicMock()
        monkeypatch.setattr(m, "s3", s3)
        location_index = 1 if helper == "delete_assetAuxiliary_files" else 0
        args = list(args)
        if bad == "not-a-location":
            args[location_index] = "a1/"
        with pytest.raises(m.VAMSGeneralErrorResponse) as excinfo:
            getattr(m, helper)(*args)
        assert excinfo.value.user_message == INVALID_LOCATION_MESSAGE
        assert s3.method_calls == []

    @pytest.mark.parametrize("helper,location_index", [
        ("archive_multi_assetFiles", 0), ("unarchive_multi_assetFiles", 0),
        ("archive_file_preview", 0), ("unarchive_file_preview", 0), ("delete_assetAuxiliary_files", 1),
    ])
    @pytest.mark.parametrize("location", [None, {"Key": ""}, {"Key": None}, {}],
                             ids=["none", "empty-key", "null-key", "no-key"])
    def test_control_no_location_is_nothing_to_do(self, helper, location_index, location, monkeypatch):
        """Earlier releases stored `{"Key": ""}` for an asset without a preview: no location, not an error."""
        m = _load()
        s3 = MagicMock()
        monkeypatch.setattr(m, "s3", s3)
        args = ["db1", BUCKET] if location_index == 1 else [None, BUCKET]
        args[location_index] = location
        getattr(m, helper)(*args)
        assert s3.method_calls == []

    def test_the_refusal_log_names_the_asset(self, monkeypatch):
        m = _load()
        logger = MagicMock()
        monkeypatch.setattr(m, "logger", logger)
        with pytest.raises(m.VAMSGeneralErrorResponse):
            m.stored_location_model({"Key": "a/../b/"}, m.AssetLocationModel, "db1", "a1")
        assert "asset db1:a1" in logger.error.call_args.args[0]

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


def _wire_permanent_delete(m, monkeypatch):
    """The permanent delete's other stores, recorded or switched off (as in test_assetService_history)."""
    for name, value in {
        "delete_s3_prefix_all_versions": MagicMock(return_value=[]),
        "delete_moved_source_versions": MagicMock(return_value=[]),
        "delete_assetAuxiliary_files": MagicMock(),
        "delete_asset_metadata_for_permanent_deletion": MagicMock(),
        "sns_client": MagicMock(), "subscription_table": MagicMock(), "asset_links_table": None,
        "asset_upload_table": None, "comment_table": None, "versions_table": None,
        "asset_versions_files_table": None, "asset_file_metadata_versions_table": None,
    }.items():
        monkeypatch.setattr(m, name, value)


@pytest.mark.unit
class TestAnEmptyStoredKeyIsNoLocation:
    """[in-dev D1] Earlier releases stored `{"Key": ""}` (workflow output wrote it for an asset without a
    preview). An empty key is no location, so the archive, the unarchive with files and the permanent delete
    proceed as for an asset without that attribute."""

    def test_archive_with_an_empty_preview_key_archives_the_files(self, monkeypatch):
        m = _load()
        with mock_aws():
            client = _versioned_bucket()
            client.put_object(Bucket=BUCKET, Key="a1/model.glb", Body=b"x")
            stored, _ = _wire_routes(m, monkeypatch, _asset(previewLocation={"Key": ""}), client)

            archived = m.archive_asset("db1", "a1", MagicMock(reason=None), {"tokens": ["u1"]})

            assert archived.success
            assert _latest_delete_markers(client, "a1/") == ["a1/model.glb"]
            assert stored["row"]["databaseId"] == "db1#deleted"

    def test_archive_with_an_empty_location_key_archives_the_preview(self, monkeypatch):
        m = _load()
        with mock_aws():
            client = _versioned_bucket()
            client.put_object(Bucket=BUCKET, Key="previews/a1/p.png", Body=b"x")
            row = _asset(assetLocation={"Key": ""}, previewLocation={"Key": "previews/a1/p.png"})
            stored, _ = _wire_routes(m, monkeypatch, row, client)

            archived = m.archive_asset("db1", "a1", MagicMock(reason=None), {"tokens": ["u1"]})

            assert archived.success
            assert _latest_delete_markers(client, "previews/") == ["previews/a1/p.png"]
            assert stored["row"]["databaseId"] == "db1#deleted"

    def test_unarchive_with_files_and_an_empty_preview_key_restores_the_files(self, monkeypatch):
        m = _load()
        with mock_aws():
            client = _versioned_bucket()
            client.put_object(Bucket=BUCKET, Key="a1/model.glb", Body=b"x")
            stored, _ = _wire_routes(m, monkeypatch, _asset(previewLocation={"Key": ""}), client)
            m.archive_asset("db1", "a1", MagicMock(reason=None), {"tokens": ["u1"]})

            unarchived = m.unarchive_asset("db1", "a1", MagicMock(reason=None, unarchiveFiles=True),
                                           {"tokens": ["u1"]})

            assert unarchived.success and "1 file(s)" in unarchived.message
            assert _latest_delete_markers(client, "a1/") == []
            assert stored["row"]["databaseId"] == "db1"

    def test_unarchive_with_files_and_an_empty_location_key_restores_the_record(self, monkeypatch):
        m = _load()
        with mock_aws():
            client = _versioned_bucket()
            row = _asset(db="db1#deleted", status="archived", assetLocation={"Key": ""},
                         previewLocation={"Key": ""})
            stored, _ = _wire_routes(m, monkeypatch, row, client)

            unarchived = m.unarchive_asset("db1", "a1", MagicMock(reason=None, unarchiveFiles=True),
                                           {"tokens": ["u1"]})

            assert unarchived.success and "0 file(s)" in unarchived.message
            assert stored["row"]["databaseId"] == "db1"

    @pytest.mark.parametrize("field", ["assetLocation", "previewLocation"])
    def test_permanent_delete_with_an_empty_key_deletes_the_asset(self, field, monkeypatch):
        m = _load()
        row = _asset(previewLocation={"Key": "previews/a1/p.png"})
        row[field] = {"Key": ""}
        _, asset_table = _wire_routes(m, monkeypatch, row)
        _wire_permanent_delete(m, monkeypatch)

        deleted = m.delete_asset_permanent("db1", "a1", MagicMock(confirmPermanentDelete=True), {"tokens": ["u1"]})

        assert deleted.success and deleted.operation == "delete"
        assert {call.kwargs["Key"]["databaseId"] for call in asset_table.delete_item.call_args_list} == {
            "db1", "db1#deleted"}
        deleted_prefixes = [call.args[1] for call in m.delete_s3_prefix_all_versions.call_args_list]
        if field == "assetLocation":
            assert deleted_prefixes == ["previews/a1/p.png"]
            m.delete_assetAuxiliary_files.assert_not_called()
        else:
            assert deleted_prefixes == ["a1/"]
            location = m.delete_assetAuxiliary_files.call_args.args[1]
            assert isinstance(location, m.AssetLocationModel) and location.Key == "a1/"
