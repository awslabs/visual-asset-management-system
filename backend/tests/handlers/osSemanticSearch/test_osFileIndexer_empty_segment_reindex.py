# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The metadata-stream re-index reads the file whose path the record names, for a key with an empty segment.

The file index stores each file's path as ``relative_path_in`` gives it. For a key with an empty segment right
after the asset's folder (``A1//models/part.glb``) that path is ``//models/part.glb``. The re-index built the
key to read with ``object_key_for``, which drops every leading ``/``, so it read ``A1/models/part.glb``: another
file. That file's size and type were written into the ``//models/part.glb`` document, or the document kept its
stale metadata when the other file did not exist, and nothing reported it (#2022).

The path is resolved with ``object_key_for_path``, the inverse of ``relative_path_in``, which drops exactly one
leading ``/``.
"""

from unittest.mock import patch

import pytest

from backend.backend.common.assetLocations import object_key_for_path, relative_path_in
from tests.handlers.osSemanticSearch.test_osFileIndexer_preview_skip import (  # noqa: F401 (fixture)
    _metadata_stream_record,
    fileIndexer,
)

_FOLDER = "prefix-a/a1/"
# The same file name under the asset's folder, with and without the empty segment.
_PLAIN_PATH = "/models/part.glb"
_EMPTY_SEGMENT_PATH = "//models/part.glb"


def _asset():
    return {"databaseId": "db-1", "assetId": "asset-1", "bucketId": "b-1", "assetLocation": {"Key": _FOLDER}}


_BUCKET = {"bucketName": "bucket-1", "baseAssetsPrefix": ""}


def _reindex_key(module, event_name, file_path):
    """The S3 key the re-index of `file_path` names, read from the request it hands to indexing."""
    record = _metadata_stream_record("db-1:asset-1:" + file_path, event_name)
    with patch.object(module, "get_asset_details", return_value=_asset()), \
            patch.object(module, "get_bucket_details", return_value=_BUCKET), \
            patch.object(module, "process_file_index_request") as process:
        module.handle_metadata_stream(record)
    assert process.call_count == 1, "the re-index must reach indexing"
    return process.call_args[0][0]


@pytest.mark.unit
class TestMetadataStreamReindexEmptySegmentPath:
    @pytest.mark.parametrize("event_name", ["INSERT", "MODIFY", "REMOVE"])
    def test_the_reindex_reads_the_key_of_the_path_it_was_given(self, fileIndexer, event_name):
        # The index's path for the empty-segment key is //models/part.glb; for the other file it is /models/part.glb.
        empty_segment_key = _FOLDER + _EMPTY_SEGMENT_PATH[1:]
        plain_key = _FOLDER + _PLAIN_PATH[1:]
        assert relative_path_in(_FOLDER, empty_segment_key) == _EMPTY_SEGMENT_PATH
        assert relative_path_in(_FOLDER, plain_key) == _PLAIN_PATH

        request = _reindex_key(fileIndexer, event_name, _EMPTY_SEGMENT_PATH)

        assert request.filePath == _EMPTY_SEGMENT_PATH
        assert request.s3Key == empty_segment_key, "the re-index named another file's key"

    @pytest.mark.parametrize("event_name", ["INSERT", "MODIFY", "REMOVE"])
    def test_an_ordinary_path_still_reads_its_own_key(self, fileIndexer, event_name):
        request = _reindex_key(fileIndexer, event_name, _PLAIN_PATH)

        assert request.filePath == _PLAIN_PATH
        assert request.s3Key == _FOLDER + "models/part.glb"

    @pytest.mark.parametrize("path", [_EMPTY_SEGMENT_PATH, _PLAIN_PATH, "/", "/sub/dir/", "//deep/x.glb"])
    def test_the_key_function_the_reindex_uses_is_the_inverse_of_the_stored_path(self, path):
        # The guard on the function itself, so a later change back to one that drops every leading slash fails here.
        # Every path is one relative_path_in gives a key of the folder.
        key = _FOLDER + path[1:]
        assert object_key_for_path(_FOLDER, path) == key
        assert relative_path_in(_FOLDER, key) == path
