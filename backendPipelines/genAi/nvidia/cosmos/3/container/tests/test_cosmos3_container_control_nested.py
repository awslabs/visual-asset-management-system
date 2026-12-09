#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The container reads a control video only when it is a file of the run's own asset, not of an asset
stored inside its folder.

It reads the stored locations of those nested assets from the step's manifest
(``inputManifestS3Location``, ``assetNestedLocations``), checks before the model restore, and refuses every
control path when the manifest cannot be read or does not list them. A list in the definition itself is
ignored."""

import pytest

from conftest import ASSET_BUCKET, ASSET_ID, RUN_MANIFEST, transfer_definition

NESTED = [f"{ASSET_ID}/inner/", f"{ASSET_ID}/scans/clip.mp4"]
WITH_NESTED = {"assetNestedLocations": [
    {"bucket": ASSET_BUCKET, "assetRootS3Key": f"{ASSET_ID}/", "locations": NESTED}]}


def _uri(key):
    return f"s3://{ASSET_BUCKET}/{ASSET_ID}/{key}"


@pytest.mark.parametrize("key", [
    "inner/edge.mp4", "inner/deeper/edge.mp4", "scans/clip.mp4", "scans/clip.mp4/edge.mp4",
    "scans/clip.mp4.previewFile.mp4",
])
def test_a_file_of_a_nested_asset_is_refused_before_anything_is_fetched(run_container, key):
    with pytest.raises(ValueError, match="within the run's asset"):
        run_container(transfer_definition(cosmosControlPath=_uri(key)), manifest=WITH_NESTED)
    assert run_container.last.downloads == []
    assert run_container.last.model_restores == []


@pytest.mark.parametrize("key", ["edge.mp4", "inner2/edge.mp4", "inner", "scans/clip.mp42.mp4"])
def test_a_file_of_the_run_asset_is_read(run_container, key):
    record = run_container(transfer_definition(cosmosControlPath=_uri(key)), manifest=WITH_NESTED)
    assert _uri(key) in record.downloads


@pytest.mark.parametrize("manifest", [
    None,                                   # the manifest could not be read
    {},                                     # a manifest that predates the field
    {"assetNestedLocations": [{"bucket": ASSET_BUCKET, "assetRootS3Key": f"{ASSET_ID}/", "locations": None}]},
    {"assetNestedLocations": "[]"},
])
def test_without_the_list_no_control_path_is_read(run_container, manifest):
    with pytest.raises(ValueError, match="could not list"):
        run_container(transfer_definition(cosmosControlPath=_uri("edge.mp4")), manifest=manifest)
    assert run_container.last.downloads == []
    assert run_container.last.model_restores == []


@pytest.mark.parametrize("location", ["", "inline", '{"assetNestedLocations": []}', None])
def test_a_definition_without_an_s3_manifest_location_has_no_control_path(run_container, location):
    with pytest.raises(ValueError, match="could not list"):
        run_container(transfer_definition(cosmosControlPath=_uri("edge.mp4"), inputManifestS3Location=location))


def test_a_list_in_the_definition_itself_is_ignored(run_container):
    with pytest.raises(ValueError, match="could not list"):
        run_container(transfer_definition(cosmosControlPath=_uri("edge.mp4"), assetNestedLocations=[]),
                      manifest={})
    with pytest.raises(ValueError, match="within the run's asset"):
        run_container(transfer_definition(cosmosControlPath=_uri("inner/edge.mp4"), assetNestedLocations=[]),
                      manifest=WITH_NESTED)


def test_a_transfer_run_with_no_control_path_does_not_read_the_list(run_container):
    record = run_container(transfer_definition(cosmosControlPath=""), manifest=None)
    assert record.downloads


def test_transfer_named_only_by_the_job_environment_is_checked_too(run_container, monkeypatch):
    """The launch function checks only when the run's own mode is transfer; the container checks
    whenever it runs in transfer, including when the mode comes from the job's TASK_MODE environment."""
    monkeypatch.setenv("TASK_MODE", "transfer")
    with pytest.raises(ValueError, match="within the run's asset"):
        run_container(transfer_definition(taskMode="", cosmosControlPath=_uri("inner/edge.mp4")),
                      manifest=WITH_NESTED)


def test_the_manifest_is_read_from_the_step_location(container, monkeypatch):
    reads = []
    monkeypatch.setattr(container.manifest_io, "_get_json", lambda location: reads.append(location) or {})
    assert container.run_nested_locations(transfer_definition()) is None
    assert reads == [RUN_MANIFEST]
