# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Three bucket sync fixes.

- #1986: a file placed directly under a registration's base prefix is in no folder, so it names no asset. Bucket
  sync created an asset whose folder was the file's name and held nothing. It now logs that the object is not
  inside a folder, counts it as unattributed and forwards it to the indexers, with no redrive. A folder
  marker and a file inside a folder are unaffected.
- #2152: a folder name with a control character (a tab) is refused for an auto-created asset, as the API
  refuses it; other characters the asset id rule admits (non-ASCII letters) still create.
- #1999: the cached row of an asset is confirmed with one strongly consistent read of its key before it is
  trusted, so a file written a moment after the asset was permanently deleted (in another function, which
  cannot clear this container's cache) is not attributed to the deleted asset.
"""

import ast
import os
from unittest.mock import MagicMock

import pytest

from tests.handlers.indexing.test_sqsBucketSync_asset_id_in_use import (  # noqa: E402
    _created, _handle, _real_create, _wire_rows,
)
from tests.handlers.indexing.test_sqsBucketSync_location_attribution import (  # noqa: E402,F401
    _load, _restore_module_attrs,
)

DATABASE = "default-db"
_SOURCE = os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "handlers", "indexing",
                       "sqsBucketSync.py")


def _real(m, name):
    """The module's own function `name`, compiled from its source over the module's globals. Other suites replace
    functions on the shared module copy without restoring them, so the attribute may be a stand-in."""
    tree = ast.parse(open(_SOURCE).read())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    namespace = {}
    exec(compile(ast.Module(body=[node], type_ignores=[]), _SOURCE, "exec"), m.__dict__, namespace)
    return namespace[name]


@pytest.mark.unit
class TestAFileDirectlyUnderThePrefix:
    def test_the_helper(self):
        m = _load()
        assert m.is_directly_under_prefix("root.glb", "") is True
        assert m.is_directly_under_prefix("root.glb", "/") is True
        assert m.is_directly_under_prefix("ext/root.glb", "ext/") is True
        assert m.is_directly_under_prefix("ext/root.glb", "ext") is True
        # inside a folder, a folder marker, a key outside the prefix, the prefix itself
        assert m.is_directly_under_prefix("ext/foo/a.glb", "ext/") is False
        assert m.is_directly_under_prefix("ext/foo/", "ext/") is False
        assert m.is_directly_under_prefix("other/root.glb", "ext/") is False
        assert m.is_directly_under_prefix("ext/", "ext/") is False

    def test_no_asset_is_created_and_the_record_is_not_redriven(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _wire_rows(m, [], target_database=DATABASE)
        create_asset = _real_create(m, monkeypatch, _restore_module_attrs)
        counts = MagicMock()
        monkeypatch.setattr(m, "emit_bucket_sync_count", counts)

        response = _handle(m, "root.glb")

        assert response["batchItemFailures"] == []
        assert _created(create_asset) == set()
        counts.assert_any_call(m.UNATTRIBUTED_METRIC, "rootFile")

    def test_a_file_in_a_new_folder_still_creates_its_asset(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _wire_rows(m, [], target_database=DATABASE)
        create_asset = _real_create(m, monkeypatch, _restore_module_attrs)
        assert _handle(m, "site-01/a.glb")["batchItemFailures"] == []
        assert _created(create_asset) == {(DATABASE, "site-01")}

    def test_a_folder_marker_still_creates_its_asset(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _wire_rows(m, [], target_database=DATABASE)
        create_asset = _real_create(m, monkeypatch, _restore_module_attrs)
        assert _handle(m, "site-02/")["batchItemFailures"] == []
        assert _created(create_asset) == {(DATABASE, "site-02")}


@pytest.mark.unit
class TestAFolderNameWithAControlCharacter:
    @pytest.mark.parametrize("folder", ["tab\tname", "new\nline", "bell\x07"], ids=["tab", "newline", "bell"])
    def test_create_new_asset_refuses_it(self, folder, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _wire_rows(m, [])
        create_asset = _real_create(m, monkeypatch, _restore_module_attrs)
        assert m.create_new_asset("bucket-1", DATABASE, folder) is None
        create_asset.assert_not_called()

    @pytest.mark.parametrize("folder", ["site-01", "Ünïcødé", "名前-2026", "with space"],
                             ids=["ascii", "latin-1", "cjk", "space"])
    def test_a_printable_name_still_creates(self, folder, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _wire_rows(m, [])
        _real_create(m, monkeypatch, _restore_module_attrs)
        assert m.create_new_asset("bucket-1", DATABASE, folder) == folder


@pytest.mark.unit
class TestACachedAssetThatWasDeleted:
    CACHED = {"databaseId": "db1", "assetId": "a1", "bucketId": "bucket-1"}

    def _wire(self, m, restored, row_exists, index_rows=()):
        m.lookup_asset = _real(m, "lookup_asset")
        m._cached_asset_still_exists = _real(m, "_cached_asset_still_exists")
        table = MagicMock()
        table.get_item.return_value = {"Item": {"assetId": "a1"}} if row_exists else {}
        table.query.return_value = {"Items": list(index_rows)}
        m.dynamodb = MagicMock()
        m.dynamodb.Table.return_value = table
        m.asset_cache.clear()
        m.asset_cache.set("bucket-1:a1", dict(self.CACHED))
        return table

    def test_a_row_deleted_since_it_was_cached_is_not_returned(self, _restore_module_attrs):  # noqa: F811
        m = _load()
        table = self._wire(m, _restore_module_attrs, row_exists=False)
        assert m.lookup_asset("bucket-1", "a1") is None
        table.get_item.assert_called_once()
        kwargs = table.get_item.call_args.kwargs
        assert kwargs["Key"] == {"databaseId": "db1", "assetId": "a1"}
        assert kwargs["ConsistentRead"] is True
        assert m.asset_cache.get("bucket-1:a1") is None

    def test_a_live_row_is_served_from_the_cache_after_one_key_read(self, _restore_module_attrs):  # noqa: F811
        m = _load()
        table = self._wire(m, _restore_module_attrs, row_exists=True)
        assert m.lookup_asset("bucket-1", "a1") == self.CACHED
        table.query.assert_not_called()

    def test_a_failed_confirmation_reads_the_index_instead(self, _restore_module_attrs):  # noqa: F811
        m = _load()
        table = self._wire(m, _restore_module_attrs, row_exists=True,
                           index_rows=[{"databaseId": "db1", "assetId": "a1"}])
        table.get_item.side_effect = RuntimeError("throttled")
        assert m.lookup_asset("bucket-1", "a1") == {"databaseId": "db1", "assetId": "a1"}
        table.query.assert_called_once()

    def test_a_deleted_asset_falls_through_to_a_new_one_in_the_index(self, _restore_module_attrs):  # noqa: F811
        m = _load()
        self._wire(m, _restore_module_attrs, row_exists=False,
                   index_rows=[{"databaseId": "db2", "assetId": "a1"}])
        assert m.lookup_asset("bucket-1", "a1")["databaseId"] == "db2"
