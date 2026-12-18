# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Key derivation for the Asset Data Catalog: golden values over the spec vectors, the agreement with core's
asset-location arithmetic, and the module's purity."""

import ast
import hashlib
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogKeys as keys
from common import assetLocations, catalogPaths
from common import addonAssetCapabilities as lane

pytestmark = pytest.mark.unit

DB = "db-golden"
ASSET = "asset-golden"
KEY = "/runs/day 1/a+b é#2.csv"
VER = "3HL4kqtJlcpXroDTDmJ.rmSpXd3dIbrHY"
SH = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
SHA1_OF_KEY = "5e672410fc98e9a974f383312d95c388e1c22acc"
MODULE = Path(keys.__file__)

REGISTRATION = {"bucketId": "b1", "bucketName": "bkt", "baseAssetsPrefix": ""}

# (root, S3 key, path)
VECTORS = [
    ("a1/", "a1/x", "/x"),
    ("a1/", "a1//x", "//x"),
    ("a1/", "a1///x", "///x"),
    ("a1/", "a1/a//b", "/a//b"),
    ("a1/", "a1/sub/y", "/sub/y"),
    ("scans/a1/", "scans/a1/x", "/x"),
    ("scans/a1/", "scans/a1//x", "//x"),
    ("team1/dbA/a9/", "team1/dbA/a9/x", "/x"),
    ("team1/dbA/a9/", "team1/dbA/a9//x", "//x"),
]
NOT_CONTAINED = [("team1/dbA/a9/", "team1/dbB/a9/x"), ("a1/", "a10/x")]


def test_db_key_golden():
    assert keys.db_key(DB) == "82ccd257aa80e8b3620bdfc1504d5a3f"


def test_asset_key_golden():
    assert keys.asset_key(DB, ASSET) == "9a4e9bcfbcc79d7d93b0044dd24e7428"


def test_source_key_golden():
    assert keys.source_key(KEY) == "5e672410fc98"


def test_run_key_golden():
    assert keys.run_key("3f2a9c1e-0b7d-4e55-9a61-2c8d4b7e9f10") == "d50fab06ae0a"
    assert keys.run_key("prune-00000000-0000-4000-8000-000000000000") == "cf788bdba757"


def test_file_record_key_golden():
    assert keys.file_record_key(KEY, VER) == f"FILE#{SHA1_OF_KEY}#{VER}"


def test_claim_record_key_golden():
    assert keys.claim_record_key(KEY, VER, SH) == f"CLAIM#{SHA1_OF_KEY}#{VER}#{SH}"


def test_single_file_run_id_golden():
    assert keys.single_file_run_id(DB, ASSET, KEY, VER) == "2aac7f7376c808baa931690523fb1d22"
    assert keys.single_file_run_id(DB, ASSET, KEY, "null") == "e94eef0f96a98955c8f7fbf0183510ab"


def test_canonical_relative_key_golden():
    s3_key = "xyz/asset-golden/runs/day 1/a+b é#2.csv"
    assert keys.canonical_relative_key("xyz/asset-golden/", s3_key) == KEY
    assert keys.object_key("xyz/asset-golden/", KEY) == s3_key


@pytest.mark.parametrize("root", ["xyz/asset-golden", ""])
def test_canonical_relative_key_needs_a_folder_root(root):
    with pytest.raises(keys.NonCanonicalKeyError):
        keys.canonical_relative_key(root, "xyz/asset-golden/runs/a.csv")


def test_canonical_relative_key_never_decodes():
    assert keys.canonical_relative_key("xyz/asset-golden/", "xyz/asset-golden/a%20b.csv") == "/a%20b.csv"


def test_canonical_relative_key_rejects_a_key_outside_the_root():
    for outside in ("xyz/asset-goldenX/a.csv", "other/a.csv"):
        with pytest.raises(keys.NonCanonicalKeyError):
            keys.canonical_relative_key("xyz/asset-golden/", outside)
    assert keys.canonical_relative_key("xyz/asset-golden/", "xyz/asset-golden/") == "/"
    assert keys.is_canonical_relative_key("/") is False


@pytest.mark.parametrize("root,s3_key,path", VECTORS)
def test_key_vectors(root, s3_key, path):
    assert keys.canonical_relative_key(root, s3_key) == path
    assert keys.object_key(root, path) == s3_key


def test_empty_segment_path_is_a_different_file():
    assert keys.canonical_relative_key("a1/", "a1//x") != keys.canonical_relative_key("a1/", "a1/x")
    assert keys.object_key("a1/", "//x") != keys.object_key("a1/", "/x")


def test_key_vectors_that_raise():
    for root, s3_key in NOT_CONTAINED:
        with pytest.raises(keys.NonCanonicalKeyError):
            keys.canonical_relative_key(root, s3_key)
    with pytest.raises(keys.NonCanonicalKeyError):
        keys.object_key("a1/", "x")


@pytest.mark.parametrize("root,s3_key,path", VECTORS)
def test_arithmetic_agrees_with_assetLocations(root, s3_key, path):
    assert keys.canonical_relative_key(root, s3_key) == assetLocations.relative_path_in(root, s3_key)
    assert keys.object_key(root, path) == assetLocations.object_key_for_path(root, path)


@pytest.mark.parametrize("root,s3_key", NOT_CONTAINED)
def test_not_contained_keys_are_none_in_core(root, s3_key):
    assert assetLocations.relative_path_in(root, s3_key) is None


def test_the_leading_slash_location_is_normalised_first():
    assert assetLocations.normalize_location("/scans/a1/") == "scans/a1/"


@pytest.mark.parametrize("root,s3_key,path", VECTORS)
def test_canonical_relative_key_agrees_with_catalogPaths(root, s3_key, path):
    row = {"assetLocation": {"Key": root}}
    assert catalogPaths.canonical_relative_key(row, s3_key, REGISTRATION) == path


@pytest.mark.parametrize("root,s3_key", NOT_CONTAINED)
def test_catalogPaths_is_none_where_this_raises(root, s3_key):
    row = {"assetLocation": {"Key": root}}
    assert catalogPaths.canonical_relative_key(row, s3_key, REGISTRATION) is None


@pytest.mark.parametrize("path,expected", [("/x", False), ("//x", True), ("///x", True), ("/a//b.csv", True),
                                           ("/sub/y", False), ("/a/", False)])
def test_has_empty_segment(path, expected):
    assert keys.has_empty_segment(path) is expected


def test_empty_segment_reason_name():
    assert keys.EMPTY_SEGMENT_REASON == "emptySegment"


@pytest.mark.parametrize("value,expected", [("/x", True), ("/sub/y", True), ("x", False), ("/", False),
                                            ("/a/", False), ("//x", False), ("/a//b", False),
                                            ("/a/./b", False), ("/a/../b", False)])
def test_is_canonical_relative_key(value, expected):
    assert keys.is_canonical_relative_key(value) is expected


@pytest.mark.parametrize("bad", ["runs/a.csv", "//a", "/a/", "/"])
def test_key_functions_reject_non_canonical_keys(bad):
    with pytest.raises(keys.NonCanonicalKeyError):
        keys.source_key(bad)
    with pytest.raises(keys.NonCanonicalKeyError):
        keys.file_record_key(bad, VER)
    with pytest.raises(keys.NonCanonicalKeyError):
        keys.claim_record_key(bad, VER, SH)
    with pytest.raises(keys.NonCanonicalKeyError):
        keys.single_file_run_id(DB, ASSET, bad, VER)


def test_version_id_and_schema_hash_are_validated():
    with pytest.raises(ValueError):
        keys.file_record_key(KEY, "")
    with pytest.raises(ValueError):
        keys.single_file_run_id(DB, ASSET, KEY, "")
    for bad in ("", "ABC", SH.upper(), SH[:-1]):
        with pytest.raises(ValueError):
            keys.claim_record_key(KEY, VER, bad)
    assert keys.file_record_key(KEY, "null").endswith("#null")


def test_no_strip_on_a_relative_path():
    source = MODULE.read_text(encoding="utf-8")
    assert "lstrip(" not in source and 'strip("/")' not in source
    # Control: the file does hold the slice-based prefix test.
    assert "startswith(" in source


def test_run_key_rejects_an_empty_run_source():
    with pytest.raises(ValueError) as raised:
        keys.run_key("")
    assert not isinstance(raised.value, keys.NonCanonicalKeyError)


def test_asset_key_rejects_hash_in_ids():
    with pytest.raises(ValueError):
        keys.asset_key("db#1", "a1")
    with pytest.raises(ValueError):
        keys.asset_key("db1", "a#1")


def test_source_key_never_collides_with_file_index():
    value = keys.source_key(KEY)
    assert value != keys.FILE_INDEX_SOURCE_KEY == "all"
    assert len(value) == 12 and int(value, 16) >= 0


def test_module_imports_no_aws_sdk():
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not imported & {"boto3", "botocore"}
    # Standard library only, so the pipeline can vendor the file.
    assert imported <= {"copy", "hashlib", "json", "re"}


def test_capability_id_matches_the_lane_constant():
    assert keys.DATA_CATALOG_INDEXABLE_CAPABILITY_ID == lane.DATA_CATALOG_INDEXABLE_CAPABILITY_ID


def _assert_vendored_copy_matches(pipeline_dir: Path, canonical: Path) -> None:
    """Fail unless ``pipeline_dir`` holds ``lambda/dataCatalogKeys.py`` byte for byte equal to ``canonical``."""
    vendored = pipeline_dir / "lambda" / "dataCatalogKeys.py"
    assert vendored.is_file(), f"{pipeline_dir} exists but holds no vendored copy at {vendored}"
    assert hashlib.md5(vendored.read_bytes()).hexdigest() == hashlib.md5(  # nosec B324 - a parity check
        canonical.read_bytes()).hexdigest(), f"{vendored} differs from {canonical}"


def test_the_vendored_pipeline_copy_is_byte_identical_once_the_pipeline_exists():
    """Skips only while the pipeline directory does not exist (Task 38). Once it exists, a missing or differing
    copy fails."""
    pipeline_dir = MODULE.parents[5] / "backendPipelines" / "system" / "assetDataCatalog"
    if not pipeline_dir.is_dir():
        pytest.skip("the pipeline directory does not exist yet (Task 38)")
    _assert_vendored_copy_matches(pipeline_dir, MODULE)


def test_the_parity_check_fails_for_a_missing_or_differing_copy_and_passes_for_an_equal_one(tmp_path):
    # Controls: the check is not vacuous.
    pipeline_dir = tmp_path / "assetDataCatalog"
    (pipeline_dir / "lambda").mkdir(parents=True)
    with pytest.raises(AssertionError):  # the directory exists, the copy does not
        _assert_vendored_copy_matches(pipeline_dir, MODULE)
    vendored = pipeline_dir / "lambda" / "dataCatalogKeys.py"
    vendored.write_bytes(MODULE.read_bytes() + b"# drift\n")
    with pytest.raises(AssertionError):
        _assert_vendored_copy_matches(pipeline_dir, MODULE)
    vendored.write_bytes(MODULE.read_bytes())
    _assert_vendored_copy_matches(pipeline_dir, MODULE)


_segment = st.text(alphabet=st.characters(blacklist_characters="/", blacklist_categories=("Cs",)), min_size=0,
                   max_size=8)


@settings(max_examples=200, deadline=None)
@given(root_parts=st.lists(_segment.filter(bool), min_size=1, max_size=3),
       rest_parts=st.lists(st.one_of(_segment, st.sampled_from([".", ".."])), min_size=1, max_size=4))
def test_object_key_inverts_canonical_relative_key(root_parts, rest_parts):
    """Any key under a folder root round trips, keeps every `/` after the first, and agrees with core."""
    root = "/".join(root_parts) + "/"
    s3_key = root + "/".join(rest_parts)
    path = keys.canonical_relative_key(root, s3_key)
    assert path == "/" + "/".join(rest_parts)
    assert keys.object_key(root, path) == s3_key
    assert path == assetLocations.relative_path_in(root, s3_key)
    # Canonical exactly when no segment is empty or a dot segment (so never the root, a folder marker or `//`).
    expected = all(part not in ("", ".", "..") for part in rest_parts)
    assert keys.is_canonical_relative_key(path) is expected



def test_failed_record_key_is_its_own_record():
    sha = hashlib.sha1("/a/b.csv".encode()).hexdigest()
    assert keys.failed_record_key("/a/b.csv", "v1") == f"FAILED#{sha}#v1"
    assert not keys.failed_record_key("/a/b.csv", "v1").startswith("FILE#")
    for bad in (("a.csv", "v1"), ("//a.csv", "v1"), ("/a.csv", "")):
        with pytest.raises(ValueError):
            keys.failed_record_key(*bad)


@pytest.mark.parametrize("canonical,display", [
    ("CRC64NVME:AbC=", "crc64nvme:AbC="), ("SHA256:x/Y+z=", "sha256:x/Y+z="), ("CRC32C:Q==", "crc32c:Q=="),
])
def test_display_content_identity(canonical, display):
    assert keys.display_content_identity(canonical) == display


@pytest.mark.parametrize("bad", ["", "crc64nvme:AbC=", "SHA256", "SHA256:", "SHA 256:x", "SHA256:a b", None, 7])
def test_display_content_identity_refuses_other_text(bad):
    with pytest.raises(ValueError):
        keys.display_content_identity(bad)
