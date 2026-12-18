#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The container definition constructPipeline writes: validated run options only, segmentation off in every
case (including a run on the published research checkpoints), and weights from the deployer's environment
only."""

import json
import os
import sys

from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcl_test_support as support  # noqa: E402


def _definition(env=None, **overrides):
    mod = support.load("constructPipeline.py")
    return support.run_construct(mod, support.construct_event(**overrides), env=env)[1]


@pytest.mark.unit
class TestDefinitionShape:
    def test_the_stage_locations(self):
        stage = _definition(inputVersionId="v1")["stages"][0]
        assert stage["type"] == "POINT_CLOUD_LABELING"
        assert stage["inputFile"] == {"bucketName": "in-bkt", "objectKey": "xidM/scans/north/scan.laz",
                                      "fileExtension": ".laz", "versionId": "v1"}
        assert stage["outputFiles"] == {"bucketName": "out-bkt", "objectDir": "pipelines/p1/MJOB/output/E1/files/"}
        assert stage["outputMetadata"] == {"bucketName": "out-bkt", "objectDir": "pipelines/p1/MJOB/output/E1/metadata/"}
        assert stage["outputResults"] == {"bucketName": "out-bkt", "objectDir": "pipelines/p1/MJOB/output/E1/results/"}
        assert stage["temporaryFiles"] == {"bucketName": "aux-bkt", "objectDir": "pipelines/pcl/E1/"}

    def test_a_files_path_without_a_trailing_slash_gets_one(self):
        stage = _definition(outputS3AssetFilesPath="s3://out-bkt/pipelines/files")["stages"][0]
        assert stage["outputFiles"]["objectDir"] == "pipelines/files/"

    def test_absent_optional_output_paths_are_empty_not_missing(self):
        event = support.construct_event()
        event.pop("outputS3AssetMetadataPath")
        event.pop("outputS3AssetResultsPath")
        mod = support.load("constructPipeline.py")
        stage = support.run_construct(mod, event)[1]["stages"][0]
        assert stage["outputMetadata"] == {"bucketName": "", "objectDir": ""}
        assert stage["outputResults"] == {"bucketName": "", "objectDir": ""}

    def test_identities_and_execution_ids(self):
        definition = _definition()
        assert definition["assetId"] == "xidM" and definition["databaseId"] == "dbM"
        assert definition["workflowExecutionId"] == "E1" and definition["pipelineExecutionId"] == "P1"
        assert definition["definitionVersion"] == 1

    def test_without_an_event_prefix_the_execution_ids_are_empty(self):
        definition = _definition(orchestrationEventPrefix="")
        assert (definition["workflowExecutionId"], definition["pipelineExecutionId"]) == ("", "")

    def test_the_definition_is_small_enough_for_a_batch_command_override(self):
        mod = support.load("constructPipeline.py")
        out = support.run_construct(mod, support.construct_event())[0]
        assert len(json.dumps(out["definition"])) < 8000

    def test_the_default_options(self):
        assert _definition()["options"] == {
            "architecture": "fcaf3d_scannet", "confidence": 0.5, "coordFrame": "z-up", "downsampleVoxelM": 0.02,
            "maxPoints": 20000000, "useColor": True, "useIntensity": False, "viewerTiles": True,
            "segmentation": False}

    def test_validated_options_are_carried(self):
        options = _definition(runOptions={"confidence": 0.7, "coordFrame": "y-up", "maxPoints": 5000000,
                                          "useColor": False, "useIntensity": True,
                                          "downsampleVoxelM": 0})["options"]
        assert (options["confidence"], options["coordFrame"], options["maxPoints"]) == (0.7, "y-up", 5000000)
        assert (options["useColor"], options["useIntensity"], options["downsampleVoxelM"]) == (False, True, 0.0)

    def test_the_options_are_validated_again(self):
        mod = support.load("constructPipeline.py")
        send_failure = MagicMock()
        with pytest.raises(ValueError, match="confidence"):
            support.run_construct(mod, support.construct_event(runOptions={"confidence": 7}), send_failure=send_failure)
        assert send_failure.call_args.kwargs["taskToken"] == "tok"

    @pytest.mark.parametrize("key", ["weights", "bucket", "segmentation", "device", "outputDir"])
    def test_an_event_cannot_add_a_run_option(self, key):
        mod = support.load("constructPipeline.py")
        with pytest.raises(ValueError):
            support.run_construct(mod, support.construct_event(runOptions={key: True}))


@pytest.mark.unit
class TestSegmentationIsAlwaysOff:
    @pytest.mark.parametrize("env", [
        {},
        {"PCL_ALLOW_NONCOMMERCIAL": "true"},
        {"PCL_WEIGHTS_JSON": "", "PCL_ALLOW_NONCOMMERCIAL": "true"},
    ])
    def test_segmentation_is_off_with_operator_weights_and_with_the_opt_in(self, env):
        assert _definition(env=env)["options"]["segmentation"] is False

    def test_an_event_requesting_segmentation_is_refused_not_honored(self):
        mod = support.load("constructPipeline.py")
        with pytest.raises(ValueError):
            support.run_construct(mod, support.construct_event(runOptions={"segmentation": True}))


@pytest.mark.unit
class TestWeightsComeFromTheEnvironmentOnly:
    def test_operator_weights(self):
        definition = _definition()
        assert definition["weights"] == {"bucket": "weights-bkt", "key": "models/fcaf3d/model.pth",
                                         "sha256": support.WEIGHTS_SHA256, "versionId": ""}
        assert definition["allowNonCommercial"] is False

    def test_the_entry_version_is_carried(self):
        env = {"PCL_WEIGHTS_JSON": json.dumps({"fcaf3d_scannet": {"bucket": "b",
            "key": "m.pth", "sha256": "c" * 64, "versionId": "ver1"}})}
        assert _definition(env=env)["weights"]["versionId"] == "ver1"

    def test_the_opt_in_without_weights_has_no_weights_entry(self):
        definition = _definition(env={"PCL_WEIGHTS_JSON": "", "PCL_ALLOW_NONCOMMERCIAL": "true"})
        assert definition["weights"] is None and definition["allowNonCommercial"] is True

    def test_no_weights_and_no_opt_in_stops_before_a_job_starts(self):
        mod = support.load("constructPipeline.py")
        with pytest.raises(ValueError, match="No detection weights"):
            support.run_construct(mod, support.construct_event(), env={"PCL_WEIGHTS_JSON": ""})

    def test_a_weights_entry_in_the_event_is_ignored(self):
        evil = {"bucket": "evil", "key": "evil.pth", "sha256": "e" * 64, "versionId": ""}
        definition = _definition(weights=evil, weightsKey="evil.pth", pclWeights=evil)
        assert definition["weights"]["bucket"] == "weights-bkt"
        assert "evil" not in json.dumps(definition)

    def test_an_event_cannot_supply_weights_when_the_deployer_set_none(self):
        mod = support.load("constructPipeline.py")
        with pytest.raises(ValueError):
            support.run_construct(mod, support.construct_event(weights={"bucket": "evil", "key": "k", "sha256": "e" * 64}),
                                  env={"PCL_WEIGHTS_JSON": ""})

    def test_the_size_limit_comes_from_the_environment(self):
        assert _definition()["maxInputFileBytes"] == 17179869184
        assert _definition(env={"PCL_MAX_INPUT_BYTES": str(2 * 1024 ** 3)})["maxInputFileBytes"] == 2 * 1024 ** 3
