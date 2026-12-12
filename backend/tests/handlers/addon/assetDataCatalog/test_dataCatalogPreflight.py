# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The pre-flight for an existing ``catalog/`` folder (spec 5.5)."""

import pytest
from botocore.exceptions import ClientError

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogPreflight as pf

pytestmark = pytest.mark.unit

ROOT = "a1/"


class Body:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data


class Bucket:
    def __init__(self, keys, page=1000):
        self.keys, self.page, self.list_calls, self.reads = sorted(keys), page, [], []

    def list_objects_v2(self, **kwargs):
        self.list_calls.append(kwargs)
        start = int(kwargs.get("ContinuationToken", 0))
        chunk = [k for k in self.keys if k.startswith(kwargs["Prefix"])][start:start + self.page]
        more = start + self.page < len([k for k in self.keys if k.startswith(kwargs["Prefix"])])
        out = {"Contents": [{"Key": k} for k in chunk], "IsTruncated": more}
        if more:
            out["NextContinuationToken"] = str(start + self.page)
        return out

    def get_object(self, **kwargs):
        self.reads.append(kwargs)
        if kwargs["Key"] != "a1/catalog/schema.json":
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": Body(b"valid")}


def run(keys, valid=True, **kwargs):
    bucket = Bucket(keys, **kwargs.pop("bucket", {}))
    return pf.run_preflight(bucket, "b", ROOT, lambda raw: valid and raw == b"valid", **kwargs), bucket


def test_an_empty_or_marker_only_folder_passes_without_reading():
    for keys in ([], ["a1/catalog/"], ["a1/x.csv"]):
        result, bucket = run(keys)
        assert result.ok and bucket.reads == []


def test_a_valid_schema_with_objects_under_tables_passes():
    assert run(["a1/catalog/schema.json", "a1/catalog/tables/t/p.parquet"])[0].ok


@pytest.mark.parametrize("keys", [
    ["a1/catalog/schema.json", "a1/catalog/notes.txt"],
    ["a1/catalog/notes.txt"],
    ["a1/catalog/tables/t/p.parquet"],  # objects but no schema.json
    ["a1/catalog/schema.json", "a1/catalog/tables2/p.parquet"],
])
def test_a_foreign_or_schemaless_folder_is_a_conflict(keys):
    result, _ = run(keys)
    assert not result.ok and result.reason == pf.REASON_CATALOG_FOLDER_CONFLICT


def test_an_invalid_schema_is_a_conflict():
    assert not run(["a1/catalog/schema.json"], valid=False)[0].ok


def test_a_key_a_nested_asset_holds_is_left_out():
    keys = ["a1/catalog/schema.json", "a1/catalog/notes.txt"]
    assert run(keys, holder=lambda k: "a1/catalog/" if k.endswith("notes.txt") else None)[0].ok


def test_the_listing_pages_and_stops_at_the_key_cap():
    keys = [f"a1/catalog/tables/t/p{i:05d}.parquet" for i in range(2500)]
    result, bucket = run(keys + ["a1/catalog/schema.json"], bucket={"page": 1000})
    assert result.ok and len(bucket.list_calls) == 3
    many = [f"a1/catalog/tables/t/p{i:05d}.parquet" for i in range(10500)]
    _, capped = run(many, bucket={"page": 1000})
    assert len(capped.list_calls) == 10  # 10,000 keys read, then the folder is judged by what was seen
