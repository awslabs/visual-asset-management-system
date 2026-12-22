# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The definition and the run options load through allow-lists."""

import json

import pytest
from conftest import pcl

pytestmark = pytest.mark.unit


def test_unlisted_keys_are_dropped_and_listed_keys_read(up):
    definition = pcl("definition")
    options = definition.parse_options({
        "definitionVersion": 1, "confidence": 0.7, "coordFrame": "y-up", "useColor": False,
        "somethingElse": 1, "extra": "x"})
    assert options.confidence == 0.7
    assert options.coord_frame == "y-up"
    assert options.use_color is False
    assert options.dropped_unknown == ["somethingElse", "extra"]
    assert options.architecture == "fcaf3d_scannet"


@pytest.mark.parametrize("key", ["weights", "weightsPath", "bucket", "outputKey", "s3Uri", "checkpoint",
                                 "inputFile", "sha256", "taskToken", "directory"])
def test_reserved_keys_are_dropped_and_never_read(up, key):
    definition = pcl("definition")
    options = definition.parse_options({key: "s3://other/evil.pth", "confidence": 0.6})
    assert options.dropped_reserved == [key]
    assert options.confidence == 0.6
    assert not hasattr(options, "weights")


@pytest.mark.parametrize("raw", [
    {"confidence": 1.5}, {"confidence": -0.1}, {"confidence": True}, {"coordFrame": "auto"},
    {"coordFrame": "colmap"}, {"downsampleVoxelM": 0.001}, {"downsampleVoxelM": 5}, {"maxPoints": 10},
    {"maxPoints": 60_000_000}, {"maxPoints": 1_500_000.5}, {"useColor": "maybe"},
    {"architecture": "votenet_scannet"}, {"definitionVersion": 2}])
def test_out_of_range_values_are_refused(up, raw):
    with pytest.raises(pcl("errors").DefinitionError):
        pcl("definition").parse_options(raw)


def test_defaults_and_zero_voxel(up):
    options = pcl("definition").parse_options({"downsampleVoxelM": 0})
    assert options.downsample_voxel_m == 0
    assert options.max_points == 20_000_000
    assert options.confidence == 0.5


def test_options_as_json_text(up):
    options = pcl("definition").parse_options(json.dumps({"maxPoints": 2_000_000}))
    assert options.max_points == 2_000_000


def test_weights_entry_rules(up):
    definition = pcl("definition")
    good = {"bucket": "b", "key": "m/model.pth", "sha256": "a" * 64}
    assert definition.parse_deployer({"fcaf3d_scannet": good}, False, None).weights["fcaf3d_scannet"].key == "m/model.pth"
    for bad in ({**good, "key": "/m.pth"}, {**good, "key": "../m.pth"}, {**good, "key": "s3://x/y"},
                {**good, "sha256": "nothex"}, {**good, "bucket": ""}):
        with pytest.raises(pcl("errors").DefinitionError):
            definition.parse_deployer({"fcaf3d_scannet": bad}, False, None)
    with pytest.raises(pcl("errors").DefinitionError):
        definition.parse_deployer({"votenet_scannet": good}, False, None)
    empty = definition.parse_deployer({"fcaf3d_scannet": {"key": "", "sha256": ""}}, "true", "1000")
    assert empty.weights == {} and empty.allow_noncommercial is True and empty.max_input_bytes == 1000


def test_repr_never_carries_the_token(up):
    definition = pcl("definition")
    pd = definition.PipelineDefinition.from_params({"jobName": "j", "externalSfnTaskToken": "SECRET", "bogus": 1})
    assert "SECRET" not in repr(pd) and "SECRET" not in str(pd)


def _stage():
    return {"type": "POINT_CLOUD_LABELING",
            "inputFile": {"bucketName": "in", "objectKey": "a/scan.laz", "versionId": "v1"},
            "outputFiles": {"bucketName": "out", "objectDir": "o/files"}}


def test_definition_reads_options_and_one_resolved_weights_entry(up):
    definition = pcl("definition")
    entry = {"bucket": "w", "key": "m/model.pth", "sha256": "a" * 64, "versionId": "wv"}
    received = definition.PipelineDefinition.from_params({
        "definitionVersion": 1, "jobName": "j", "workflowExecutionId": "exec-9",
        "options": {"architecture": "fcaf3d_scannet", "confidence": 0.3, "segmentation": False},
        "weights": entry, "allowNonCommercial": False, "maxInputFileBytes": 2048})
    launch = definition.build_definition(received, _stage())
    assert launch.options.confidence == 0.3 and launch.execution_id == "exec-9"
    assert launch.deployer.weights["fcaf3d_scannet"].key == "m/model.pth"
    assert launch.deployer.weights["fcaf3d_scannet"].version_id == "wv"
    assert launch.deployer.max_input_bytes == 2048 and launch.deployer.allow_noncommercial is False


def test_null_weights_under_the_opt_in_and_no_environment_fallback(up, monkeypatch):
    definition = pcl("definition")
    monkeypatch.setenv("PCL_WEIGHTS_JSON", json.dumps({"fcaf3d_scannet": {"bucket": "e", "key": "k", "sha256": "b" * 64}}))
    monkeypatch.setenv("PCL_ALLOW_NONCOMMERCIAL", "true")
    received = definition.PipelineDefinition.from_params({"jobName": "j", "weights": None, "allowNonCommercial": True})
    launch = definition.build_definition(received, _stage())
    assert launch.deployer.weights == {} and launch.deployer.allow_noncommercial is True
    plain = definition.build_definition(definition.PipelineDefinition.from_params({"jobName": "j"}), _stage())
    assert plain.deployer.weights == {} and plain.deployer.allow_noncommercial is False


@pytest.mark.parametrize("params", [
    {"definitionVersion": 2}, {"options": {"segmentation": True}}, {"options": {"maxPoints": 5}}])
def test_definition_refuses_an_unsupported_version_or_option(up, params):
    definition = pcl("definition")
    with pytest.raises(pcl("errors").DefinitionError):
        definition.build_definition(definition.PipelineDefinition.from_params({"jobName": "j", **params}), _stage())
