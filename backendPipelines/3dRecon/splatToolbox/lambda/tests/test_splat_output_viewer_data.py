#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""3dRecon/splatToolbox: where each splat output's viewer data goes reaches the container from the manifest.

The container writes a camera file into the viewer data of each splat file it outputs,
``{databaseId}/{file key}/preview`` in the auxiliary bucket plus the pipeline's viewer subfolder, so it needs
the output asset's database and location, the run's output path extension, the auxiliary bucket and the
subfolder. ``vamsExecute`` reads them from the manifest (``output_viewer_data``) and passes them to
``openPipeline``, which forwards them in the state-machine input; ``constructPipeline`` puts them on the
stage's ``outputViewerData`` block. An event without them writes the definition as before, and the container
then writes no camera file. Reuses the fixtures of ``test_manifest_refactor`` and
``test_splat_bucket_regions`` (same directory; the suite runs alone)."""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

import test_manifest_refactor as refactor  # noqa: E402
import test_splat_bucket_regions as regions  # noqa: E402

FIELDS = {
    "auxBucket": "aux",
    "auxPreviewPipelineSuffix": "",
    "outputTargetDatabaseId": "dbM",
    "outputTargetAssetRootS3Key": "imports/xidM/",
    "outputFileBaseExecutionPathExtension": "/E1/",
}
EMPTY = {field: "" for field in FIELDS}


def _manifest(**target):
    manifest = refactor.TestVamsExecute()._manifest()
    manifest["outputTarget"] = dict({"locationType": "asset", "assetId": "xidM", "databaseId": "dbM",
                                     "assetRootS3Key": "imports/xidM/",
                                     "fileBaseExecutionPathExtension": "/E1/"}, **target)
    return manifest


@pytest.mark.unit
class TestVamsExecuteResolvesTheViewerDataLocation:
    def _run(self, manifest, body=None):
        base = refactor.TestVamsExecute()
        mod = base._load()
        invoke = MagicMock(return_value={"StatusCode": 200})
        with patch.object(mod, "s3_client", regions._manifest_s3(manifest)), \
                patch.object(mod.lambda_client, "invoke", invoke):
            resp = mod.lambda_handler({"body": json.dumps(body or base._body())}, MagicMock())
        assert resp["statusCode"] == 200
        payload = json.loads(invoke.call_args.kwargs["Payload"].decode("utf-8"))
        return {field: payload[field] for field in FIELDS}

    def test_the_payload_carries_the_manifest_output_target_and_auxiliary_bucket(self):
        assert self._run(_manifest()) == FIELDS

    def test_the_pipelines_viewer_subfolder_is_carried(self):
        manifest = _manifest()
        manifest["auxPreviewPipelineSuffix"] = "/SplatViewer"
        assert self._run(manifest)["auxPreviewPipelineSuffix"] == "/SplatViewer"

    def test_a_run_whose_outputs_go_to_no_asset_sends_no_asset_location(self):
        resolved = self._run(_manifest(locationType="none", assetRootS3Key=""))
        assert (resolved["outputTargetDatabaseId"], resolved["outputTargetAssetRootS3Key"]) == ("", "")

    def test_a_manifest_without_an_output_target_sends_empty_values(self):
        manifest = refactor.TestVamsExecute()._manifest()
        assert self._run(manifest) == dict(EMPTY, auxBucket="aux")

    def test_a_payload_without_a_manifest_sends_empty_values(self):
        body = refactor.TestVamsExecute()._body()
        body.pop("inputManifestS3Location")
        assert self._run(_manifest(), body=body) == EMPTY


@pytest.mark.unit
class TestOpenPipelineForwardsTheViewerDataLocation:
    def _run(self, event):
        return regions.TestOpenPipelineForwardsBucketRegions()._run(event)

    def test_the_state_machine_input_carries_the_fields(self):
        sfn_input = self._run(dict(refactor.TestOpenPipeline()._event(), **FIELDS))
        assert {field: sfn_input[field] for field in FIELDS} == FIELDS

    def test_an_event_from_an_older_lambda_forwards_empty_values(self):
        sfn_input = self._run(refactor.TestOpenPipeline()._event())
        assert {field: sfn_input[field] for field in FIELDS} == EMPTY


@pytest.mark.unit
class TestConstructPipelinePutsTheViewerDataLocationOnTheStage:
    def _stage(self, **overrides):
        construct = regions.TestConstructPipelineMapsBucketsToRegions()
        return construct._definition(construct._event(**overrides))["stages"][0]

    def test_the_stage_names_where_each_outputs_viewer_data_goes(self):
        assert self._stage(**FIELDS)["outputViewerData"] == {
            "bucketName": "aux",
            "databaseId": "dbM",
            "assetRootS3Key": "imports/xidM/",
            "fileBaseExecutionPathExtension": "/E1/",
            "pipelineSuffix": "",
        }

    def test_an_event_without_an_extension_lands_outputs_at_the_asset_root(self):
        stage = self._stage(**dict(FIELDS, outputFileBaseExecutionPathExtension=""))
        assert stage["outputViewerData"]["fileBaseExecutionPathExtension"] == "/"

    @pytest.mark.parametrize("missing", ["auxBucket", "outputTargetDatabaseId", "outputTargetAssetRootS3Key"])
    def test_an_event_without_a_bucket_database_or_location_writes_no_block(self, missing):
        assert "outputViewerData" not in self._stage(**dict(FIELDS, **{missing: ""}))

    def test_an_event_from_an_older_lambda_writes_the_definition_development_writes(self):
        construct = regions.TestConstructPipelineMapsBucketsToRegions()
        definition = construct._definition(construct._event())
        assert "outputViewerData" not in definition["stages"][0]
