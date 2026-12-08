# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The auxiliary base prefix of a key is bounded to that key: trailing slashes are kept literally."""

import os

import pytest

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "test-asset-file-versions-table")

from backend.backend.common import assetLocations  # noqa: E402
from backend.backend.handlers.assets import assetFiles, assetVersions  # noqa: E402

BUILDERS = [
    pytest.param(assetLocations.aux_bucket_file_base, id="assetLocations"),
    pytest.param(assetFiles.aux_bucket_asset_file_base, id="assetFiles"),
    pytest.param(assetVersions.aux_bucket_asset_file_base, id="assetVersions"),
]


@pytest.mark.unit
@pytest.mark.parametrize("build", BUILDERS)
@pytest.mark.parametrize("key,expected", [
    ("a//", "db1/a//"),
    ("a//b//", "db1/a//b//"),
    ("/a//", "db1/a//"),
    ("a/", "db1/a/"),
    ("a", "db1/a/"),
    ("a//b", "db1/a//b/"),
])
def test_base_is_literal(build, key, expected):
    assert build("db1", key) == expected


@pytest.mark.unit
@pytest.mark.parametrize("build", BUILDERS)
@pytest.mark.parametrize("key", ["a//", "a//b//"])
def test_base_never_reaches_the_shorter_sibling_base(build, key):
    """A key ending in '//' must not produce the prefix of the same key with one slash."""
    base = build("db1", key)
    sibling = build("db1", key.rstrip("/") + "/")
    assert base != sibling
    assert base.startswith(sibling)
    assert not sibling.startswith(base)


@pytest.mark.unit
@pytest.mark.parametrize("build", BUILDERS)
@pytest.mark.parametrize("key", ["", "/", "//"])
def test_slash_only_key_is_the_database_base(build, key):
    assert build("db1", key) == "db1/"
