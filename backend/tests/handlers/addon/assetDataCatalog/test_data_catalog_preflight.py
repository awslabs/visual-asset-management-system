# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pre-flight for an existing .vams-catalog/ folder: the listing rules, the page and key bounds, the
foreign object behind a long list of table files, and the module's purity (standard library only)."""

import ast
import io
import sys
from pathlib import Path

import boto3
import pytest
from botocore.stub import Stubber

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogPreflight as preflight

pytestmark = pytest.mark.unit

BUCKET = "assets-bucket"
ROOT = "db/asset1/"
PREFIX = ROOT + ".vams-catalog/"
TABLES = PREFIX + "tables/"
SCHEMA_KEY = PREFIX + "schema.json"
VALID = b'{"schemaVersion": 1, "tables": []}'
CHILDREN = {"Bucket": BUCKET, "Prefix": PREFIX, "MaxKeys": 1000, "Delimiter": "/"}


class Spy:
    """A validator that accepts one fixed byte string and records what it was given."""

    def __init__(self, accepted=VALID):
        self.accepted = accepted
        self.received = []

    def __call__(self, data):
        self.received.append(data)
        return data == self.accepted


def client():
    return boto3.client("s3", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")


def children_page(keys, truncated=False, token=None):
    """The answer S3 gives for Prefix=.vams-catalog/ and Delimiter=/: direct children and rolled-up folders."""
    contents, prefixes = [], []
    for key in keys:
        relative = key[len(PREFIX):]
        if "/" in relative and relative != "":
            folder = PREFIX + relative.split("/", 1)[0] + "/"
            if folder not in prefixes:
                prefixes.append(folder)
        else:
            contents.append({"Key": key, "Size": 1})
    response = {"Contents": contents, "CommonPrefixes": [{"Prefix": item} for item in prefixes],
                "IsTruncated": truncated, "KeyCount": len(contents) + len(prefixes), "Name": BUCKET,
                "Prefix": PREFIX}
    if token:
        response["NextContinuationToken"] = token
    return response


def tables_page(keys, truncated=False, token=None):
    response = {"Contents": [{"Key": key, "Size": 1} for key in keys], "IsTruncated": truncated,
                "KeyCount": len(keys), "Name": BUCKET, "Prefix": TABLES}
    if token:
        response["NextContinuationToken"] = token
    return response


def run(keys, schema_bytes=VALID, validator=None, reads=None, table_keys=None):
    """``keys`` are the objects of .vams-catalog/ as S3 holds them; the stubs answer the calls the module should make."""
    s3 = client()
    validator = validator or Spy()
    with Stubber(s3) as stub:
        stub.add_response("list_objects_v2", children_page(keys), CHILDREN)
        if (SCHEMA_KEY in keys) if reads is None else reads:
            stub.add_response("get_object", {"Body": io.BytesIO(schema_bytes)},
                              {"Bucket": BUCKET, "Key": SCHEMA_KEY, "Range": "bytes=0-262144"})
        if table_keys is not None:
            stub.add_response("list_objects_v2", tables_page(table_keys),
                              {"Bucket": BUCKET, "Prefix": TABLES, "MaxKeys": 1000})
        result = preflight.run_preflight(s3, BUCKET, ROOT, validator)
        stub.assert_no_pending_responses()
    return result, validator


def test_an_empty_catalog_folder_is_ok():
    result, validator = run([])
    assert result.ok and result.reason is None and validator.received == []


def test_the_folder_marker_alone_is_ok():
    assert run([PREFIX])[0].ok


def test_an_empty_tables_folder_is_ok():
    assert run([PREFIX, TABLES], table_keys=[TABLES])[0].ok
    assert run([TABLES], table_keys=[])[0].ok


def test_a_valid_schema_plus_objects_under_tables_is_ok_without_listing_tables():
    result, validator = run([SCHEMA_KEY, TABLES + "x/r1/part-all-00000.parquet", TABLES + "x/"])
    assert result.ok and validator.received == [VALID]


def test_a_valid_schema_alone_is_ok():
    assert run([SCHEMA_KEY])[0].ok


def test_a_foreign_object_is_a_conflict():
    result, _ = run([SCHEMA_KEY, PREFIX + "notes.txt"], reads=False)
    assert (result.ok, result.reason) == (False, "catalogFolderConflict")


def test_a_foreign_folder_is_a_conflict():
    assert run([SCHEMA_KEY, PREFIX + "notes/a.txt"], reads=False)[0].reason == "catalogFolderConflict"
    assert run([PREFIX + "tablesX/a.parquet"], reads=False)[0].reason == "catalogFolderConflict"


def test_the_ros2_job_folder_is_not_a_conflict_with_or_without_a_schema():
    """The ROS 2 batch jobs write under .vams-catalog/ros2/<run>/: a job before or after a build must not stop the build."""
    ros2 = PREFIX + "ros2/run-1/cam-0011aabb/frame_0000000000000000001_000000.png"
    assert run([SCHEMA_KEY, ros2, TABLES + "x/a.parquet"])[0].ok
    assert run([ros2])[0].ok
    assert run([PREFIX, ros2], table_keys=None)[0].ok
    # a similarly named folder, or a file named ros2, is still foreign
    assert run([SCHEMA_KEY, PREFIX + "ros2x/a"], reads=False)[0].reason == "catalogFolderConflict"
    assert run([SCHEMA_KEY, PREFIX + "ros2"], reads=False)[0].reason == "catalogFolderConflict"


def test_table_files_without_a_schema_are_a_conflict():
    result, _ = run([TABLES + "x/a.parquet"], table_keys=[TABLES, TABLES + "x/a.parquet"])
    assert result.reason == "catalogFolderConflict"


OWN_INDEX = TABLES + "file_index/0123456789ab/part-all-00000.parquet"


def test_the_catalogs_own_file_index_without_a_schema_is_not_a_conflict():
    """A rebuild over the catalog's own leftovers (only its file_index part, no schema.json) proceeds."""
    keys = [TABLES, TABLES + "file_index/", TABLES + "file_index/0123456789ab/", OWN_INDEX]
    result, validator = run([TABLES + "file_index/0123456789ab/part-all-00000.parquet"], table_keys=keys)
    assert result.ok and validator.received == []
    assert run([TABLES], table_keys=[OWN_INDEX, TABLES + "file_index/fedcba987654/part-all-00000.parquet"])[0].ok


@pytest.mark.parametrize("key", [
    TABLES + "x/a.parquet",
    TABLES + "file_index/0123456789ab/part-all-00001.parquet",
    TABLES + "file_index/0123456789ab/notes.txt",
    TABLES + "file_index/0123456789ab/sub/part-all-00000.parquet",
    TABLES + "file_index/0123456789a/part-all-00000.parquet",
    TABLES + "file_index/0123456789AB/part-all-00000.parquet",
    TABLES + "file_index/part-all-00000.parquet",
    TABLES + "file_index2/0123456789ab/part-all-00000.parquet",
    TABLES + "other/0123456789ab/part-all-00000.parquet",
    TABLES + "x/file_index/0123456789ab/part-all-00000.parquet",
    TABLES + "file_index/0123456789ab/part-all-00000.parquet\n",
])
def test_user_content_beside_the_catalogs_own_file_index_is_still_a_conflict(key):
    result, _ = run([TABLES], table_keys=[OWN_INDEX, key])
    assert result.reason == "catalogFolderConflict"


def test_a_user_file_listed_before_the_own_file_index_is_still_a_conflict():
    assert run([TABLES], table_keys=[TABLES + "a/b.csv", OWN_INDEX])[0].reason == "catalogFolderConflict"


def test_a_schema_the_validator_refuses_is_a_conflict_and_the_validator_got_the_bytes():
    result, validator = run([SCHEMA_KEY], schema_bytes=b"{", validator=Spy())
    assert result.reason == "catalogFolderConflict" and validator.received == [b"{"]


def test_a_validator_that_raises_is_a_refusal():
    def boom(_data):
        raise RuntimeError("x")
    assert run([SCHEMA_KEY], validator=boom)[0].reason == "catalogFolderConflict"


def test_a_schema_that_vanishes_between_list_and_read_is_a_conflict():
    s3 = client()
    with Stubber(s3) as stub:
        stub.add_response("list_objects_v2", children_page([SCHEMA_KEY]))
        stub.add_client_error("get_object", service_error_code="NoSuchKey")
        assert preflight.run_preflight(s3, BUCKET, ROOT, Spy()).reason == "catalogFolderConflict"


def test_other_read_errors_propagate():
    s3 = client()
    with Stubber(s3) as stub:
        stub.add_response("list_objects_v2", children_page([SCHEMA_KEY]))
        stub.add_client_error("get_object", service_error_code="AccessDenied")
        with pytest.raises(Exception):
            preflight.run_preflight(s3, BUCKET, ROOT, Spy())


def test_a_foreign_object_behind_ten_thousand_table_keys_is_found():
    """The old listing stopped at 10,000 keys of .vams-catalog/ and never reached a key after .vams-catalog/tables/."""
    s3 = client()
    with Stubber(s3) as stub:
        stub.add_response("list_objects_v2", children_page([SCHEMA_KEY, TABLES + "x/a.parquet", PREFIX + "zzz.bin"]),
                          CHILDREN)
        assert preflight.run_preflight(s3, BUCKET, ROOT, Spy()).reason == "catalogFolderConflict"
        stub.assert_no_pending_responses()


def test_the_tables_probe_stops_after_10000_marker_keys_and_refuses():
    s3 = client()
    with Stubber(s3) as stub:
        stub.add_response("list_objects_v2", children_page([TABLES]), CHILDREN)
        for page in range(10):
            keys = [f"{TABLES}m{page:02d}{index:04d}/" for index in range(1000)]
            expected = {"Bucket": BUCKET, "Prefix": TABLES, "MaxKeys": 1000}
            if page:
                expected["ContinuationToken"] = f"t{page - 1}"
            stub.add_response("list_objects_v2", tables_page(keys, True, f"t{page}"), expected)
        stub.add_response("list_objects_v2", tables_page([TABLES + "late.parquet"]))
        assert preflight.run_preflight(s3, BUCKET, ROOT, Spy()).reason == "catalogFolderConflict"
        assert len(stub._queue) == 1     # the eleventh page was never requested


def test_the_constants_are_the_spec_values():
    assert (preflight.PREFLIGHT_PAGE_SIZE, preflight.PREFLIGHT_KEY_LIMIT) == (1000, 10000)


def test_module_imports_only_the_standard_library():
    def top_level_names(source):
        names = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names.add(node.module.split(".")[0])
        return names

    control = top_level_names("import boto3\nfrom models.addon import assetDataCatalog\n")
    assert control == {"boto3", "models"}
    names = top_level_names(Path(preflight.__file__).read_text(encoding="utf-8"))
    assert names and not (names - set(sys.stdlib_module_names))
