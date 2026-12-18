# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""``schemaHash`` (spec 5.3): golden values and the fields that must not change it."""

import copy
import hashlib

import pytest

from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import schema_hash

pytestmark = pytest.mark.unit

MINIMAL_EXAMPLE = {
    "schemaVersion": 1,
    "tables": [{
        "name": "imu", "source": "extract", "location": "bag/", "format": "mcap", "match": ["bag/*.mcap"],
        "columns": [{"name": "t_ns", "type": "bigint", "nullable": False, "description": "", "role": "eventTime"}],
    }],
    "writtenBy": {"kind": "inferred", "workflowId": "system-asset-data-catalog", "executionId": "x"},
}
MINIMAL_CANONICAL = ('{"schemaVersion":1,"tables":[{"columns":[{"name":"t_ns","nullable":false,"type":"bigint"}],'
                     '"format":"mcap","location":"bag/","match":["bag/*.mcap"],"name":"imu","source":"extract"}]}')


def test_minimal_example_hash():
    assert schema_hash(MINIMAL_EXAMPLE) == hashlib.sha256(MINIMAL_CANONICAL.encode("utf-8")).hexdigest()


def test_role_description_and_written_by_do_not_change_the_hash():
    other = copy.deepcopy(MINIMAL_EXAMPLE)
    other["description"] = "changed"
    other["tables"][0]["description"] = "table text"
    other["tables"][0]["columns"][0]["description"] = "column text"
    other["tables"][0]["columns"][0]["role"] = "otherRole"
    del other["writtenBy"]
    assert schema_hash(other) == schema_hash(MINIMAL_EXAMPLE)


def test_the_input_is_not_modified():
    before = copy.deepcopy(MINIMAL_EXAMPLE)
    schema_hash(MINIMAL_EXAMPLE)
    assert MINIMAL_EXAMPLE == before


def test_nullable_default_is_filled():
    explicit = copy.deepcopy(MINIMAL_EXAMPLE)
    explicit["tables"][0]["columns"][0]["nullable"] = True
    omitted = copy.deepcopy(MINIMAL_EXAMPLE)
    del omitted["tables"][0]["columns"][0]["nullable"]
    assert schema_hash(explicit) == schema_hash(omitted)
    assert schema_hash(explicit) != schema_hash(MINIMAL_EXAMPLE)


def _csv_table(**extra):
    table = {"name": "c", "source": "inPlace", "location": "d/", "format": "csv", "match": ["d/*.csv"]}
    table.update(extra)
    return {"schemaVersion": 1, "tables": [table]}


def test_csv_header_default_is_filled():
    assert schema_hash(_csv_table()) == schema_hash(_csv_table(csv={"header": True}))
    assert schema_hash(_csv_table()) != schema_hash(_csv_table(csv={"header": False}))
    canonical_with_csv = hashlib.sha256((
        '{"schemaVersion":1,"tables":[{"csv":{"header":true},"format":"csv","location":"d/","match":["d/*.csv"],'
        '"name":"c","source":"inPlace"}]}').encode("utf-8")).hexdigest()
    assert schema_hash(_csv_table()) == canonical_with_csv


def test_csv_header_default_keeps_the_other_csv_keys():
    assert schema_hash(_csv_table(csv={"separatorChar": ";"})) != schema_hash(_csv_table())


def test_a_non_csv_table_gets_no_csv_key():
    table = {"name": "p", "source": "inPlace", "location": "d/", "format": "parquet", "match": ["d/*.parquet"]}
    canonical = ('{"schemaVersion":1,"tables":[{"format":"parquet","location":"d/","match":["d/*.parquet"],'
                 '"name":"p","source":"inPlace"}]}')
    assert schema_hash({"schemaVersion": 1, "tables": [table]}) == hashlib.sha256(canonical.encode()).hexdigest()


def test_table_match_and_topic_order_do_not_matter():
    first = {"schemaVersion": 1, "tables": [
        {"name": "b", "source": "extract", "location": "x/", "format": "mcap", "match": ["z", "a"],
         "topics": ["/t2", "/t1"]},
        {"name": "a", "source": "extract", "location": "y/", "format": "mcap", "match": ["m"]}]}
    second = {"schemaVersion": 1, "tables": [
        {"name": "a", "source": "extract", "location": "y/", "format": "mcap", "match": ["m"]},
        {"name": "b", "source": "extract", "location": "x/", "format": "mcap", "match": ["a", "z"],
         "topics": ["/t1", "/t2"]}]}
    assert schema_hash(first) == schema_hash(second)


def test_column_order_changes_the_hash():
    first = _csv_table(columns=[{"name": "a", "type": "int"}, {"name": "b", "type": "int"}])
    second = _csv_table(columns=[{"name": "b", "type": "int"}, {"name": "a", "type": "int"}])
    assert schema_hash(first) != schema_hash(second)


def test_non_ascii_is_utf8_not_escaped():
    document = _csv_table(match=["données/*.csv"])
    canonical = ('{"schemaVersion":1,"tables":[{"csv":{"header":true},"format":"csv","location":"d/",'
                 '"match":["données/*.csv"],"name":"c","source":"inPlace"}]}')
    assert schema_hash(document) == hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_a_whole_number_float_hashes_as_the_integer():
    assert schema_hash({"schemaVersion": 1.0, "tables": []}) == schema_hash({"schemaVersion": 1, "tables": []})


def test_a_different_table_changes_the_hash():
    assert schema_hash(_csv_table()) != schema_hash(_csv_table(location="e/"))
