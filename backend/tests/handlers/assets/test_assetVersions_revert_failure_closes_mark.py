# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A revert records its start on the asset row before its first copy. A revert that fails after that
closes the record with a best-effort stamp (`lastAssetVersionAt`, mark removed) and re-raises its own
error, so the compliance trigger evaluates the files it copied instead of holding them back."""

from unittest.mock import MagicMock, patch

import pytest

# Module-scope import so the real `backend.backend.handlers` package is in sys.modules before the
# root conftest's autouse fixture installs its non-package placeholder (see S27-TEST-001).
from backend.backend.handlers.assets import assetVersions as _assetVersions
from backend.backend.common.assetProvenance import (
    ASSET_VERSION_REVERT_STARTED_ATTRIBUTE, close_failed_asset_version_revert,
    revert_in_progress)
from datetime import datetime, timedelta, timezone

DB = "db1"
ASSET = "asset-1"
TARGET_FILES = [{"relativeKey": f"/r-{n}.txt", "versionId": f"s3v{n}", "size": 1, "etag": "e"}
                for n in (1, 2, 3)]


class _SaveFailed(Exception):
    pass


def _asset():
    return {"databaseId": DB, "assetId": ASSET, "assetName": "N", "description": "d",
            "bucketId": "bucket-1", "assetLocation": {"Key": f"{ASSET}/"}, "currentVersionId": "5"}


def _revert(save_effect, table, copy_effect=None, mark=True):
    """Run a three-file revert against `table`; `save_effect` is the saved-versions answer or error,
    `copy_effect` the copy's side effect. Returns the copy mock."""
    av = _assetVersions
    request = MagicMock(assetVersionId="2", revertMetadata=False, comment="c")
    copies = MagicMock(side_effect=copy_effect or (lambda *a, **k: "new"))
    with patch.object(av, "asset_table", table), \
            patch.object(av, "s3_client", MagicMock()), patch.object(av, "s3_resource", MagicMock()), \
            patch.object(av, "copy_s3_object_version", copies), \
            patch.object(av, "does_file_version_exist", return_value=True), \
            patch.object(av, "delete_assetAuxiliary_files"), \
            patch.object(av, "get_asset_with_permissions", side_effect=lambda *a, **k: _asset()), \
            patch.object(av, "get_asset_s3_location", return_value=("asset-bucket", f"{ASSET}/")), \
            patch.object(av, "reserve_next_asset_version", return_value="6"), \
            patch.object(av, "get_asset_version_metadata", return_value={"assetVersionId": "2"}), \
            patch.object(av, "get_asset_file_versions", return_value={"files": list(TARGET_FILES)}), \
            patch.object(av, "save_asset_file_versions", side_effect=save_effect), \
            patch.object(av, "save_asset_metadata_version", return_value=True), \
            patch.object(av, "mark_assetVersion_as_current", return_value=True), \
            patch.object(av, "send_subscription_email"):
        av.revert_asset_version(DB, ASSET, request, {"tokens": ["alice"]})
    return copies


def _updates(table):
    return [call.kwargs for call in table.update_item.call_args_list]


def _is_close(update):
    return ("lastAssetVersionAt" in update["ExpressionAttributeNames"].values()
            and ASSET_VERSION_REVERT_STARTED_ATTRIBUTE in update["ExpressionAttributeNames"].values()
            and "REMOVE" in update["UpdateExpression"])


@pytest.mark.unit
class TestAFailedRevertClosesItsStartRecord:

    def test_a_failed_save_after_the_copies_closes_the_record_and_reraises(self):
        table = MagicMock()
        with pytest.raises(_SaveFailed):
            _revert(_SaveFailed("save failed"), table)
        updates = _updates(table)
        assert ASSET_VERSION_REVERT_STARTED_ATTRIBUTE in updates[0]["ExpressionAttributeNames"].values()
        assert not _is_close(updates[0])
        close = updates[-1]
        assert _is_close(close)
        assert close["ExpressionAttributeValues"][":src"] == "assetVersion"
        # No version is made current by the closing write
        assert "currentVersionId" not in close["ExpressionAttributeNames"].values()

    def test_a_save_that_reports_failure_closes_the_record(self):
        table = MagicMock()
        with pytest.raises(Exception, match="Failed to save file versions"):
            _revert([False], table)
        assert _is_close(_updates(table)[-1])

    def test_a_failure_after_some_copies_closes_the_record(self):
        table = MagicMock()
        copied = []

        def copy(*args, **kwargs):
            copied.append(args)
            if len(copied) == 3:
                raise KeyboardInterrupt()
            return "new"

        with pytest.raises(KeyboardInterrupt):
            _revert([True], table, copy_effect=copy)
        assert _is_close(_updates(table)[-1])

    def test_a_failing_closing_write_does_not_mask_the_original_error(self):
        table = MagicMock()
        calls = []

        def update_item(**kwargs):
            calls.append(kwargs)
            if _is_close(kwargs):
                raise RuntimeError("closing write failed")

        table.update_item.side_effect = update_item
        with pytest.raises(_SaveFailed):
            _revert(_SaveFailed("save failed"), table)
        assert _is_close(calls[-1])

    def test_a_revert_that_fails_before_its_start_record_writes_no_close(self):
        table = MagicMock()
        av = _assetVersions
        with patch.object(av, "asset_table", table), \
                patch.object(av, "get_asset_with_permissions", side_effect=_SaveFailed("denied")):
            with pytest.raises(_SaveFailed):
                av.revert_asset_version(DB, ASSET, MagicMock(), {"tokens": ["alice"]})
        table.update_item.assert_not_called()

    def test_a_revert_that_succeeds_writes_no_failure_close(self):
        table = MagicMock()
        _revert([True], table)
        assert not any(_is_close(u) for u in _updates(table))

    def test_a_failure_after_the_closing_stamp_does_not_write_a_second_close(self):
        table = MagicMock()
        av = _assetVersions
        with patch.object(av, "send_subscription_email", side_effect=_SaveFailed("mail")):
            with pytest.raises(_SaveFailed):
                _revert_with_mail_failure(table)
        assert not any(_is_close(u) for u in _updates(table))


def _revert_with_mail_failure(table):
    # `send_subscription_email` is patched by the caller's outer patch; `_revert` patches it again,
    # so run the same body with the failing one innermost.
    av = _assetVersions
    request = MagicMock(assetVersionId="2", revertMetadata=False, comment="c")
    with patch.object(av, "asset_table", table), \
            patch.object(av, "s3_client", MagicMock()), patch.object(av, "s3_resource", MagicMock()), \
            patch.object(av, "copy_s3_object_version", return_value="new"), \
            patch.object(av, "does_file_version_exist", return_value=True), \
            patch.object(av, "delete_assetAuxiliary_files"), \
            patch.object(av, "get_asset_with_permissions", side_effect=lambda *a, **k: _asset()), \
            patch.object(av, "get_asset_s3_location", return_value=("asset-bucket", f"{ASSET}/")), \
            patch.object(av, "reserve_next_asset_version", return_value="6"), \
            patch.object(av, "get_asset_version_metadata", return_value={"assetVersionId": "2"}), \
            patch.object(av, "get_asset_file_versions", return_value={"files": list(TARGET_FILES)}), \
            patch.object(av, "save_asset_file_versions", return_value=True), \
            patch.object(av, "save_asset_metadata_version", return_value=True), \
            patch.object(av, "mark_assetVersion_as_current", return_value=True), \
            patch.object(av, "send_subscription_email", side_effect=_SaveFailed("mail")):
        av.revert_asset_version(DB, ASSET, request, {"tokens": ["alice"]})


@pytest.mark.unit
class TestTheCloseHelper:

    def test_it_returns_false_when_the_write_fails(self):
        table = MagicMock()
        table.update_item.side_effect = RuntimeError("down")
        assert close_failed_asset_version_revert(table, DB, ASSET) is False

    def test_the_stamp_it_writes_ends_the_hold_back(self):
        """The closing `lastAssetVersionAt` is at or after the start, so the revert no longer counts
        as in progress."""
        table = MagicMock()
        started = datetime.now(timezone.utc) - timedelta(seconds=30)
        assert close_failed_asset_version_revert(table, DB, ASSET) is True
        closed = datetime.fromisoformat(table.update_item.call_args.kwargs["ExpressionAttributeValues"][":now"])
        assert closed >= started
        assert revert_in_progress(started, closed, datetime.now(timezone.utc)) is False
