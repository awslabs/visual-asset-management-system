#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The vendored pre-flight in use with the pipeline's own schema validator (spec 5.5)."""

import io
import json
import os

import pytest

from sysdata_catalog_harness import LAMBDA_DIR, REPO_ROOT, load_local

preflight = load_local("dataCatalogPreflight")
schema = load_local("catalogSchema")

pytestmark = pytest.mark.unit

ROOT = "db/asset1/"
PREFIX = ROOT + "catalog/"
CORPUS_PATH = os.path.join(REPO_ROOT, "backend", "tests", "handlers", "addon", "assetDataCatalog", "fixtures",
                           "catalog_schema_corpus.json")
with open(CORPUS_PATH, "r", encoding="utf-8") as _handle:
    MINIMAL = next(case["document"] for case in json.load(_handle) if case["id"] == "minimal")


class FakeS3:
    def __init__(self, objects):
        self.objects = objects

    def list_objects_v2(self, **kwargs):
        prefix = kwargs["Prefix"]
        keys = sorted(key for key in self.objects if key.startswith(prefix))
        if not kwargs.get("Delimiter"):
            return {"Contents": [{"Key": key} for key in keys], "IsTruncated": False}
        contents, prefixes = [], []
        for key in keys:
            relative = key[len(prefix):]
            if "/" in relative:
                folder = prefix + relative.split("/", 1)[0] + "/"
                if {"Prefix": folder} not in prefixes:
                    prefixes.append({"Prefix": folder})
            else:
                contents.append({"Key": key})
        return {"Contents": contents, "CommonPrefixes": prefixes, "IsTruncated": False}

    def get_object(self, **kwargs):
        return {"Body": io.BytesIO(self.objects[kwargs["Key"]])}


def validator(data):
    try:
        schema.parse_catalog_schema(data)
        return True
    except schema.CatalogSchemaInvalid:
        return False


def test_the_pipeline_loads_the_vendored_copy():
    assert os.path.normcase(os.path.abspath(preflight.__file__)) == os.path.normcase(
        os.path.join(LAMBDA_DIR, "dataCatalogPreflight.py"))
    assert os.sep + "backend" + os.sep + "backend" not in preflight.__file__


def test_the_catalog_schema_validator_drives_the_verdict():
    good = FakeS3({PREFIX + "schema.json": json.dumps(MINIMAL).encode("utf-8")})
    assert preflight.run_preflight(good, "b", ROOT, validator).ok
    bad = FakeS3({PREFIX + "schema.json": b"{"})
    assert preflight.run_preflight(bad, "b", ROOT, validator).reason == "catalogFolderConflict"
    empty_schema = FakeS3({PREFIX + "schema.json": b'{"schemaVersion": 1, "tables": []}',
                           PREFIX + "tables/file_index/r1/part-all-00000.parquet": b"x"})
    assert preflight.run_preflight(empty_schema, "b", ROOT, validator).ok


def test_the_catalogs_own_file_index_part_alone_is_not_a_conflict_but_user_content_beside_it_is():
    own = PREFIX + "tables/file_index/0123456789ab/part-all-00000.parquet"
    assert preflight.run_preflight(FakeS3({own: b"x"}), "b", ROOT, validator).ok
    for key in (PREFIX + "tables/x/a.parquet", PREFIX + "tables/file_index/0123456789ab/part-all-00001.parquet",
                PREFIX + "tables/file_index/r1/part-all-00000.parquet",
                PREFIX + "tables/x/file_index/0123456789ab/part-all-00000.parquet",
                PREFIX + "tables/file_index/0123456789ab/part-all-00000.parquet\n"):
        result = preflight.run_preflight(FakeS3({own: b"x", key: b"x"}), "b", ROOT, validator)
        assert result.reason == "catalogFolderConflict", key


def test_the_catalogs_own_file_index_part_alone_is_not_a_conflict_but_user_content_beside_it_is():
    own = PREFIX + "tables/file_index/0123456789ab/part-all-00000.parquet"
    assert preflight.run_preflight(FakeS3({own: b"x"}), "b", ROOT, validator).ok
    for key in (PREFIX + "tables/x/a.parquet", PREFIX + "tables/file_index/0123456789ab/part-all-00001.parquet",
                PREFIX + "tables/file_index/r1/part-all-00000.parquet",
                PREFIX + "tables/x/file_index/0123456789ab/part-all-00000.parquet",
                PREFIX + "tables/file_index/0123456789ab/part-all-00000.parquet\n"):
        result = preflight.run_preflight(FakeS3({own: b"x", key: b"x"}), "b", ROOT, validator)
        assert result.reason == "catalogFolderConflict", key


def test_the_zero_byte_schema_file_is_refused_by_the_validator():
    assert preflight.run_preflight(FakeS3({PREFIX + "schema.json": b""}), "b", ROOT, validator).ok is False


def test_a_foreign_object_sorting_after_tables_is_found():
    objects = {PREFIX + "schema.json": json.dumps(MINIMAL).encode("utf-8"),
               PREFIX + "tables/t/r1/part-0.parquet": b"x", PREFIX + "zzz.bin": b"x"}
    assert preflight.run_preflight(FakeS3(objects), "b", ROOT, validator).reason == "catalogFolderConflict"
