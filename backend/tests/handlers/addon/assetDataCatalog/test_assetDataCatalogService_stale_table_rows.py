# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The status and asset schema routes answer whatever number of TABLE# rows the catalog state holds: rows past the
response limit (rows of tables that left the schema) never turn the answer into a 400, and the schema route lists
only the tables the live schema.json declares."""

import json

import pytest

from backend.backend.handlers.addon.assetDataCatalog import assetDataCatalogService as svc
from backend.backend.models.addon import assetDataCatalog as models
from backend.tests.handlers.addon.assetDataCatalog.test_assetDataCatalogService import (  # noqa: F401
    A, _a1, _a2, _body, _run, glue_table, world)

pytestmark = pytest.mark.unit



def test_the_listing_limit_equals_the_response_models():
    for model in (models.DataCatalogAssetStatusResponseModel, models.DataCatalogAssetSchemaResponseModel):
        assert model.__fields__["tables"].outer_type_.max_items == svc.MAX_LISTED_TABLES


def test_status_with_more_table_rows_than_the_limit_answers_200(world):
    world.asset()
    world.record()
    world.table_row("file_index")
    for index in range(129):
        world.table_row(f"t{index:03d}")
    response = _run(_a1())
    assert response["statusCode"] == 200
    tables = _body(response)["tables"]
    assert len(tables) == svc.MAX_LISTED_TABLES and tables[0]["table"] == "file_index"


def _schema(names):
    return json.dumps({"schemaVersion": 1, "tables": [
        {"name": n, "source": "extract", "format": "csv", "location": f"{n}/", "match": [f"{n}/*.csv"],
         "columns": [{"name": "a", "type": "string", "nullable": True}]} for n in names]}).encode()


def test_schema_lists_only_tables_the_live_schema_declares(world):
    world.asset()
    world.record(schemaHash="h1")
    world.table_row("file_index")
    world.glue.tables = {"file_index": glue_table("file_index", [("database_id", "string")])}
    declared = [f"d{index:02d}" for index in range(64)]
    for name in declared + [f"stale{index:02d}" for index in range(65)]:
        world.table_row(name)
        world.glue.tables[name] = glue_table(name, [("a", "string")])
    world.s3.objects[f"{A}/.vams-catalog/schema.json"] = _schema(declared)
    response = _run(_a2())
    assert response["statusCode"] == 200
    names = [t["table"] for t in _body(response)["tables"]]
    assert names == ["file_index"] + declared


def test_schema_without_a_live_schema_json_is_capped_not_refused(world):
    world.asset()
    world.record(schemaHash="h1")
    world.table_row("file_index")
    world.glue.tables = {"file_index": glue_table("file_index", [("database_id", "string")])}
    for index in range(100):
        name = f"t{index:03d}"
        world.table_row(name)
        world.glue.tables[name] = glue_table(name, [("a", "string")])
    response = _run(_a2())
    assert response["statusCode"] == 200
    assert len(_body(response)["tables"]) == svc.MAX_LISTED_TABLES
