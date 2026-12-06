# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A move or copy cannot give a file the name of a preview companion.

A download or stream of a key shaped ``{file}.previewFile.{image extension}`` is served without
reading the asset's compliance state (a quarantined asset still shows its preview images). Preview
companions are made by the preview upload and by the preview handling of a copy or move of their
base file, so the quarantine guard checks destination names: a move, rename or copy (within the
asset or to another) whose destination carries the preview marker is refused before anything is
read or written, and an ordinary destination is unchanged.
"""

import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "test-asset-file-versions-table")

from backend.backend.handlers.assets import assetFiles  # noqa: E402

CLAIMS = {"tokens": ["alice"], "roles": []}
RESERVED = "The destination file name is reserved for preview files."
PREVIEW_NAMES = ["/data.bin.previewFile.png", "/sub/data.bin.previewFile.svg", "/x.previewFile.jpg"]


@pytest.fixture
def af(monkeypatch):
    module = assetFiles
    monkeypatch.setattr(module, "get_asset_with_permissions",
                        lambda databaseId, assetId, op, claims: {"databaseId": databaseId, "assetId": assetId})
    monkeypatch.setattr(module, "validate_cross_asset_permissions", MagicMock(return_value=True))
    monkeypatch.setattr(module, "get_asset_s3_location",
                        lambda asset: ("bucket", f"{asset['databaseId']}/{asset['assetId']}/"))
    monkeypatch.setattr(module, "nested_locations_for", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "refuse_unwritable_key", MagicMock())
    monkeypatch.setattr(module, "names_own_object", MagicMock(return_value=False))
    monkeypatch.setattr(module, "validateUnallowedFileExtensionAndContentType", MagicMock(return_value=True))
    s3_client = MagicMock()
    s3_client.head_object.return_value = {}
    monkeypatch.setattr(module, "s3_client", s3_client)
    monkeypatch.setattr(module, "check_destination_file_exists", MagicMock(return_value=False))
    monkeypatch.setattr(module, "copy_s3_object", MagicMock(return_value=True))
    monkeypatch.setattr(module, "process_preview_files", MagicMock(return_value=[]))
    monkeypatch.setattr(module, "copy_auxiliary_files", MagicMock())
    monkeypatch.setattr(module, "_copy_file_metadata_to_destination", MagicMock(return_value=0))
    monkeypatch.setattr(module, "send_subscription_email", MagicMock())
    return module


@pytest.mark.unit
class TestPreviewNamedDestinationIsRefused:
    @pytest.mark.parametrize("destination", PREVIEW_NAMES)
    def test_copy_within_the_asset(self, af, destination):
        with pytest.raises(af.VAMSGeneralErrorResponse) as refused:
            af.copy_file("db1", "a1", "/data.bin", destination, None, None, CLAIMS)
        assert RESERVED in str(refused.value)
        af.copy_s3_object.assert_not_called()
        af.s3_client.head_object.assert_not_called()

    def test_copy_to_another_asset(self, af):
        with pytest.raises(af.VAMSGeneralErrorResponse) as refused:
            af.copy_file("db1", "a1", "/data.bin", "/data.bin.previewFile.png", "a2", None, CLAIMS)
        assert RESERVED in str(refused.value)
        af.copy_s3_object.assert_not_called()

    @pytest.mark.parametrize("destination", PREVIEW_NAMES)
    def test_move_and_rename(self, af, destination):
        with pytest.raises(af.VAMSGeneralErrorResponse) as refused:
            af.move_file("db1", "a1", "/data.bin", destination, CLAIMS)
        assert RESERVED in str(refused.value)
        af.s3_client.head_object.assert_not_called()

    def test_a_folder_named_with_the_marker_is_refused_too(self, af):
        with pytest.raises(af.VAMSGeneralErrorResponse) as refused:
            af.move_file("db1", "a1", "/data.bin", "/x.previewFile.png/data.bin", CLAIMS)
        assert RESERVED in str(refused.value)


@pytest.mark.unit
class TestOrdinaryDestinationsAreUnchanged:
    def test_copy_with_an_ordinary_name(self, af):
        response = af.copy_file("db1", "a1", "/data.bin", "/copy/data.bin", None, None, CLAIMS)
        assert response.success
        af.copy_s3_object.assert_called_once()


@pytest.mark.unit
class TestOnlyThePathInsideTheAssetIsChecked:
    """An asset whose own location contains the marker can still copy and move its files."""

    @pytest.fixture(autouse=True)
    def marker_location(self, af, monkeypatch):
        monkeypatch.setattr(af, "get_asset_s3_location",
                            lambda asset: ("bucket", "db1/x.previewFile.y/"))

    def test_copy_inside_such_an_asset(self, af):
        assert af.copy_file("db1", "a1", "/data.bin", "/copy/data.bin", None, None, CLAIMS).success
        af.copy_s3_object.assert_called_once()

    def test_move_inside_such_an_asset_passes_the_name_check(self, af):
        try:
            af.move_file("db1", "a1", "/data.bin", "/moved/data.bin", CLAIMS)
        except af.VAMSGeneralErrorResponse as e:
            assert RESERVED not in str(e)

    def test_a_preview_name_inside_such_an_asset_is_still_refused(self, af):
        with pytest.raises(af.VAMSGeneralErrorResponse) as refused:
            af.copy_file("db1", "a1", "/data.bin", "/data.bin.previewFile.png", None, None, CLAIMS)
        assert RESERVED in str(refused.value)
