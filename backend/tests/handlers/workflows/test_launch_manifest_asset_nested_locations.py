# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Step 1's manifest carries `assetNestedLocations` read by VAMS at launch, whatever the request says.

`executeWorkflow` writes the field from `fileAttribution.manifest_asset_nested_locations` over the manifest's
own input entries; a request body naming a field of that name changes nothing (the request model ignores
unknown fields). Every execution type gets the same manifest, and the field is optional for the pipelines
that do not read it. Runs the handler through the launch harness of `test_envelope_combination_matrix`.
"""

import json
from unittest.mock import patch

import pytest

from backend.tests import envelopeMatrixFixtures as fx
from backend.tests.handlers.workflows import test_envelope_combination_matrix as matrix

ew = fx.ew
MOD = fx.MOD
SENTINEL = [{"bucket": "asset-bucket", "assetRootS3Key": "assets/a1/", "locations": ["assets/a1/inner/"]}]


def _launch(execution, extra_body=None):
    pipelines = [matrix._pipeline("p1", {}, "multi", execution)]
    launch = matrix._Launch(matrix._workflow({}, pipelines), pipelines, fx.LAUNCH_SELECTIONS["wholeAsset"])
    calls, sent = [], []

    def helper(table, input_files, asset_table_name=None):
        calls.append([dict(e) for e in input_files])
        return SENTINEL

    real_dumps = json.dumps

    def dumps(obj, *args, **kwargs):
        # The harness serializes the request body once; add the caller's extra fields to it.
        if extra_body and isinstance(obj, dict) and "inputFiles" in obj and "schemaVersion" not in obj \
                and "workflowExecutionId" not in obj:
            obj = {**obj, **extra_body}
            sent.append(obj)
        return real_dumps(obj, *args, **kwargs)

    with patch(f"{MOD}.manifest_asset_nested_locations", side_effect=helper), \
            patch.object(matrix.json, "dumps", side_effect=dumps):
        launch.run()
    assert bool(sent) == bool(extra_body)
    return launch, calls


@pytest.mark.unit
@pytest.mark.parametrize("execution", ["lambda-sync", "sqs", "eventbridge-named-bus", "deadlinecloud"])
def test_the_first_manifest_carries_the_locations_vams_read(execution):
    launch, calls = _launch(execution)
    assert launch.status == 200, launch.body
    manifest = launch.first_manifest()
    assert manifest["assetNestedLocations"] == SENTINEL
    assert len(calls) == 1 and calls[0] == manifest["inputFiles"]


@pytest.mark.unit
def test_a_request_naming_the_field_does_not_reach_the_manifest():
    launch, _ = _launch("lambda-sync", extra_body={"assetNestedLocations": [], "inputParameters": json.dumps(
        {"assetNestedLocations": []})})
    assert launch.status == 200, launch.body
    assert launch.first_manifest()["assetNestedLocations"] == SENTINEL


@pytest.mark.unit
def test_the_request_model_ignores_the_field():
    model = ew.ExecuteWorkflowRequestV2Model(
        inputFiles=[{"databaseId": "db1", "assetId": "a1", "relativeFileKey": "/a.glb"}], assetNestedLocations=[])
    assert "assetNestedLocations" not in model.dict()
