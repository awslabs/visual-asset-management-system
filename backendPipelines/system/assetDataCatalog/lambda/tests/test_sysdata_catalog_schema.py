#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The pipeline's ``schema.json`` validator: the canonical document and the shared corpus."""

import base64
import json
import os

import pytest

from sysdata_catalog_harness import LAMBDA_DIR, REPO_ROOT, load_local

schema_module = load_local("catalogSchema")

pytestmark = pytest.mark.unit

CORPUS_PATH = os.path.join(REPO_ROOT, "backend", "tests", "handlers", "addon", "assetDataCatalog", "fixtures",
                           "catalog_schema_corpus.json")
with open(CORPUS_PATH, "r", encoding="utf-8") as _handle:
    CORPUS = json.load(_handle)


def case_bytes(case):
    if "document" in case:
        return json.dumps(case["document"]).encode("utf-8")
    if "raw" in case:
        return case["raw"].encode("utf-8")
    return base64.b64decode(case["rawBase64"])


def test_canonical_document_is_the_spec_text():
    with open(os.path.join(LAMBDA_DIR, "schema", "catalog-schema-v1.json"), "r", encoding="utf-8") as handle:
        document = json.load(handle)
    assert document["$id"] == "urn:vams:asset-data-catalog:catalog-schema:v1"
    assert document["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert document["properties"]["tables"]["minItems"] == 0
    assert document["properties"]["tables"]["maxItems"] == 64
    schema_module.Draft202012Validator.check_schema(document)


@pytest.mark.parametrize("case", CORPUS, ids=[case["id"] for case in CORPUS])
def test_corpus_verdicts(case):
    raw = case_bytes(case)
    if case["valid"]:
        assert isinstance(schema_module.parse_catalog_schema(raw), dict)
        return
    with pytest.raises(schema_module.CatalogSchemaInvalid) as caught:
        schema_module.parse_catalog_schema(raw)
    assert caught.value.rule == case["rule"]


def test_size_limit():
    limit = schema_module.MAX_SCHEMA_BYTES
    spaces = b'{"schemaVersion":1,"tables":[]}' + b" " * (limit - 31)
    assert len(spaces) == limit
    schema_module.parse_catalog_schema(spaces)
    with pytest.raises(schema_module.CatalogSchemaInvalid) as caught:
        schema_module.parse_catalog_schema(spaces + b" ")
    assert caught.value.rule == "tooLarge"


def test_the_rule_ids_are_the_documented_set():
    assert set(schema_module.RULES) == {
        "notUtf8", "tooLarge", "notJson", "nonFiniteNumber", "jsonSchema", "patternFullMatch", "catalogLocation",
        "duplicateTable", "duplicateColumn", "reservedColumn", "hiveType", "locationOutsideRoot",
        "locationOverlap", "inPlaceLocation", "timeColumn"}
    assert schema_module.EXTRACTOR_COLUMNS == ("relative_key", "version_id", "log_time_ns", "publish_time_ns",
                                              "sequence")


def test_defaults_are_filled():
    parsed = schema_module.parse_catalog_schema(json.dumps({"schemaVersion": 1.0, "tables": [
        {"name": "a", "source": "inPlace", "format": "csv", "location": "d/", "match": ["*.csv"],
         "csv": {"separatorChar": ";"}, "columns": [{"name": "x", "type": "int"}]}]}).encode())
    assert parsed["schemaVersion"] == 1
    assert parsed["tables"][0]["columns"][0]["nullable"] is True
    assert parsed["tables"][0]["csv"]["header"] is True


def test_errors_never_echo_a_value():
    document = {"schemaVersion": 1, "tables": [
        {"name": "a", "source": "inPlace", "format": "csv", "location": "d/", "match": ["*.csv"],
         "columns": [{"name": "x", "type": "secret-type-value-77"}]}]}
    with pytest.raises(schema_module.CatalogSchemaInvalid) as caught:
        schema_module.parse_catalog_schema(json.dumps(document).encode())
    assert "secret-type-value-77" not in caught.value.message
