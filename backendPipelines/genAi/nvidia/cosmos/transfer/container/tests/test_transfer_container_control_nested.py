#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Cosmos Transfer container: the control input is a file of the run's own asset, not of an asset stored
inside its folder.

The stored locations of the nested assets come from the step's manifest (``inputManifestS3Location``,
``assetNestedLocations``); without them no control input is read. A list in the definition is ignored."""

import os
from unittest.mock import patch

import pytest

INPUT = "s3://asset-bkt/vams/xidA/clips/source.mp4"
MANIFEST = "s3://run-bkt/pipelines/workflowExecutionInputs/E1/pipeline1/manifest.json"
NESTED = ["vams/xidA/inner/", "vams/xidA/scans/clip.mp4"]
WITH_NESTED = {"assetNestedLocations": [
    {"bucket": "asset-bkt", "assetRootS3Key": "vams/xidA/", "locations": NESTED}]}


def _definition(**fields):
    definition = {"inputS3AssetFilePath": INPUT, "assetId": "xidA", "controlType": "edge",
                  "inputAssetRootS3Key": "vams/xidA/", "inputAssetRootBucket": "asset-bkt",
                  "inputManifestS3Location": MANIFEST}
    definition.update(fields)
    return definition


@pytest.mark.parametrize("path", [
    "inner/edge.mp4", "inner/deeper/edge.mp4", "scans/clip.mp4", "scans/clip.mp4/edge.mp4",
    "scans/clip.mp4.previewFile.mp4", "/inner/edge.mp4",
])
def test_a_file_of_a_nested_asset_is_refused(transfer_entrypoint, path):
    with pytest.raises(ValueError, match="not of an asset stored inside its folder"):
        transfer_entrypoint.control_input_s3_uri(path, _definition(), INPUT, "xidA", NESTED)


@pytest.mark.parametrize("path", ["edge.mp4", "inner2/edge.mp4", "inner", "scans/clip.mp42.mp4"])
def test_a_file_of_the_run_asset_is_located(transfer_entrypoint, path):
    assert transfer_entrypoint.control_input_s3_uri(path, _definition(), INPUT, "xidA", NESTED) == (
        f"s3://asset-bkt/vams/xidA/{path}")


def test_without_the_list_no_control_input_is_available(transfer_entrypoint):
    with pytest.raises(ValueError, match="could not list"):
        transfer_entrypoint.control_input_s3_uri("edge.mp4", _definition(), INPUT, "xidA", None)
    with pytest.raises(ValueError, match="could not list"):
        transfer_entrypoint.control_input_s3_uri("edge.mp4", _definition(), INPUT, "xidA")


@pytest.mark.parametrize("manifest,expected", [
    (WITH_NESTED, NESTED),
    ({"assetNestedLocations": []}, []),
    ({"assetNestedLocations": [{"bucket": "asset-bkt", "assetRootS3Key": "vams/xidOTHER/", "locations": NESTED}]},
     []),
    (None, None),
    ({}, None),
    ({"assetNestedLocations": [{"bucket": "asset-bkt", "assetRootS3Key": "vams/xidA/", "locations": None}]},
     None),
])
def test_the_list_is_read_from_the_step_manifest(transfer_entrypoint, monkeypatch, manifest, expected):
    reads = []
    monkeypatch.setattr(transfer_entrypoint.manifest_io, "_get_json",
                        lambda location: reads.append(location) or manifest)
    assert transfer_entrypoint.run_nested_locations(_definition()) == expected
    assert reads == [MANIFEST]


@pytest.mark.parametrize("location", ["", None, "inline", '{"assetNestedLocations": []}'])
def test_a_definition_without_an_s3_manifest_location_lists_nothing(transfer_entrypoint, monkeypatch, location):
    monkeypatch.setattr(transfer_entrypoint.manifest_io, "_get_json", lambda location: {"assetNestedLocations": []})
    assert transfer_entrypoint.run_nested_locations(
        _definition(inputManifestS3Location=location, assetNestedLocations=[])) is None


def test_a_list_in_the_definition_itself_is_ignored(transfer_entrypoint, monkeypatch):
    monkeypatch.setattr(transfer_entrypoint.manifest_io, "_get_json", lambda location: WITH_NESTED)
    assert transfer_entrypoint.run_nested_locations(_definition(assetNestedLocations=[])) == NESTED


def test_without_a_root_bucket_the_input_bucket_names_the_root(transfer_entrypoint, monkeypatch):
    monkeypatch.setattr(transfer_entrypoint.manifest_io, "_get_json", lambda location: WITH_NESTED)
    assert transfer_entrypoint.run_nested_locations(_definition(inputAssetRootBucket="")) == NESTED


@pytest.mark.parametrize("path,manifest,reason", [
    ("inner/edge.mp4", WITH_NESTED, "not of an asset stored inside"),
    ("edge.mp4", {}, "could not list"),
    ("edge.mp4", None, "could not list"),
])
def test_the_run_fails_before_any_fetch(transfer_entrypoint, path, manifest, reason):
    definition = _definition(controlPath=path, outputS3AssetFilesPath="s3://run-bkt/pipelines/p1/J/output/E1/files/")
    with patch.object(transfer_entrypoint, "load_pipeline_definition", return_value=definition), \
            patch.object(transfer_entrypoint.manifest_io, "_get_json", return_value=manifest), \
            patch.object(transfer_entrypoint, "ensure_models_cached") as cached, \
            patch.object(transfer_entrypoint, "download_from_s3") as download, \
            patch.dict(os.environ, {"S3_MODEL_BUCKET": "model-bkt"}):
        with pytest.raises(ValueError, match=reason):
            transfer_entrypoint.main()
    cached.assert_not_called()
    download.assert_not_called()
