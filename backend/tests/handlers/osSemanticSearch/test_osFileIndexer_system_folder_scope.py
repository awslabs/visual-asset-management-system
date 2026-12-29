# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The file indexer skips VAMS system data only: a reserved folder name as the first folder below the
bucket's registered prefix. The same name inside an asset's folders is indexed (#650)."""

from unittest.mock import MagicMock

import pytest

from tests.handlers.osSemanticSearch.test_osFileIndexer_archive_lifecycle import fileIndexer  # noqa: F401


def _record(key, prefix):
    return {"eventName": "ObjectCreated:Put", "ASSET_BUCKET_PREFIX": prefix,
            "s3": {"bucket": {"name": "bucket"}, "object": {"key": key}}}


def _operation(indexer, key, prefix):
    """The operation of the response when the key is skipped, else "past the skip checks": the first call
    after them (the preview-file check does not apply; the next read is the S3 head of the object)."""
    indexer.resolve_registered_bucket_prefix = MagicMock(return_value=prefix)
    indexer.s3_client = MagicMock()
    indexer.s3_client.head_object.side_effect = RuntimeError("stop after the skip checks")
    response = indexer.handle_s3_notification(_record(key, prefix))
    if response.operation == "skip" and response.success:
        return "skip"
    return "past" if indexer.s3_client.head_object.called else "stopped before the S3 read"


@pytest.mark.unit
class TestFileIndexerSystemFolderScope:
    @pytest.mark.parametrize("prefix,key", [
        ("", "pipelines/wf/output/e1/files/m.glb"),
        ("assets/", "assets/pipelines/wf/output/e1/files/m.glb"),
        ("assets/", "assets/temp-uploads/abc123def456/assets/a1/m.glb"),
        ("assets/", "assets/workspaces/a1/scratch.bin"),
    ])
    def test_a_system_folder_is_skipped(self, fileIndexer, prefix, key):  # noqa: F811
        assert _operation(fileIndexer, key, prefix) == "skip"

    @pytest.mark.parametrize("prefix,key", [
        ("", "a1/src/pipeline/pipeline.py"),
        ("assets/", "assets/a1/workspace/scene.usd"),
        ("assets/", "assets/a1/preview/notes.txt"),
        ("exports/workspace/", "exports/workspace/a1/model.glb"),
    ])
    def test_a_reserved_name_inside_an_asset_is_indexed(self, fileIndexer, prefix, key):  # noqa: F811
        assert _operation(fileIndexer, key, prefix) == "past"
