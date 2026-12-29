# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A revert in which no file of a version that names files is restored writes no version (#3098).

The revert reserves the next version number before its copies run. When every file is skipped (its
version is gone, it belongs to a nested asset, or the copy fails), the reserved record is released, no
file list or metadata snapshot is saved, the current version is left as it is, and the answer is a 400
naming the files. A partial revert and a revert to a version that names no file are unchanged."""

from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

# Module-scope import so the real `backend.backend.handlers` package is in sys.modules before the
# root conftest's autouse fixture installs its non-package placeholder (see S27-TEST-001).
from backend.backend.handlers.assets import assetVersions as _assetVersions

# The class the handler module raises (it imports models.common under its own name).
VAMSGeneralErrorResponse = _assetVersions.VAMSGeneralErrorResponse

DB = "db1"
ASSET = "asset-1"
RESERVED = "6"


def _files(*names):
    return [{"relativeKey": name, "versionId": f"s3v-{name}", "size": 1, "etag": "e"} for name in names]


def _asset():
    return {"databaseId": DB, "assetId": ASSET, "assetName": "N", "description": "d",
            "bucketId": "bucket-1", "assetLocation": {"Key": f"{ASSET}/"}, "currentVersionId": "5"}


def _revert(target_files, copy=lambda *a, **k: "new", exists=True, versions_table=None):
    """Run a revert to version 2 whose version holds `target_files`. Returns (result or error, mocks)."""
    av = _assetVersions
    mocks = {
        "versions_table": versions_table or MagicMock(),
        "copy": MagicMock(side_effect=copy),
        "save_files": MagicMock(return_value=True),
        "save_metadata": MagicMock(return_value=True),
        "finalize": MagicMock(),
        "email": MagicMock(),
        "asset_table": MagicMock(),
    }
    request = MagicMock(assetVersionId="2", revertMetadata=False, comment="c")
    with patch.object(av, "asset_table", mocks["asset_table"]), \
            patch.object(av, "asset_versions_table", mocks["versions_table"]), \
            patch.object(av, "s3_client", MagicMock()), patch.object(av, "s3_resource", MagicMock()), \
            patch.object(av, "copy_s3_object_version", mocks["copy"]), \
            patch.object(av, "does_file_version_exist", return_value=exists), \
            patch.object(av, "delete_assetAuxiliary_files"), \
            patch.object(av, "get_asset_with_permissions", side_effect=lambda *a, **k: _asset()), \
            patch.object(av, "get_asset_s3_location", return_value=("asset-bucket", f"{ASSET}/")), \
            patch.object(av, "reserve_next_asset_version", return_value=RESERVED), \
            patch.object(av, "get_asset_version_metadata", return_value={"assetVersionId": "2"}), \
            patch.object(av, "get_asset_file_versions", return_value={"files": list(target_files)}), \
            patch.object(av, "save_asset_file_versions", mocks["save_files"]), \
            patch.object(av, "save_asset_metadata_version", mocks["save_metadata"]), \
            patch.object(av, "stamp_asset_version_provenance"), \
            patch.object(av, "finalize_asset_version", mocks["finalize"]), \
            patch.object(av, "send_subscription_email", mocks["email"]):
        try:
            return av.revert_asset_version(DB, ASSET, request, {"tokens": ["alice"]}), mocks
        except VAMSGeneralErrorResponse as error:
            return error, mocks


def _released(mocks):
    """The keys of the version records the revert deleted."""
    return [call.kwargs["Key"] for call in mocks["versions_table"].delete_item.call_args_list]


def _refused_without_a_version(result, mocks):
    assert isinstance(result, VAMSGeneralErrorResponse)
    assert "current version is unchanged" in str(result)
    assert _released(mocks) == [{"databaseId:assetId": f"{DB}:{ASSET}", "assetVersionId": RESERVED}]
    mocks["save_files"].assert_not_called()
    mocks["save_metadata"].assert_not_called()
    mocks["finalize"].assert_not_called()
    mocks["email"].assert_not_called()


@pytest.mark.unit
class TestARevertThatRestoresNoFileWritesNoVersion:

    def test_every_copy_failing_refuses_and_releases_the_reserved_version(self):
        def refuse(*args, **kwargs):
            raise ClientError({"Error": {"Code": "MetadataTooLarge", "Message": "too large"}}, "CopyObject")

        result, mocks = _revert(_files("/notes.txt"), copy=refuse)
        _refused_without_a_version(result, mocks)
        assert "/notes.txt" in str(result)
        assert "version 2" in str(result)

    def test_every_file_version_gone_refuses(self):
        result, mocks = _revert(_files("/a.txt", "/b.txt"), exists=False)
        _refused_without_a_version(result, mocks)
        mocks["copy"].assert_not_called()

    def test_a_copy_that_returns_no_version_counts_as_not_restored(self):
        result, mocks = _revert(_files("/a.txt"), copy=lambda *a, **k: None)
        _refused_without_a_version(result, mocks)

    def test_the_release_only_deletes_a_record_that_is_not_current(self):
        result, mocks = _revert(_files("/a.txt"), exists=False)
        call = mocks["versions_table"].delete_item.call_args.kwargs
        assert "isCurrentVersion = :notCurrent" in call["ConditionExpression"]
        assert call["ExpressionAttributeValues"] == {":notCurrent": False}

    def test_a_failed_release_still_refuses(self):
        table = MagicMock()
        table.delete_item.side_effect = RuntimeError("down")
        result, mocks = _revert(_files("/a.txt"), exists=False, versions_table=table)
        assert isinstance(result, VAMSGeneralErrorResponse)
        mocks["save_files"].assert_not_called()
        mocks["finalize"].assert_not_called()

    def test_the_message_names_ten_files_and_counts_the_rest(self):
        names = [f"/f{n:02d}.txt" for n in range(13)]
        result, _ = _revert(_files(*names), exists=False)
        message = str(result)
        assert all(name in message for name in names[:10])
        assert "/f10.txt" not in message
        assert message.endswith("and 3 more")

    def test_the_refusal_closes_the_revert_start_record(self):
        result, mocks = _revert(_files("/a.txt"), exists=False)
        assert isinstance(result, VAMSGeneralErrorResponse)
        updates = [call.kwargs for call in mocks["asset_table"].update_item.call_args_list]
        assert updates and "REMOVE" in updates[-1]["UpdateExpression"]


@pytest.mark.unit
class TestRevertsThatAreNotRefused:

    def test_a_partial_revert_writes_the_restored_files_and_lists_the_skipped_one(self):
        def copy(bucket, key, *args, **kwargs):
            if key.endswith("b.txt"):
                return None
            return "new"

        result, mocks = _revert(_files("/a.txt", "/b.txt"), copy=copy)
        assert result.success is True
        assert result.skippedFiles == ["/b.txt"]
        saved = mocks["save_files"].call_args.args[3]
        assert [entry["relativeKey"] for entry in saved] == ["/a.txt"]
        mocks["finalize"].assert_called_once()
        assert _released(mocks) == []

    def test_a_version_that_names_no_file_reverts_to_an_empty_version(self):
        result, mocks = _revert([])
        assert result.success is True
        mocks["save_files"].assert_called_once()
        mocks["finalize"].assert_called_once()
        assert _released(mocks) == []

    def test_a_version_holding_only_a_folder_row_reverts_as_before(self):
        # A row that names no file ('/') is not a file the revert failed to restore.
        result, mocks = _revert(_files("/"), exists=False)
        assert result.success is True
        assert _released(mocks) == []
