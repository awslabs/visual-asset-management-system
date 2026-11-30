# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A metadata revert replaces only the rows it restores.

`revert_asset_metadata_version` restores the target version's file metadata and attributes for the
files the revert brought back, plus the asset-level metadata at ``/``. A file that is in the asset
now but not in that version keeps its S3 object, so it has to keep its metadata and attributes too:
the revert deletes only the rows its restore replaces.
"""

import pytest
from unittest.mock import MagicMock, patch

# Module-scope import so the real `backend.backend.handlers` package is in sys.modules before the
# root conftest's autouse fixture installs its non-package placeholder (see S27-TEST-001).
from backend.backend.handlers.assets import assetVersions as _assetVersions

DB = "db1"
ASSET = "asset1"
REVERTED = "/a.txt"
NOT_IN_VERSION = "/b.txt"


@pytest.fixture
def av():
    return _assetVersions


def _current_row(key_field, key, file_path):
    """A current-table row as the low-level client returns it from the DatabaseIdAssetIdIndex."""
    return {
        key_field: {"S": key},
        "databaseId:assetId:filePath": {"S": f"{DB}:{ASSET}:{file_path}"},
        "databaseId:assetId": {"S": f"{DB}:{ASSET}"},
    }


def _snapshot(item_type, key, file_path):
    return _assetVersions.AssetVersionMetadataItemModel(
        type=item_type, filePath=file_path, metadataKey=key,
        metadataValue="from-version", metadataValueType="string")


class _Tables:
    """The low-level client: current rows per table, and the deletes and puts written to each."""

    def __init__(self, av):
        self.av = av
        self.rows = {
            av.asset_file_metadata_table_name: [
                _current_row("metadataKey", "assetNote", "/"),
                _current_row("metadataKey", "aNote", REVERTED),
                _current_row("metadataKey", "bNote", NOT_IN_VERSION),
            ],
            av.file_attribute_table_name: [
                _current_row("attributeKey", "aAttr", REVERTED),
                _current_row("attributeKey", "bAttr", NOT_IN_VERSION),
            ],
        }
        self.deleted = {name: set() for name in self.rows}
        self.client = MagicMock()
        self.client.get_paginator.return_value.paginate.side_effect = self._paginate
        self.client.batch_write_item.side_effect = self._batch_write_item

    def _paginate(self, **kwargs):
        result = MagicMock()
        result.build_full_result.return_value = {"Items": list(self.rows[kwargs["TableName"]])}
        return result

    def _batch_write_item(self, **kwargs):
        for table_name, requests in kwargs.get("RequestItems", {}).items():
            for request in requests:
                if "DeleteRequest" in request:
                    composite = request["DeleteRequest"]["Key"]["databaseId:assetId:filePath"]["S"]
                    self.deleted[table_name].add(composite.split(f"{DB}:{ASSET}:", 1)[1])
        return {"UnprocessedItems": {}}


@pytest.mark.unit
class TestTheMetadataRevertKeepsFilesItDoesNotRestore:

    def _revert(self, av):
        tables = _Tables(av)
        snapshot = [
            _snapshot("metadata", "assetNote", "/"),
            _snapshot("metadata", "aNote", REVERTED),
            _snapshot("attribute", "aAttr", REVERTED),
        ]
        files = [{"relativeKey": REVERTED.lstrip("/")}]
        with patch.object(av, "dynamodb_client", tables.client), \
                patch.object(av, "asset_file_metadata_versions_table", MagicMock()), \
                patch.object(av, "asset_file_metadata_table", MagicMock()), \
                patch.object(av, "file_attribute_table", MagicMock()), \
                patch.object(av, "get_asset_metadata_version", MagicMock(return_value=snapshot)):
            ok = av.revert_asset_metadata_version(DB, ASSET, "v1", "v3", files)
        return ok, tables

    def test_the_reverted_file_and_the_asset_record_are_replaced(self, av):
        """Positive control: the delete phase ran and reached the rows the restore rewrites."""
        ok, tables = self._revert(av)
        assert ok is True
        assert tables.deleted[av.asset_file_metadata_table_name] == {"/", REVERTED}
        assert tables.deleted[av.file_attribute_table_name] == {REVERTED}

    def test_a_file_outside_the_version_keeps_its_metadata(self, av):
        _ok, tables = self._revert(av)
        assert NOT_IN_VERSION not in tables.deleted[av.asset_file_metadata_table_name]

    def test_a_file_outside_the_version_keeps_its_attributes(self, av):
        _ok, tables = self._revert(av)
        assert NOT_IN_VERSION not in tables.deleted[av.file_attribute_table_name]
