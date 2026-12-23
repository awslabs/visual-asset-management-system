# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The catalog schema model: the shared corpus, the byte rules and the closed objects."""

import base64
import copy
import json
from pathlib import Path

import pytest

from models.addon.assetDataCatalog import (
    DataCatalogSchemaError, DataCatalogSchemaModel, MAX_SCHEMA_BYTES, parse_catalog_schema_bytes)

pytestmark = pytest.mark.unit

CORPUS_PATH = (Path(__file__).resolve().parents[1] / "handlers" / "addon" / "assetDataCatalog" / "fixtures"
               / "catalog_schema_corpus.json")
CORPUS = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))


def case_bytes(case):
    if "document" in case:
        return json.dumps(case["document"]).encode("utf-8")
    if "raw" in case:
        return case["raw"].encode("utf-8")
    return base64.b64decode(case["rawBase64"])


def test_the_corpus_covers_every_rule():
    rules = {case["rule"] for case in CORPUS if not case["valid"]}
    assert rules == {"notUtf8", "tooLarge", "notJson", "nonFiniteNumber", "jsonSchema", "patternFullMatch",
                     "catalogLocation", "duplicateTable", "duplicateColumn", "reservedColumn", "hiveType",
                     "locationOutsideRoot", "locationOverlap", "inPlaceLocation", "timeColumn"} - {"tooLarge"}
    assert len({case["id"] for case in CORPUS}) == len(CORPUS)
    assert len(CORPUS) >= 100


@pytest.mark.parametrize("case", CORPUS, ids=[case["id"] for case in CORPUS])
def test_corpus_verdicts(case):
    raw = case_bytes(case)
    if case["valid"]:
        assert isinstance(parse_catalog_schema_bytes(raw), DataCatalogSchemaModel)
        return
    with pytest.raises(DataCatalogSchemaError) as caught:
        parse_catalog_schema_bytes(raw)
    assert caught.value.rule == case["rule"]


def test_size_limit():
    padding = MAX_SCHEMA_BYTES - len(b'{"schemaVersion":1,"tables":[],"description":""}')
    at_limit = b'{"schemaVersion":1,"tables":[],"description":"' + b"x" * padding + b'"}'
    assert len(at_limit) == MAX_SCHEMA_BYTES
    # the description limit is 1024 characters, so the at-limit document fails a keyword, not the size rule
    with pytest.raises(DataCatalogSchemaError) as caught:
        parse_catalog_schema_bytes(at_limit)
    assert caught.value.rule == "jsonSchema"
    with pytest.raises(DataCatalogSchemaError) as caught:
        parse_catalog_schema_bytes(at_limit + b" ")
    assert caught.value.rule == "tooLarge"
    spaces = b'{"schemaVersion":1,"tables":[]}' + b" " * (MAX_SCHEMA_BYTES - 31)
    assert len(spaces) == MAX_SCHEMA_BYTES
    parse_catalog_schema_bytes(spaces)
    with pytest.raises(DataCatalogSchemaError) as caught:
        parse_catalog_schema_bytes(spaces + b" ")
    assert caught.value.rule == "tooLarge"


def test_the_size_rule_runs_after_the_utf8_rule_and_before_json():
    with pytest.raises(DataCatalogSchemaError) as caught:
        parse_catalog_schema_bytes(b"\xff" + b"x" * MAX_SCHEMA_BYTES)
    assert caught.value.rule == "notUtf8"
    with pytest.raises(DataCatalogSchemaError) as caught:
        parse_catalog_schema_bytes(b"{" + b"x" * MAX_SCHEMA_BYTES)
    assert caught.value.rule == "tooLarge"


MINIMAL = next(case["document"] for case in CORPUS if case["id"] == "minimal")


@pytest.mark.parametrize("where", ["top", "table", "column", "csv", "writtenBy"])
def test_unknown_keys_are_refused(where):
    document = copy.deepcopy(MINIMAL)
    document["tables"][0]["csv"] = {}
    document["writtenBy"] = {"kind": "user"}
    target = {"top": document, "table": document["tables"][0], "column": document["tables"][0]["columns"][0],
              "csv": document["tables"][0]["csv"], "writtenBy": document["writtenBy"]}[where]
    parse_catalog_schema_bytes(json.dumps(document).encode())
    target["unexpected"] = 1
    with pytest.raises(DataCatalogSchemaError) as caught:
        parse_catalog_schema_bytes(json.dumps(document).encode())
    assert caught.value.rule == "jsonSchema"


def test_the_parsed_model_fills_the_defaults():
    model = parse_catalog_schema_bytes(json.dumps({"schemaVersion": 1.0, "tables": [
        {"name": "a", "source": "inPlace", "format": "csv", "location": "d/", "match": ["*.csv"],
         "columns": [{"name": "x", "type": "int"}]}]}).encode())
    assert model.schemaVersion == 1
    assert model.tables[0].columns[0].nullable is True


def test_errors_never_echo_a_value():
    document = copy.deepcopy(MINIMAL)
    document["tables"][0]["columns"][0]["type"] = "secret-type-value-77"
    with pytest.raises(DataCatalogSchemaError) as caught:
        parse_catalog_schema_bytes(json.dumps(document).encode())
    assert "secret-type-value-77" not in caught.value.message
    assert "secret-type-value-77" in json.dumps(document)


def test_a_non_bytes_input_is_refused():
    with pytest.raises(DataCatalogSchemaError) as caught:
        parse_catalog_schema_bytes("{}")  # type: ignore[arg-type]
    assert caught.value.rule == "notUtf8"


def test_a_deeply_nested_document_is_refused_without_a_crash():
    with pytest.raises(DataCatalogSchemaError) as caught:
        parse_catalog_schema_bytes(b"[" * 100000 + b"]" * 100000)
    assert caught.value.rule in ("notJson", "jsonSchema")


def _db3_document(source="extract"):
    return {"schemaVersion": 1, "tables": [
        {"name": "imu", "source": source, "format": "db3", "location": "bag/", "match": ["bag/*.db3"],
         "columns": [{"name": "payload_bytes", "type": "bigint"}], "topics": ["/imu"],
         "timeColumn": "log_time_ns", "timeUnit": "ns"}]}


def test_a_db3_table_is_an_extract_table():
    assert parse_catalog_schema_bytes(json.dumps(_db3_document()).encode()).tables[0].format == "db3"
    for source in ("inPlace", "catalog"):
        with pytest.raises(DataCatalogSchemaError):
            parse_catalog_schema_bytes(json.dumps(_db3_document(source)).encode())


def test_definitions_sha256_is_a_lowercase_digest_on_a_db3_table_only():
    digest = "ab" * 32
    document = _db3_document()
    document["tables"][0]["definitionsSha256"] = digest
    assert parse_catalog_schema_bytes(json.dumps(document).encode()).tables[0].definitionsSha256 == digest
    for bad in ("AB" * 32, "ab" * 31, "xyz", 5):
        document["tables"][0]["definitionsSha256"] = bad
        with pytest.raises(DataCatalogSchemaError):
            parse_catalog_schema_bytes(json.dumps(document).encode())
    document["tables"][0]["definitionsSha256"] = digest
    document["tables"][0]["format"] = "mcap"
    with pytest.raises(DataCatalogSchemaError):
        parse_catalog_schema_bytes(json.dumps(document).encode())
