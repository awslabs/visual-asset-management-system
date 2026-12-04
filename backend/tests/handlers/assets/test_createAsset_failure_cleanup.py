# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A failed asset create removes the folder marker it wrote, so the asset ID is free again (#1385).

The create writes the folder marker (`{prefix}{assetId}/`), then the initial version record, then the asset row.
A failure after the marker left it behind, and the version-aware occupancy check (`check_s3_prefix_exists`)
then refused the same ID on every retry. The marker is now removed by its VersionId (no delete marker is left;
a plain delete on an unversioned bucket) together with the version record, and the original error goes on.
When the create lost a race to an asset that now owns the ID, neither the version record nor an unversioned
marker is touched.
"""

from unittest.mock import MagicMock

import pytest

from tests.handlers.assets.test_createAsset_conditional_put import _load as _load_fresh
from tests.handlers.assets.test_createAsset_history import _load


def _request(m):
    return m.CreateAssetRequestModel(
        databaseId="testdb1", assetName="Asset One", description="test description", isDistributable=True,
        tags=[])


def _prepare(m, marker_version="marker-v1", save_error=None, version_error=None):
    m.asset_table = MagicMock()
    m.asset_table.get_item.return_value = {}
    m.database_table = MagicMock()
    m.database_table.get_item.return_value = {"Item": {"databaseId": "testdb1"}}
    m.validate_tags_exist = MagicMock(return_value=True)
    m.verify_all_required_tags_satisfied = MagicMock(return_value=True)
    m.get_default_bucket_details = MagicMock(return_value={
        "bucketId": "b1", "bucketName": "bucket", "baseAssetsPrefix": ""})
    m.check_s3_prefix_exists = MagicMock(return_value=False)
    m.create_prefix_folder = MagicMock(return_value=marker_version)
    m.s3_client = MagicMock()
    versions_table = MagicMock()
    m.dynamodb = MagicMock()
    m.dynamodb.Table.return_value = versions_table
    m.create_initial_version_record = MagicMock(return_value="0", side_effect=version_error)
    m.save_asset_details = MagicMock(side_effect=save_error)
    m.update_asset_count = MagicMock()
    m.write_asset_history_record = MagicMock()
    return versions_table


@pytest.mark.unit
class TestFailedCreateRemovesItsMarker:
    def test_a_failed_save_removes_the_marker_by_version_and_the_version_record(self):
        m = _load()
        versions = _prepare(m, save_error=m.VAMSGeneralErrorResponse("Error saving asset."))
        with pytest.raises(m.VAMSGeneralErrorResponse, match="Error saving asset"):
            m.create_asset(_request(m), {"tokens": ["u"]}, False)

        call = m.s3_client.delete_object.call_args.kwargs
        assert call["VersionId"] == "marker-v1" and call["Bucket"] == "bucket" and call["Key"].endswith("/")
        versions.delete_item.assert_called_once()
        assert versions.delete_item.call_args.kwargs["Key"]["assetVersionId"] == "0"

    def test_a_failed_version_record_removes_the_marker(self):
        m = _load()
        _prepare(m, version_error=RuntimeError("throttled"))
        with pytest.raises(RuntimeError):
            m.create_asset(_request(m), {"tokens": ["u"]}, False)
        assert m.s3_client.delete_object.call_args.kwargs["VersionId"] == "marker-v1"

    def test_an_unversioned_bucket_gets_a_plain_delete(self):
        m = _load()
        _prepare(m, marker_version="", save_error=m.VAMSGeneralErrorResponse("Error saving asset."))
        with pytest.raises(m.VAMSGeneralErrorResponse):
            m.create_asset(_request(m), {"tokens": ["u"]}, False)
        assert "VersionId" not in m.s3_client.delete_object.call_args.kwargs

    def test_a_create_that_lost_the_race_keeps_the_other_assets_records(self):
        m = _load()
        versions = _prepare(m, marker_version="", save_error=m.VAMSGeneralErrorResponse(
            "Asset with specified ID already exists"))
        with pytest.raises(m.VAMSGeneralErrorResponse, match="already exists"):
            m.create_asset(_request(m), {"tokens": ["u"]}, False)
        m.s3_client.delete_object.assert_not_called()
        versions.delete_item.assert_not_called()

    def test_a_failed_cleanup_does_not_replace_the_original_error(self):
        m = _load()
        _prepare(m, save_error=m.VAMSGeneralErrorResponse("Error saving asset."))
        m.s3_client.delete_object.side_effect = RuntimeError("denied")
        with pytest.raises(m.VAMSGeneralErrorResponse, match="Error saving asset"):
            m.create_asset(_request(m), {"tokens": ["u"]}, False)

    def test_a_create_on_an_existing_key_writes_no_marker_and_removes_none(self):
        m = _load()
        _prepare(m, save_error=m.VAMSGeneralErrorResponse("Error saving asset."))
        m.check_s3_prefix_exists = MagicMock(return_value=True)
        m.assert_existing_key_not_owned = MagicMock()
        with pytest.raises(m.VAMSGeneralErrorResponse):
            m.create_asset(_request(m), {"tokens": ["SYSTEM_USER"]}, True)
        m.create_prefix_folder.assert_not_called()
        m.s3_client.delete_object.assert_not_called()

    def test_the_marker_helper_returns_the_version_it_wrote(self):
        m = _load_fresh(fresh=True)
        m.s3_client = MagicMock()
        m.s3_client.put_object.return_value = {"VersionId": "v9"}
        assert m.create_prefix_folder("bucket", "p/a/", "testdb1", "a") == "v9"
        m.s3_client.put_object.return_value = {}
        assert m.create_prefix_folder("bucket", "p/a/", "testdb1", "a") == ""

    def test_a_successful_create_removes_nothing(self):
        m = _load()
        _prepare(m)
        m.create_asset(_request(m), {"tokens": ["u"]}, False)
        m.s3_client.delete_object.assert_not_called()
