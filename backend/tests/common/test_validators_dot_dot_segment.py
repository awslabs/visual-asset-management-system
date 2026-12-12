# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""File keys and paths refuse '..' as a whole segment and accept two dots inside a name.

Bucket sync registers keys such as 'a..b.txt', '..hidden' and 'dir..x/file.txt'; they are ordinary S3
keys, so every file route has to accept them while a real traversal ('a/../x', '/..', '../x', a
backslash-separated '..') stays refused.
"""

import pytest

from common.validators import (
    has_dot_dot_segment,
    validate_asset_auxiliarypreview_path,
    validate_asset_path,
    validate_download_key_array,
    validate_relative_file_path,
    validate_relative_file_path_array,
)

NAMES_WITH_DOTS = [
    "a..b.txt",          # middle
    "..hidden",          # leading
    "trailing..",        # trailing
    "dir..x/file.txt",   # in a folder name
    "dir/a...b",         # three dots are a name
    "dir/..\u00e9\u4e2d..",  # unicode around the dots
    "a../b",
    "x/..a/..b/c",
]

TRAVERSAL = [
    "a/../x",
    "../x",
    "a/..",
    "..",
    "/..",
    "a/b/../../c",
    "a\\..\\x",          # backslash separators
    "..\\x",
    "a/..\\x",           # mixed
    "a\\../x",
    "site/../x",
]


@pytest.mark.unit
class TestHelper:
    @pytest.mark.parametrize("value", NAMES_WITH_DOTS)
    def test_names_with_dots_are_no_segment(self, value):
        assert has_dot_dot_segment(value) is False

    @pytest.mark.parametrize("value", TRAVERSAL)
    def test_dot_dot_segments_are_found(self, value):
        assert has_dot_dot_segment(value) is True

    @pytest.mark.parametrize("value", [
        "a/%2e%2e/x", "a/%2E%2E/x", "a/.%2e/x", "a/..%2fx", "a/..%5cx", "a%2f..%2fx",
        "a/%252e%252e/x",   # double encoded
        "%2e%2e",
    ])
    def test_percent_encoded_dot_dot_segments_are_found(self, value):
        assert has_dot_dot_segment(value) is True

    @pytest.mark.parametrize("value", ["a%2eb..", "a/%2e%2eb/x", "100%25/a..b"])
    def test_percent_sequences_inside_names_are_names(self, value):
        assert has_dot_dot_segment(value) is False

    def test_a_lone_dot_segment_is_not_this_rule(self):
        assert has_dot_dot_segment("a/./x") is False


@pytest.mark.unit
class TestValidators:
    @pytest.mark.parametrize("name", NAMES_WITH_DOTS)
    def test_relative_file_path_accepts_names(self, name):
        assert validate_relative_file_path("key", "/" + name) == (True, "")

    @pytest.mark.parametrize("name", TRAVERSAL)
    def test_relative_file_path_refuses_traversal(self, name):
        valid, message = validate_relative_file_path("key", "/" + name.lstrip("/"))
        assert valid is False
        assert "'..' path segment" in message

    def test_relative_file_path_array(self):
        assert validate_relative_file_path_array("keys", ["/a..b.txt", "/..hidden"]) == (True, "")
        valid, _ = validate_relative_file_path_array("keys", ["/a..b.txt", "/a/../x"])
        assert valid is False

    @pytest.mark.parametrize("name", NAMES_WITH_DOTS)
    def test_download_key_array_accepts_names(self, name):
        assert validate_download_key_array("keys", [name, "/" + name]) == (True, "")

    @pytest.mark.parametrize("name", TRAVERSAL)
    def test_download_key_array_refuses_traversal(self, name):
        valid, message = validate_download_key_array("keys", ["ok.txt", name])
        assert valid is False
        assert "'..' path segment" in message

    @pytest.mark.parametrize("name", NAMES_WITH_DOTS)
    def test_asset_path_accepts_names(self, name):
        assert validate_asset_path("path", "asset1/" + name, False) == (True, "")
        assert validate_asset_path("path", "asset1/" + name + "/", True) == (True, "")

    @pytest.mark.parametrize("name", TRAVERSAL)
    def test_asset_path_refuses_traversal(self, name):
        for is_folder, suffix in ((False, ""), (True, "/")):
            valid, message = validate_asset_path("path", "asset1/" + name.lstrip("/") + suffix, is_folder)
            assert valid is False
            assert "'..' path segment" in message

    @pytest.mark.parametrize("name", NAMES_WITH_DOTS)
    def test_auxiliary_preview_path_accepts_names(self, name):
        assert validate_asset_auxiliarypreview_path("path", "scans/" + name + "/preview/r/octree.bin") == (True, "")

    @pytest.mark.parametrize("name", TRAVERSAL)
    def test_auxiliary_preview_path_refuses_traversal(self, name):
        valid, message = validate_asset_auxiliarypreview_path(
            "path", "scans/model.e57/preview/" + name.lstrip("/") + "/x.bin")
        assert valid is False
        assert "'..' path segment" in message
        valid, _ = validate_asset_auxiliarypreview_path("path", "scans/" + name.lstrip("/") + "/preview/x.bin")
        assert valid is False


@pytest.mark.unit
class TestModels:
    @pytest.mark.parametrize("key,ok", [
        ("/a..b.txt", True), ("/..hidden", True), ("/dir..x/file.txt", True),
        ("/a/../x", False), ("/..", False), ("/a\\..\\x", False), ("/a\\b", False),
    ])
    def test_execute_input_file_relative_key(self, key, ok):
        from pydantic import ValidationError
        from models.executions import ExecuteInputFileModel
        args = dict(databaseId="db-one", assetId="asset1", relativeFileKey=key)
        if ok:
            assert ExecuteInputFileModel(**args).relativeFileKey == key
        else:
            with pytest.raises(ValidationError):
                ExecuteInputFileModel(**args)


@pytest.mark.unit
class TestBucketExistingKey:
    @pytest.mark.parametrize("key,ok", [
        ("site..a/folder/", True), ("..hidden/", True), ("dir/a..b", True),
        ("site/../x/", False), ("../x", False), ("a/..", False), ("..", False),
    ])
    def test_create_asset_bucket_existing_key(self, key, ok):
        from pydantic import ValidationError
        from models.assetsV3 import CreateAssetRequestModel
        args = dict(databaseId="db-one", assetName="n", description="desc", isDistributable=True,
                    bucketExistingKey=key)
        if ok:
            assert CreateAssetRequestModel(**args).bucketExistingKey == key
        else:
            with pytest.raises(ValidationError):
                CreateAssetRequestModel(**args)
