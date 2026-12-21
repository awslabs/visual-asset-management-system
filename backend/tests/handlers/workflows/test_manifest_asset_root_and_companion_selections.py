# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A workflow input's place in its asset, as every step's manifest names it, and the per-file records of a
single-file asset's companion-folder selection.

Some assets keep a location key with a leading ``/``, such as ``/scans/``, while their files are stored under
``scans/...``. Each manifest entry's ``assetRootS3Key`` is the location as the asset's keys start, so a path a
pipeline joins to it names the file's key; the workflow input rows keep the stored location. A single-file
asset's whole-asset selection (``/``) is its object, so with ``metadataInputs.assetFileMetadata`` on it leaves
a companion-folder selection (``/extras/``) to be expanded into one record per file.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.common.workflows import executionRecords as er
from backend.backend.common.workflows import templateRender as tr
from backend.tests.handlers.workflows.test_executeWorkflow import ewv2 as ew
from backend.tests.handlers.workflows.test_interimPipelineTracking import ipt
from backend.tests.handlers.workflows.test_leading_slash_location_expansion import (
    SINGLE_FILE_KEYS, _build, _expanded)

MOD = "backend.backend.handlers.workflows.executeWorkflow"

FOLDER = pytest.mark.parametrize("stored", ["/scans/", "scans/"], ids=["leading-slash", "control"])
SINGLE_FILE = pytest.mark.parametrize("stored", ["/scans/model.glb", "scans/model.glb"],
                                      ids=["leading-slash", "control"])


def _input(selection):
    return {"databaseId": "db1", "assetId": "a1", "relativeFileKey": selection, "versionId": ""}


def _step_one_entries(stored, selections):
    records = {("db1", "a1"): {"bucketId": "bkt-id", "assetLocation": {"Key": stored}}}
    with patch(f"{MOD}._asset_bucket_details", return_value={"bucketName": "bkt"}), \
            patch(f"{MOD}.folder_input_exclude_locations", return_value=[]), \
            patch(f"{MOD}._asset_table", return_value=MagicMock()):
        return ew._build_input_manifest_entries([_input(s) for s in selections], records)


def _join(root, relative_path):
    """A path joined to `assetRootS3Key` as the custom pipelines guide describes it."""
    return root + relative_path[1:] if root.endswith("/") else root + relative_path


@pytest.mark.unit
class TestStepOneManifestAssetRoot:

    @FOLDER
    def test_a_folder_assets_root_is_the_prefix_of_its_keys(self, stored):
        entries = _step_one_entries(stored, ["/a.glb", "/sub/", "/"])
        assert [(e["assetRootS3Key"], e["assetRootBucket"]) for e in entries] == [("scans/", "bkt")] * 3
        assert [e["key"] for e in entries] == ["scans/a.glb", "scans/sub/", "scans/"]

    @FOLDER
    def test_a_path_joined_to_the_root_names_the_files_key(self, stored):
        (entry,) = _step_one_entries(stored, ["/sub/b.glb"])
        assert _join(entry["assetRootS3Key"], "/sub/b.glb") == entry["key"] == "scans/sub/b.glb"

    @SINGLE_FILE
    def test_a_single_file_assets_root_is_its_objects_key(self, stored):
        obj, companion = _step_one_entries(stored, ["/model.glb", "/extras/n.txt"])
        assert obj["assetRootS3Key"] == companion["assetRootS3Key"] == "scans/model.glb"
        assert obj["key"] == "scans/model.glb"
        assert _join(companion["assetRootS3Key"], "/extras/n.txt") == companion["key"]

    @FOLDER
    def test_the_template_tag_renders_the_root_of_the_keys(self, stored):
        manifest = {"inputFiles": _step_one_entries(stored, ["/a.glb"])}
        out = json.loads(tr.render_config('{"root": "{{firstAssetFileAssetRootS3Key}}"}', manifest, {}))
        assert out["root"] == "scans/"

    def test_a_location_that_is_only_a_slash_names_no_root(self):
        entry = er.build_manifest_entry("/a.glb", "bkt", "a.glb", asset_root_s3_key="/")
        assert (entry["assetRootS3Key"], entry["assetRootBucket"]) == ("", "")


@pytest.mark.unit
class TestLaterStepManifestAssetRoot:
    """Steps 2 and later rebuild each original input from its workflow input row, which keeps the stored
    location, and read an earlier step's output in place of an input at the same path."""

    @FOLDER
    def test_original_and_shadowed_inputs_name_the_root_of_the_keys(self, stored):
        inputs_table = MagicMock(query=MagicMock(return_value={"Items": [
            {"inputAssetFileKey": "/scans/a.glb", "databaseId": "db1", "assetId": "a1",
             "s3Bucket": "bkt", "assetRootS3Key": stored, "versionId": "v1"},
            {"inputAssetFileKey": "/scans/sub/b.glb", "databaseId": "db1", "assetId": "a1",
             "s3Bucket": "bkt", "assetRootS3Key": stored, "versionId": "v2"},
        ]}))
        body = {
            "workflowExecutionId": "EXEC1",
            "workflowExecutionS3InputOutputBucket": "runbkt",
            "outputFilesPrefix": "pipelines/p1/EXEC1/files/",
            "nextPipelineManifestS3Key": "in/EXEC1/pipeline2/manifest.json",
        }
        captured = {}
        put_object = MagicMock(side_effect=lambda **kw: captured.update({kw["Key"]: kw["Body"]}))
        listing = [{"key": "pipelines/p1/EXEC1/files/sub/b.glb", "relativePath": "/sub/b.glb",
                    "versionId": "ov1", "fileSize": 1, "contentType": ""}]
        with patch.object(ipt.dynamodb, "Table", return_value=inputs_table), \
                patch.object(ipt.s3c, "put_object", put_object), \
                patch.object(ipt.eo, "list_current_output_files", return_value=listing):
            ipt.prepare_next_pipeline(body)
        files = json.loads(captured[body["nextPipelineManifestS3Key"]].decode("utf-8"))["inputFiles"]
        by_path = {f["relativePath"]: f for f in files}
        assert (by_path["/a.glb"]["key"], by_path["/a.glb"]["assetRootS3Key"]) == ("scans/a.glb", "scans/")
        assert by_path["/a.glb"]["assetRootBucket"] == "bkt"
        shadowed = by_path["/sub/b.glb"]
        assert (shadowed["bucket"], shadowed["key"]) == ("runbkt", "pipelines/p1/EXEC1/files/sub/b.glb")
        assert (shadowed["assetRootS3Key"], shadowed["assetRootBucket"]) == ("scans/", "bkt")


@pytest.mark.unit
class TestASingleFileAssetsWholeAssetAndCompanionFolder:

    @SINGLE_FILE
    @pytest.mark.parametrize("selections", [["/extras/", "/"], ["/", "/extras/"], ["", "/extras/"]],
                             ids=["folder-then-whole", "whole-then-folder", "empty-then-folder"])
    def test_the_companion_folders_files_get_a_record(self, stored, selections):
        group, prefixes = _build(stored, selections, keys=SINGLE_FILE_KEYS)
        assert prefixes == ["scans/model.glb/extras/"]
        assert _expanded(group) == {"/extras/n.txt": {"material": "ink"}}
        assert group["fileExpansion"]["selections"] == ["/extras/"]

    @SINGLE_FILE
    def test_they_match_the_companion_folder_selected_alone(self, stored):
        both, _ = _build(stored, ["/extras/", "/"], keys=SINGLE_FILE_KEYS)
        alone, _ = _build(stored, ["/extras/"], keys=SINGLE_FILE_KEYS)
        assert _expanded(both) == _expanded(alone)
        assert both["fileExpansion"] == alone["fileExpansion"]

    @FOLDER
    def test_a_folder_assets_whole_asset_selection_still_covers_its_folders(self, stored):
        group, prefixes = _build(stored, ["/sub/", "/"])
        assert prefixes == ["scans/"]
        assert group["fileExpansion"]["selections"] == ["/"]
