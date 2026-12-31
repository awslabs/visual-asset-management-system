#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The SYSTEM GenAI metadata bundles leave out the reserved catalog paths.

A dataset catalog keeps its own files at the asset root under `/.vams-catalog/schema.json` and
`/.vams-catalog/tables/*`. The per-file GenAI pipeline and the asset summary pipeline must never take them as
input. The lists are read from the bundles on disk, the files the CDK uploads and the import lambda reads,
so a surface that loses an entry fails here."""

import json
import os

import pytest

from backend.backend.common.workflows import executionValidation as ev

_REPO_ROOT = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", ".."))
_BUNDLE = os.path.join(_REPO_ROOT, "backendPipelines", "system", "genAiMetadata", "vamsSchema")

EXPECTED = ["*.previewFile.*", "/.vams-catalog/schema.json", "/.vams-catalog/tables/*", "/.vams-catalog/ros2/*"]


def _load(*parts):
    with open(os.path.join(_BUNDLE, *parts), encoding="utf-8") as handle:
        return json.load(handle)


def _surfaces():
    pipeline, workflow = _load("pipeline.json"), _load("workflow.json")
    summary_pipeline, summary_workflow = _load("assetSummary", "pipeline.json"), _load("assetSummary", "workflow.json")
    return {
        "pipeline": pipeline["systemConfig"]["inputFileFilters"],
        "workflow": workflow["systemConfig"]["inputFileFilters"],
        "trigger": workflow["triggers"][0]["inputFileFilters"],
        "summaryPipeline": summary_pipeline["systemConfig"]["inputFileFilters"],
        "summaryWorkflow": summary_workflow["systemConfig"]["inputFileFilters"],
    }


@pytest.mark.unit
class TestCatalogExcludes:

    def test_catalog_objects_are_excluded(self):
        for key in ["/.vams-catalog/schema.json", "/.vams-catalog/tables/t/0a1b2c3d4e5f/part-00000.parquet",
                    "/.VAMS-CATALOG/SCHEMA.JSON", "/.Vams-Catalog/Tables/T/run/part-00000.parquet"]:
            assert ev._matches_any(key, EXPECTED), key

    def test_user_data_is_not_excluded(self):
        for key in ["/schema.json", "/data/.vams-catalog/tables/x.parquet", "/catalog.csv",
                    "/data/.vams-catalog/schema.json", "/catalogue/tables/x.parquet", "/data/x.parquet"]:
            assert not ev._matches_any(key, EXPECTED), key

    def test_the_exclude_is_not_scoped_to_catalogued_assets(self):
        # The patterns look at the path inside the asset only. A user's own files at these two root paths
        # lose their GenAI runs too, in any letter case; the rest of a user's `catalog` folder keeps them.
        for key in ["/.vams-catalog/tables/x.csv", "/.Vams-Catalog/Tables/x.csv", "/.VAMS-CATALOG/schema.json"]:
            assert ev._matches_any(key, EXPECTED), key
        for key in ["/catalog/readme.md", "/catalog/other/x.csv", "/.vams-catalog/tables", "/.vams-catalog/tablesX/x.csv",
                    "/.vams-catalog/schema.jsonl", "/b/.vams-catalog/schema.json"]:
            assert not ev._matches_any(key, EXPECTED), key

    def test_previews_stay_excluded(self):
        assert ev._matches_any("/model.glb.previewFile.png", EXPECTED)

    def test_every_surface_carries_the_same_list(self):
        surfaces = _surfaces()
        assert len(surfaces) == 5
        for name, filters in surfaces.items():
            assert filters["allow"] == ["*"], name
            assert filters["exclude"] == EXPECTED, name

    def test_filter_drops_catalog_inputs_and_keeps_sources(self):
        inputs = [{"relativeFileKey": "/.vams-catalog/schema.json"},
                  {"relativeFileKey": "/.vams-catalog/tables/t/r/p.parquet"},
                  {"relativeFileKey": "/data/x.csv"}]
        kept = ev.apply_input_file_filters(inputs, _surfaces()["workflow"])
        assert [i["relativeFileKey"] for i in kept] == ["/data/x.csv"]

    def test_workflow_execute_refuses_a_catalog_object(self):
        workflow = _load("workflow.json")
        errors = []
        ev._validate_workflow_level(
            workflow["systemConfig"],
            [{"databaseId": "d", "assetId": "a", "relativeFileKey": "/.vams-catalog/tables/t/r/p.parquet"}],
            None, errors)
        assert "One or more input files fail the workflow input-file filters." in errors

    def test_workflow_execute_admits_a_source_file(self):
        workflow = _load("workflow.json")
        errors = []
        ev._validate_workflow_level(
            workflow["systemConfig"],
            [{"databaseId": "d", "assetId": "a", "relativeFileKey": "/data/x.csv"}], None, errors)
        assert "One or more input files fail the workflow input-file filters." not in errors
