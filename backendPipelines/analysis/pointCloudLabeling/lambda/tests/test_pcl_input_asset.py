#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Where the input sits in its asset travels from the manifest to the container definition, unchanged.

``vamsExecute`` forwards the first input entry's ``relativePath``, ``assetRootS3Key`` and ``assetRootBucket``
as ``inputRelativePath``, ``inputAssetRootS3Key`` and ``inputAssetRootBucket``; ``openPipeline`` carries them
in the state-machine input; ``constructPipeline`` names them under the definition's ``inputAsset``. The
container derives the output subfolder from ``relativePath`` (only its first ``/`` dropped), so every hop
keeps the value byte for byte, empty segments included: ``//x`` is its own file in the empty-named folder."""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcl_test_support as support  # noqa: E402

# The relative paths the repository's input-asset rule names: /x, //x, ///x, /a//b and /sub/y.
RELATIVE_PATHS = ["/scan.laz", "//scan.laz", "///scan.laz", "/a//scan.laz", "/sub/scan.laz"]
ASSET = {"relativePath": "/maps/north/scan.laz", "assetRootS3Key": "projects/site-a/", "assetRootBucket": "in-bkt"}
EVENT_FIELDS = {"inputRelativePath": "/maps/north/scan.laz", "inputAssetRootS3Key": "projects/site-a/",
                "inputAssetRootBucket": "in-bkt"}


@pytest.mark.unit
@pytest.mark.parametrize("relative_path", RELATIVE_PATHS)
class TestEveryHopKeepsTheRelativePathVerbatim:
    def test_vams_execute_forwards_it(self, relative_path):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        manifest = support.manifest(relative_path=relative_path)
        manifest["inputFiles"][0]["key"] = "xidM" + relative_path
        resp, invoke, _, _ = support.run_vams_execute(mod, manifest_doc=manifest)
        assert resp["statusCode"] == 200
        payload = support.invoked_payload(invoke)
        assert payload["inputRelativePath"] == relative_path
        assert payload["inputAssetRootS3Key"] == "xidM/" and payload["inputAssetRootBucket"] == "abkt"

    def test_open_pipeline_forwards_it(self, relative_path):
        mod = support.load("openPipeline.py")
        _, start, _, _ = support.run_open_pipeline(mod, support.open_event(inputRelativePath=relative_path))
        assert json.loads(start.call_args.kwargs["input"])["inputRelativePath"] == relative_path

    def test_construct_pipeline_names_it_in_the_definition(self, relative_path):
        mod = support.load("constructPipeline.py")
        _, definition, _ = support.run_construct(mod, support.construct_event(inputRelativePath=relative_path))
        assert definition["inputAsset"]["relativePath"] == relative_path


@pytest.mark.unit
class TestTheInputAssetLocation:
    def test_vams_execute_forwards_the_first_entrys_location(self):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        manifest = support.manifest()
        manifest["inputFiles"][0].update(ASSET)
        manifest["inputFiles"][0]["key"] = "projects/site-a/maps/north/scan.laz"
        _, invoke, _, _ = support.run_vams_execute(mod, manifest_doc=manifest)
        payload = support.invoked_payload(invoke)
        assert {k: payload[k] for k in EVENT_FIELDS} == EVENT_FIELDS

    def test_an_entry_without_it_sends_empty_values(self):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        manifest = support.manifest()
        for name in ASSET:
            manifest["inputFiles"][0].pop(name, None)
        _, invoke, _, _ = support.run_vams_execute(mod, manifest_doc=manifest)
        payload = support.invoked_payload(invoke)
        assert [payload[k] for k in EVENT_FIELDS] == ["", "", ""]

    def test_open_pipeline_from_an_older_lambda_forwards_empty_values(self):
        mod = support.load("openPipeline.py")
        _, start, _, _ = support.run_open_pipeline(mod, support.open_event())
        sfn_input = json.loads(start.call_args.kwargs["input"])
        assert [sfn_input[k] for k in EVENT_FIELDS] == ["", "", ""]

    def test_construct_pipeline_names_the_whole_location(self):
        mod = support.load("constructPipeline.py")
        _, definition, _ = support.run_construct(mod, support.construct_event(**EVENT_FIELDS))
        assert definition["inputAsset"] == ASSET

    def test_an_event_without_it_names_empty_values(self):
        mod = support.load("constructPipeline.py")
        _, definition, _ = support.run_construct(mod, support.construct_event())
        assert definition["inputAsset"] == {"relativePath": "", "assetRootS3Key": "", "assetRootBucket": ""}

    def test_the_output_folder_is_not_changed_by_the_location(self):
        mod = support.load("constructPipeline.py")
        _, with_location, _ = support.run_construct(mod, support.construct_event(**EVENT_FIELDS))
        _, without, _ = support.run_construct(mod, support.construct_event())
        assert with_location["stages"][0]["outputFiles"] == without["stages"][0]["outputFiles"]
