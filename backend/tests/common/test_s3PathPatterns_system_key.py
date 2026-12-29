# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A reserved folder name is system data only as the first segment below the bucket's prefix (#650)."""

import pytest

from backend.backend.common.s3PathPatterns import (
    RESERVED_S3_PREFIX_FOLDERS,
    is_system_key,
    is_system_key_in_bucket,
)


@pytest.mark.unit
class TestIsSystemKey:
    @pytest.mark.parametrize("prefix", ["", "/", "assets/", "deep/area/"])
    @pytest.mark.parametrize("name", sorted(RESERVED_S3_PREFIX_FOLDERS))
    def test_the_first_folder_of_the_vams_area_is_system_data(self, prefix, name):
        assert is_system_key(f"{prefix.lstrip('/')}{name}/x/y.bin", prefix)

    @pytest.mark.parametrize("prefix", ["", "assets/", "deep/area/"])
    @pytest.mark.parametrize("name", sorted(RESERVED_S3_PREFIX_FOLDERS))
    def test_the_same_name_below_an_asset_folder_is_asset_data(self, prefix, name):
        base = prefix.lstrip("/")
        assert not is_system_key(f"{base}asset-1/src/{name}/x.py", prefix)
        assert not is_system_key(f"{base}db1/asset-1/{name}/x.py", prefix)
        assert not is_system_key(f"{base}asset-1/{name}", prefix)

    def test_the_issue_650_tree_is_asset_data(self):
        assert not is_system_key("3dRecon/splatToolbox/container/src/pipeline/pipeline.py")
        assert not is_system_key("assets/db1/a1/3dRecon/splatToolbox/container/src/pipeline/pipeline.py", "assets/")

    def test_a_prefix_that_holds_a_reserved_name_is_not_itself_a_hit(self):
        assert not is_system_key("exports/workspace/a1/model.glb", "exports/workspace/")
        assert is_system_key("exports/workspace/pipelines/wf/out.glb", "exports/workspace/")

    def test_a_key_outside_the_prefix_is_system_data_when_its_own_first_segment_is_reserved(self):
        assert is_system_key("pipelines/wf/out.glb", "assets/")
        assert not is_system_key("other/pipelines/wf/out.glb", "assets/")

    @pytest.mark.parametrize("key", ["a1/previews.txt", "a1/pipelinesdata/m.glb", "pipelines.txt", "preview.jpg", ""])
    def test_only_a_whole_segment_counts(self, key):
        assert not is_system_key(key)

    def test_a_file_named_like_a_reserved_folder_at_the_first_level_is_not_a_hit_unless_it_is_the_folder(self):
        assert is_system_key("pipelines/x")
        assert is_system_key("pipelines")
        assert not is_system_key("pipelines.step")

    def test_extra_reserved_names_are_honoured(self):
        assert is_system_key("vams.preparedDownloads/db/a/f.zip", "", RESERVED_S3_PREFIX_FOLDERS | {"vams.preparedDownloads"})
        assert not is_system_key("vams.preparedDownloads/db/a/f.zip")


@pytest.mark.unit
class TestIsSystemKeyInBucket:
    def test_no_registered_prefix_tests_the_key_as_a_root_key(self):
        assert is_system_key_in_bucket("pipelines/x", [])
        assert not is_system_key_in_bucket("a1/pipeline/x", [])

    def test_the_prefix_that_holds_the_key_decides(self):
        assert is_system_key_in_bucket("assets/pipelines/x", ["assets/", "other/"])
        assert not is_system_key_in_bucket("assets/a1/pipeline/x", ["assets/", "other/"])
        assert is_system_key_in_bucket("other/temp-uploads/t/x", ["assets/", "other/"])


@pytest.mark.unit
class TestIsSystemKeyInBucketWithSeveralRegistrations:
    """The registered prefix that holds the key decides; another registration's prefix never does."""

    PREFIXES = ["workspace/team-a/", "other/"]

    def test_a_prefix_that_starts_with_a_reserved_name_does_not_exclude_its_files(self):
        assert not is_system_key_in_bucket("workspace/team-a/a1/model.glb", self.PREFIXES)
        assert not is_system_key_in_bucket("workspace/team-a/db1/a1/src/pipeline/run.py", self.PREFIXES)

    def test_system_folders_under_each_prefix_are_system_data(self):
        assert is_system_key_in_bucket("workspace/team-a/pipelines/wf/out.glb", self.PREFIXES)
        assert is_system_key_in_bucket("workspace/team-a/temp-uploads/abc/x", self.PREFIXES)
        assert is_system_key_in_bucket("other/previews/a1/t.png", self.PREFIXES)
        assert not is_system_key_in_bucket("other/a1/workspace/s.bin", self.PREFIXES)

    def test_a_key_outside_every_prefix_is_tested_by_its_own_first_segment(self):
        assert is_system_key_in_bucket("pipelines/x", self.PREFIXES)
        assert not is_system_key_in_bucket("elsewhere/pipelines/x", self.PREFIXES)

    def test_a_root_registration_beside_a_prefixed_one_uses_the_longest_holder(self):
        prefixes = ["", "workspace/team-a/"]
        assert not is_system_key_in_bucket("workspace/team-a/a1/m.glb", prefixes)
        assert is_system_key_in_bucket("workspace/team-a/pipelines/x", prefixes)
        assert is_system_key_in_bucket("workspace/a1/m.glb", prefixes)
        assert not is_system_key_in_bucket("a1/pipeline/x.py", prefixes)

    def test_the_root_prefix_spelled_with_a_slash_holds_every_key(self):
        assert is_system_key_in_bucket("pipelines/x", ["/"])
        assert not is_system_key_in_bucket("a1/pipelines/x", ["/"])
