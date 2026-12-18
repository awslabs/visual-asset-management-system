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

TILE_FOLDER = "dbM/xidM/scans/north/scan.laz/preview/PointCloudLabels/"


def _definition(**overrides):
    mod = support.load("constructPipeline.py")
    overrides.setdefault("inputAssetRootBucket", "in-bkt")
    return support.run_construct(mod, support.construct_event(**overrides))[1]


AUX = "s3://aux/dbM/xidM/scans/north/scan.laz/preview"


def _location(path=AUX, database="dbM", key="xidM/scans/north/scan.laz", bucket="in-bkt", root="in-bkt"):
    return support.load("pclLaunchOptions.py").viewer_tiles_location(path, database, key, bucket, root)


@pytest.mark.unit
class TestViewerTilesLocation:
    @pytest.mark.parametrize("path", [AUX, AUX + "/", AUX + "/PointCloudLabels", AUX + "/PointCloudLabels/"])
    def test_the_inputs_own_folder_resolves_with_or_without_the_registered_suffix(self, path):
        assert _location(path) == ("aux", TILE_FOLDER)

    def test_a_single_file_asset_and_a_leading_slash_key(self):
        assert _location("s3://aux/dbM/xidM/scan.laz/preview", key="/xidM/scan.laz") == (
            "aux", "dbM/xidM/scan.laz/preview/PointCloudLabels/")

    def test_a_key_with_spaces_and_nesting(self):
        assert _location("s3://aux/dbM/xidM/a b/c d.laz/preview", key="xidM/a b/c d.laz") == (
            "aux", "dbM/xidM/a b/c d.laz/preview/PointCloudLabels/")

    @pytest.mark.parametrize("path", [
        # another file's folder
        "s3://aux/dbM/xidM/scans/north/other.laz/preview",
        # another database's folder
        "s3://aux/dbOther/xidM/scans/north/scan.laz/preview",
        # a folder whose name merely contains the input key
        "s3://aux/dbM/xidM/scans/north/scan.laz.bak/preview",
        "s3://aux/dbM/x/xidM/scans/north/scan.laz/preview",
        "s3://aux/dbM/xidM/scans/north/scan.laz/sub/scan.laz/preview",
        "s3://aux/dbM/xidM/scans/north/scan.laz/preview/a.glb/preview",
        # another viewer's folder, no folder, not an s3 location
        "s3://aux/dbM/xidM/scans/north/scan.laz/preview/PotreeViewer",
        "s3://aux/dbM/xidM/scans/north/scan.laz/preview/PointCloudLabels/extra",
        "s3://aux/dbM/xidM/scans/north/scan.laz/other",
        "", None, 5, "dbM/xidM/preview", "s3://aux", "s3://aux/", "s3://aux/preview",
        "s3://aux/dbM/../scan/preview/PointCloudLabels", "s3://aux/dbM//scan/preview", "s3://aux/db\nM/scan/preview",
    ])
    def test_anything_but_the_inputs_own_folder_gives_no_location(self, path):
        assert _location(path) is None

    def test_an_input_that_is_not_an_asset_file_gets_no_tiles(self):
        # An earlier step's output sits in the run bucket; its manifest entry keeps the asset file's prefix.
        assert _location(bucket="run-bkt", root="in-bkt") is None
        assert _location(bucket="in-bkt", root="") is None
        assert _location(bucket="in-bkt", root=None) is None

    @pytest.mark.parametrize("database,key", [("", "xidM/scans/north/scan.laz"), ("dbM", ""), ("dbM", "xidM/folder/"),
                                              (None, "xidM/scans/north/scan.laz"), ("dbM", None)])
    def test_a_missing_identity_gets_no_tiles(self, database, key):
        assert _location(database=database, key=key) is None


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
        definition = _definition(auxPreviewS3Path=AUX)
        assert definition["viewerTiles"] == {"bucketName": "aux", "objectDir": TILE_FOLDER}
        assert definition["definitionVersion"] == 1

    def test_a_registered_suffix_resolves_to_the_same_folder(self):
        definition = _definition(auxPreviewS3Path=AUX + "/PointCloudLabels")
        assert definition["viewerTiles"]["objectDir"] == TILE_FOLDER

    def test_a_run_without_a_location_builds_a_definition_with_no_tile_key(self):
        assert "viewerTiles" not in _definition()
        assert "viewerTiles" not in _definition(auxPreviewS3Path="s3://aux/dbM/xidM/scan/other")

    def test_a_manifest_that_names_another_files_or_databases_folder_builds_no_tile_key(self):
        for path in ("s3://aux/dbM/xidM/scans/north/other.laz/preview",
                     "s3://aux/dbOther/xidM/scans/north/scan.laz/preview",
                     "s3://aux/dbM/xidM/scans/north/scan.laz.bak/preview/PointCloudLabels"):
            definition = _definition(auxPreviewS3Path=path)
            assert "viewerTiles" not in definition
            assert definition["options"]["viewerTiles"] is True

    def test_a_chained_input_in_the_run_bucket_builds_no_tile_key(self):
        definition = _definition(auxPreviewS3Path=AUX, inputAssetRootBucket="asset-bkt")
        assert "viewerTiles" not in definition

    def test_an_event_without_the_database_id_builds_no_tile_key(self):
        assert "viewerTiles" not in _definition(auxPreviewS3Path=AUX, databaseId="")

    def test_the_tile_folder_is_not_the_temporary_files_folder(self):
        definition = _definition(auxPreviewS3Path=AUX)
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
        out = support.run_construct(mod, support.construct_event(auxPreviewS3Path=AUX, inputAssetRootBucket="in-bkt"))[0]
        assert len(json.dumps(out["definition"])) < 8000
