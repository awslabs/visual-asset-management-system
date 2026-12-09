# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset handlers read object metadata VAMS stored encoded as the text it carries (#2578).

A non-ASCII asset ID, user ID or primary type is stored as an RFC 2047 encoded word, because S3 user metadata
must be ASCII. The encoded words are computed in the test, not with the code under test; on a tree without the
decoding each reader answers with (or compares) the encoded word, and the test fails.
"""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

# Module-level imports populate the real backend.backend.handlers packages before the root conftest's
# autouse fixture runs, with the environment each handler reads at import time.
from tests.handlers.assets import test_uploadFile_key_length as key_length  # noqa: E402
from backend.backend.handlers.assets import sqsUploadFileLarge as large  # noqa: E402

from tests.common.s3RealClient import encoded_word

ASSET_ID = "\u8d44\u4ea7-1"          # 资产-1
USER_ID = "\u30e6\u30fc\u30b6\u30fc"  # ユーザー


@pytest.mark.unit
class TestLargeUploadAlreadyStored:
    """A redelivered large-upload message recognises the file it already stored by the file's metadata."""

    def _file_info(self):
        return {"bucketName": "asset-bucket", "finalS3Key": ASSET_ID + "/big.bin", "databaseId": "db1",
                "assetId": ASSET_ID, "changeUserId": USER_ID}

    def _head(self, metadata):
        return {"Metadata": metadata, "LastModified": datetime(2026, 12, 9, 12, 0, 5, tzinfo=timezone.utc)}

    def test_a_file_stored_with_encoded_ids_counts_as_stored(self):
        s3 = MagicMock()
        s3.head_object.return_value = self._head({
            "databaseid": "db1", "assetid": encoded_word(ASSET_ID),
            "vams-changesource": "upload", "vams-changeuserid": encoded_word(USER_ID)})
        sent_ms = int(datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)

        with patch.object(large, "s3", s3):
            assert large.is_large_file_already_stored(self._file_info(), sent_ms) is True

    def test_another_assets_file_at_the_key_does_not(self):
        """Control: the comparison still tells another asset's file apart."""
        s3 = MagicMock()
        s3.head_object.return_value = self._head({
            "databaseid": "db1", "assetid": encoded_word("\u8d44\u4ea7-2"),
            "vams-changesource": "upload", "vams-changeuserid": encoded_word(USER_ID)})
        sent_ms = int(datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)

        with patch.object(large, "s3", s3):
            assert large.is_large_file_already_stored(self._file_info(), sent_ms) is False


@pytest.mark.unit
class TestFileInfoReaders:
    """File info shows the primary type and the change provenance as text."""

    def test_file_metadata_decodes_the_primary_type_and_the_user(self, monkeypatch):
        af, mock_s3 = key_length._wire_file_ops(monkeypatch)
        mock_s3.head_object.return_value = {
            "VersionId": "v1", "ContentLength": 3, "ContentType": "text/plain",
            "LastModified": datetime(2026, 12, 9, tzinfo=timezone.utc), "ETag": '"e"',
            "Metadata": {"vams-primarytype": encoded_word("\u8bbe\u8ba1"), "vams-changesource": "upload",
                         "vams-changeuserid": encoded_word(USER_ID)},
        }

        result = af.get_s3_object_metadata("asset-bucket", ASSET_ID + "/f.txt")

        assert result["primaryType"] == "\u8bbe\u8ba1"
        assert result["changeUserId"] == USER_ID
