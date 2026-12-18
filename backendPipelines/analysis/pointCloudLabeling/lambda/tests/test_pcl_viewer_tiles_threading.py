#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The viewer tile location: from the manifest's per-file auxiliary preview path through vamsExecute and
openPipeline to the container definition, and the option that turns the tiles off. A run without a usable
location still builds a definition; it just names no tile folder."""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcl_test_support as support  # noqa: E402

TILE_FOLDER = "dbM/xidM/scan/preview/PointCloudLabels/"


def _definition(**overrides):
    mod = support.load("constructPipeline.py")
    return support.run_construct(mod, support.construct_event(**overrides))[1]


@pytest.mark.unit
class TestViewerTilesLocation:
    @pytest.mark.parametrize("path,expected", [
        ("s3://aux/dbM/xidM/scan/preview", ("aux", "dbM/xidM/scan/preview/PointCloudLabels/")),
        ("s3://aux/dbM/xidM/scan/preview/", ("aux", "dbM/xidM/scan/preview/PointCloudLabels/")),
        ("s3://aux/dbM/xidM/scan/preview/PointCloudLabels", ("aux", "dbM/xidM/scan/preview/PointCloudLabels/")),
        ("s3://aux/dbM/xidM/scan/preview/PointCloudLabels/", ("aux", "dbM/xidM/scan/preview/PointCloudLabels/")),
        # a single-file asset and a nested key
        ("s3://aux/dbM/xidM/scan.laz/preview/PointCloudLabels", ("aux", "dbM/xidM/scan.laz/preview/PointCloudLabels/")),
        ("s3://aux/dbM/xidM/survey/north/a b.laz/preview/PointCloudLabels",
         ("aux", "dbM/xidM/survey/north/a b.laz/preview/PointCloudLabels/")),
    ])
    def test_a_manifest_preview_path_resolves_to_the_tile_folder(self, path, expected):
        assert support.load("pclLaunchOptions.py").viewer_tiles_location(path) == expected

    @pytest.mark.parametrize("path", [
        "", None, 5, "dbM/xidM/preview", "s3://aux", "s3://aux/", "s3://aux/preview",
        "s3://aux/dbM/xidM/scan/preview/PotreeViewer", "s3://aux/dbM/xidM/scan/other",
        "s3://aux/dbM/../scan/preview/PointCloudLabels", "s3://aux/dbM//scan/preview",
        "s3://aux/dbM/scan/preview/PointCloudLabels/extra", "s3://aux/db\nM/scan/preview",
    ])
    def test_anything_else_gives_no_location(self, path):
        assert support.load("pclLaunchOptions.py").viewer_tiles_location(path) is None


@pytest.mark.unit
class TestThroughTheLambdas:
    def test_vamsexecute_forwards_the_manifest_preview_path(self):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        resp, invoke, _, _ = support.run_vams_execute(mod)
        assert resp["statusCode"] == 200
        assert support.invoked_payload(invoke)["auxPreviewS3Path"] == "s3://aux/dbM/xidM/scan/preview"

    def test_vamsexecute_forwards_the_pipeline_suffix_when_the_manifest_has_one(self):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        doc = support.manifest()
        doc["auxPreviewPipelineSuffix"] = "/PointCloudLabels"
        _, invoke, _, _ = support.run_vams_execute(mod, manifest_doc=doc)
        assert support.invoked_payload(invoke)["auxPreviewS3Path"] == "s3://aux/dbM/xidM/scan/preview/PointCloudLabels"

    def test_vamsexecute_without_a_preview_prefix_forwards_an_empty_path_and_still_runs(self):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        doc = support.manifest(auxPreviewPrefix="")
        resp, invoke, send_failure, _ = support.run_vams_execute(mod, manifest_doc=doc)
        assert resp["statusCode"] == 200
        send_failure.assert_not_called()
        assert support.invoked_payload(invoke)["auxPreviewS3Path"] == ""

    def test_openpipeline_puts_the_path_in_the_state_machine_input(self):
        mod = support.load("openPipeline.py")
        _, start, _, _ = support.run_open_pipeline(mod, support.open_event(auxPreviewS3Path="s3://aux/x/preview"))
        assert json.loads(start.call_args.kwargs["input"])["auxPreviewS3Path"] == "s3://aux/x/preview"

    def test_openpipeline_from_an_older_caller_sends_an_empty_path(self):
        mod = support.load("openPipeline.py")
        _, start, _, _ = support.run_open_pipeline(mod, support.open_event())
        assert json.loads(start.call_args.kwargs["input"])["auxPreviewS3Path"] == ""


@pytest.mark.unit
class TestDefinition:
    def test_the_definition_names_the_tile_folder(self):
        definition = _definition(auxPreviewS3Path="s3://aux/dbM/xidM/scan/preview")
        assert definition["viewerTiles"] == {"bucketName": "aux", "objectDir": TILE_FOLDER}
        assert definition["definitionVersion"] == 1

    def test_a_registered_suffix_resolves_to_the_same_folder(self):
        definition = _definition(auxPreviewS3Path="s3://aux/dbM/xidM/scan/preview/PointCloudLabels")
        assert definition["viewerTiles"]["objectDir"] == TILE_FOLDER

    def test_a_run_without_a_location_builds_a_definition_with_no_tile_key(self):
        assert "viewerTiles" not in _definition()
        assert "viewerTiles" not in _definition(auxPreviewS3Path="s3://aux/dbM/xidM/scan/other")

    def test_the_tile_folder_is_not_the_temporary_files_folder(self):
        definition = _definition(auxPreviewS3Path="s3://aux/dbM/xidM/scan/preview")
        assert definition["stages"][0]["temporaryFiles"]["objectDir"] == "pipelines/pcl/E1/"

    def test_the_option_is_forwarded_on_and_off(self):
        assert _definition()["options"]["viewerTiles"] is True
        assert _definition(runOptions={"viewerTiles": False})["options"]["viewerTiles"] is False

    def test_a_non_boolean_option_is_refused(self):
        mod = support.load("constructPipeline.py")
        with pytest.raises(Exception, match="viewerTiles"):
            support.run_construct(mod, support.construct_event(runOptions={"viewerTiles": "yes"}))

    def test_the_definition_still_fits_a_batch_command_override(self):
        mod = support.load("constructPipeline.py")
        out = support.run_construct(mod, support.construct_event(auxPreviewS3Path="s3://aux/" + "a/" * 60 + "preview"))[0]
        assert len(json.dumps(out["definition"])) < 8000
