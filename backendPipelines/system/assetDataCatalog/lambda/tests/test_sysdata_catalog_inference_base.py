#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""``infer_schema`` with a base document: the tables in force are carried over and the files given add tables."""

import copy

import pytest

from sysdata_catalog_fixtures import FakeAsset, csv_bytes
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

BASE = {"schemaVersion": 1, "tables": [{
    "name": "logs", "source": "extract", "format": "csv", "location": "old/", "match": ["old/*.csv"],
    "columns": [{"name": "t", "type": "bigint"}]}]}


def infer(base, *keys):
    asset = FakeAsset()
    for key in keys:
        asset.put(key, csv_bytes(["a", "b"], [["1", "2"]]))
    module = load_local("catalogInference")
    return module.infer_schema(asset.files, asset.read_range, asset.read_object, base_document=base)


def test_a_base_table_is_carried_over_unchanged_and_a_new_one_is_added():
    base = copy.deepcopy(BASE)
    result = infer(base, "/data/x.csv")
    assert [t["name"] for t in result.document["tables"]] == ["logs", "data"]
    assert result.document["tables"][0] == BASE["tables"][0]
    assert base == BASE  # the argument is not changed


def test_a_new_table_never_takes_a_base_name():
    result = infer(BASE, "/logs/x.csv")
    assert [t["name"] for t in result.document["tables"]] == ["logs", "logs_2"]


def test_without_a_base_the_result_is_unchanged():
    assert [t["name"] for t in infer(None, "/data/x.csv").document["tables"]] == ["data"]
    assert [t["name"] for t in infer(None).document["tables"]] == []


def test_an_empty_listing_returns_the_base_tables():
    assert infer(BASE).document["tables"] == BASE["tables"]
