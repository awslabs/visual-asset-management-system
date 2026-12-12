# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""File keys and paths refuse '..' as a whole segment and accept two dots inside a name.

Bucket sync registers keys such as 'a..b.txt', '..hidden' and 'dir..x/file.txt'; they are ordinary S3
keys, so every file route has to accept them while a real traversal ('a/../x', '/..', '../x', a
backslash-separated '..') stays refused.
"""

import pytest

from common.validators import (
    DOT_DOT_SEGMENT_MESSAGE,
    ENCODED_DOT_DOT_SEGMENT_MESSAGE,
    NESTED_PERCENT_ENCODING_MESSAGE,
    dot_dot_segment_refusal,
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

# A segment that is '..' once the whitespace and NUL characters around it are removed
PADDED_TRAVERSAL = [
    "a/.. /x",
    "a/ ../x",
    "a/ .. /x",
    "a/..\t/x",
    "a/\n../x",
    "a/..\r/x",
    "a/\x0b..\x0c/x",
    "a/..\x00/x",
    "a/\x00../x",
    "a/\x00 ..\x00 /x",
    "a/\u00a0../x",
    "a/..\u3000/x",
    "a/..\u2028/x",
    "a/\ufeff../x",
    "a\\.. \\x",
    ".. /x",
    "a/ ..",
]

# Whitespace inside or next to a longer name keeps it a name
PADDED_NAMES = [
    "dir/.. a/b",
    "dir/a ../b",
    "dir/. ./b",
    "dir/ .../b",
    "dir/... /b",
    "dir/..\u200b/b",    # a zero-width space is not whitespace
]


@pytest.mark.unit
class TestHelper:
    @pytest.mark.parametrize("value", NAMES_WITH_DOTS)
    def test_names_with_dots_are_no_segment(self, value):
        assert has_dot_dot_segment(value) is False

    @pytest.mark.parametrize("value", TRAVERSAL)
    def test_dot_dot_segments_are_found(self, value):
        assert has_dot_dot_segment(value) is True

    @pytest.mark.parametrize("value", PADDED_TRAVERSAL)
    def test_padded_dot_dot_segments_are_found(self, value):
        assert has_dot_dot_segment(value) is True
        assert dot_dot_segment_refusal(value) == DOT_DOT_SEGMENT_MESSAGE

    @pytest.mark.parametrize("value", PADDED_NAMES)
    def test_padded_names_are_no_segment(self, value):
        assert has_dot_dot_segment(value) is False

    @pytest.mark.parametrize("value", [
        "a/%2e%2e/x", "a/%2E%2E/x", "a/.%2e/x", "a/..%2fx", "a/..%5cx", "a%2f..%2fx",
        "a/%252e%252e/x",   # double encoded
        "a/%25252e%25252e/x",   # triple encoded
        "%2e%2e",
        "a/..%20/x", "a/%20../x", "a/..%00/x", "a/%00%2e%2e/x", "a/..%09/x", "a/..%c2%a0/x",
        "a/..%2520/x",      # encoded padding, double encoded
        # four layers: no decode the check reads shows the segment, so only the refusal of a value
        # still changing after the third decode stops it
        "a/%2525252e%2525252e/x",
    ])
    def test_percent_encoded_dot_dot_segments_are_found(self, value):
        assert has_dot_dot_segment(value) is True

    @pytest.mark.parametrize("value", ["a%2eb..", "a/%2e%2eb/x", "100%25/a..b", "a/..%20b/x", "a/%25%25/b"])
    def test_percent_sequences_inside_names_are_names(self, value):
        assert has_dot_dot_segment(value) is False

    def test_a_lone_dot_segment_is_not_this_rule(self):
        assert has_dot_dot_segment("a/./x") is False


@pytest.mark.unit
class TestRefusalMessages:
    @pytest.mark.parametrize("value", ["a/../x", "..", "a\\..\\x", "a/.. /x"])
    def test_a_written_segment_is_named_as_written(self, value):
        assert dot_dot_segment_refusal(value) == DOT_DOT_SEGMENT_MESSAGE

    @pytest.mark.parametrize("value", ["a/%2e%2e/x", "a/%252e%252e/x", "a/..%2fx", "a%2f..%2fx", "a/..%20/x"])
    def test_an_encoded_segment_is_named_as_encoded(self, value):
        assert dot_dot_segment_refusal(value) == ENCODED_DOT_DOT_SEGMENT_MESSAGE

    @pytest.mark.parametrize("value", ["a/%2525252e%2525252e/x", "100%25252525.txt", "a/%2525252525/b"])
    def test_deeper_encoding_is_named_as_such(self, value):
        assert dot_dot_segment_refusal(value) == NESTED_PERCENT_ENCODING_MESSAGE
        assert "'..'" not in NESTED_PERCENT_ENCODING_MESSAGE

    @pytest.mark.parametrize("value", ["a..b.txt", "dir/..hidden", "100%25/a..b", "a/%25252e/b"])
    def test_accepted_values_have_no_refusal(self, value):
        assert dot_dot_segment_refusal(value) == ""

    @pytest.mark.parametrize("value,message", [
        ("/a/%2e%2e/x", ENCODED_DOT_DOT_SEGMENT_MESSAGE),
        ("/a/%2525252e%2525252e/x", NESTED_PERCENT_ENCODING_MESSAGE),
        ("/a/../x", DOT_DOT_SEGMENT_MESSAGE),
        ("/a/.. /x", DOT_DOT_SEGMENT_MESSAGE),
        ("/a/\x00../x", DOT_DOT_SEGMENT_MESSAGE),
        ("/a/..%20/x", ENCODED_DOT_DOT_SEGMENT_MESSAGE),
    ])
    def test_every_validator_reports_the_fitting_message(self, value, message):
        expected = (False, "key is invalid. " + message)
        assert validate_relative_file_path("key", value) == expected
        assert validate_relative_file_path_array("key", ["/ok.txt", value]) == expected
        assert validate_download_key_array("key", ["/ok.txt", value]) == expected
        assert validate_asset_path("key", "asset1" + value, False) == expected
        assert validate_asset_path("key", "asset1" + value + "/", True) == expected
        assert validate_asset_auxiliarypreview_path("key", "scans/m.e57/preview" + value) == expected

    @pytest.mark.parametrize("value,message", [
        ("/a/%2e%2e/x", ENCODED_DOT_DOT_SEGMENT_MESSAGE),
        ("/a/%2525252e%2525252e/x", NESTED_PERCENT_ENCODING_MESSAGE),
        ("/a/../x", DOT_DOT_SEGMENT_MESSAGE),
        ("/a/ .. /x", DOT_DOT_SEGMENT_MESSAGE),
    ])
    def test_execute_input_file_key_reports_the_fitting_message(self, value, message):
        from pydantic import ValidationError
        from models.executions import ExecuteInputFileModel
        with pytest.raises(ValidationError) as raised:
            ExecuteInputFileModel(databaseId="db-one", assetId="asset1", relativeFileKey=value)
        assert "relativeFileKey is invalid. " + message in str(raised.value)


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
