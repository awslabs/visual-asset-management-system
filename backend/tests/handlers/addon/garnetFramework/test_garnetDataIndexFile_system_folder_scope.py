# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Garnet file sync skips VAMS system data only: a reserved folder name as the first folder below the
bucket's registered prefix. The same name inside an asset's folders is asset data and is synced (#650)."""

from unittest.mock import MagicMock, patch

import pytest

from common import fileAttribution
from backend.backend.handlers.addon.garnetFramework import garnetDataIndexFile as m
from tests.common.fileAttributionFakes import registration


def _record(key):
    return {"eventName": "ObjectCreated:Put", "s3": {"bucket": {"name": "bkt"}, "object": {"key": key}}}


def _run(key, prefix):
    """"reached" when the record got past the skip checks to the first S3 read, else "skipped"."""
    rows = [registration("b1", "bkt", prefix)]
    head = MagicMock(side_effect=RuntimeError("stop after the skip checks"))
    try:
        with patch.object(fileAttribution, "read_prefixes_registrations", lambda table, name: rows), \
                patch.object(m, "get_s3_object_head", head):
            m.handle_s3_notification(_record(key))
    finally:
        pass
    return "reached" if head.called else "skipped"


@pytest.mark.unit
class TestGarnetSystemFolderScope:
    @pytest.mark.parametrize("prefix,key", [
        ("", "pipelines/wf/output/e1/files/m.glb"),
        ("assets/", "assets/pipelines/wf/output/e1/files/m.glb"),
        ("assets/", "assets/temp-uploads/abc123def456/assets/a1/m.glb"),
        ("assets/", "assets/previews/a1/thumb.png"),
    ])
    def test_a_system_folder_is_skipped(self, prefix, key):
        assert _run(key, prefix) == "skipped"

    @pytest.mark.parametrize("prefix,key", [
        ("", "a1/src/pipeline/pipeline.py"),
        ("assets/", "assets/a1/workspace/scene.usd"),
        ("exports/workspace/", "exports/workspace/a1/model.glb"),
    ])
    def test_a_reserved_name_inside_an_asset_is_synced(self, prefix, key):
        assert _run(key, prefix) == "reached"

    def test_should_skip_file_takes_the_base_prefix(self):
        assert m.should_skip_file("assets/pipelines/x.glb", "assets/") is True
        assert m.should_skip_file("assets/a1/pipeline/x.py", "assets/") is False
        assert m.should_skip_file("a1/dir/") is True
