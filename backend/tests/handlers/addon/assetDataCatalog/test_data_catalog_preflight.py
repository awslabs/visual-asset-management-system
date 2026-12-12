# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pre-flight for an existing catalog/ folder (spec 5.5): the listing rules, the page and key bounds, and the
module's purity (standard library only)."""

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
PREFIX = ROOT + "catalog/"
SCHEMA_KEY = PREFIX + "schema.json"
VALID = b'{"schemaVersion": 1, "tables": []}'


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


def listing(keys, truncated=False, token=None):
    response = {"Contents": [{"Key": key, "Size": 1} for key in keys], "IsTruncated": truncated,
                "KeyCount": len(keys), "Name": BUCKET, "Prefix": PREFIX}
    if token:
        response["NextContinuationToken"] = token
    return response


def run(keys, schema_bytes=VALID, validator=None, reads=None):
    s3 = client()
    validator = validator or Spy()
    with Stubber(s3) as stub:
        stub.add_response("list_objects_v2", listing(keys),
                          {"Bucket": BUCKET, "Prefix": PREFIX, "MaxKeys": 1000})
        if (SCHEMA_KEY in keys) if reads is None else reads:
            stub.add_response("get_object", {"Body": io.BytesIO(schema_bytes)},
                              {"Bucket": BUCKET, "Key": SCHEMA_KEY, "Range": "bytes=0-262144"})
        result = preflight.run_preflight(s3, BUCKET, ROOT, validator)
        stub.assert_no_pending_responses()
    return result, validator


def test_an_empty_catalog_folder_is_ok():
    result, validator = run([])
    assert result.ok and result.reason is None and validator.received == []


def test_the_folder_marker_alone_is_ok():
    assert run([PREFIX])[0].ok
    assert run([PREFIX, PREFIX + "tables/"])[0].ok


def test_a_valid_schema_plus_objects_under_tables_is_ok():
    result, validator = run([SCHEMA_KEY, PREFIX + "tables/x/r1/part-all-00000.parquet", PREFIX + "tables/x/"])
    assert result.ok and validator.received == [VALID]


def test_a_valid_schema_alone_is_ok():
    assert run([SCHEMA_KEY])[0].ok


def test_a_foreign_object_is_a_conflict():
    result, _ = run([SCHEMA_KEY, PREFIX + "notes.txt"], reads=False)
    assert (result.ok, result.reason) == (False, "catalogFolderConflict")


def test_a_foreign_object_without_a_schema_is_a_conflict_and_a_table_file_without_a_schema_too():
    assert run([PREFIX + "notes.txt"])[0].reason == "catalogFolderConflict"
    assert run([PREFIX + "tables/x/a.parquet"])[0].reason == "catalogFolderConflict"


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
        stub.add_response("list_objects_v2", listing([SCHEMA_KEY]))
        stub.add_client_error("get_object", service_error_code="NoSuchKey")
        assert preflight.run_preflight(s3, BUCKET, ROOT, Spy()).reason == "catalogFolderConflict"


def test_other_read_errors_propagate():
    s3 = client()
    with Stubber(s3) as stub:
        stub.add_response("list_objects_v2", listing([SCHEMA_KEY]))
        stub.add_client_error("get_object", service_error_code="AccessDenied")
        with pytest.raises(Exception):
            preflight.run_preflight(s3, BUCKET, ROOT, Spy())


def test_every_call_carries_the_page_size_and_prefix_and_listing_stops_after_10000_keys():
    s3 = client()
    with Stubber(s3) as stub:
        for page in range(11):
            keys = [f"{PREFIX}tables/t/r/part-{page:02d}-{index:04d}.parquet" for index in range(1000)]
            expected = {"Bucket": BUCKET, "Prefix": PREFIX, "MaxKeys": 1000}
            if page:
                expected["ContinuationToken"] = f"t{page - 1}"
            stub.add_response("list_objects_v2", listing(keys, True, f"t{page}"), expected)
        stub.add_response("get_object", {"Body": io.BytesIO(VALID)})
        # The schema is not in the first 10,000 keys: tables only, so the folder holds table files without
        # a schema the pre-flight has seen.
        result = preflight.run_preflight(s3, BUCKET, ROOT, Spy())
        assert result.reason == "catalogFolderConflict"
        assert len(stub._queue) == 2    # the eleventh page and the get_object were never requested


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
