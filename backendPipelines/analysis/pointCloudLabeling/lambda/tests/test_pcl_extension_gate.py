#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The input-extension gate of the point cloud labeling pipeline is exact at both of its sites.

openPipeline tests membership of the comma-separated ALLOWED_INPUT_FILEEXTENSIONS list exactly, so an
extension that is merely a prefix of a listed one is rejected before a GPU Batch job is started, and vamsExecute
refuses the same files (and a preview file's name) before the pipeline is invoked."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcl_test_support as support  # noqa: E402

LISTED = [".e57", ".las", ".laz", ".ply"]
# Each is a strict prefix of a listed extension, so a containment test against the joined string admits it.
PREFIXES = [".e", ".e5", ".l", ".la", ".p", ".pl", ".ply,", ".laz,"]


def _open(extension, allowed=None):
    env = {"ALLOWED_INPUT_FILEEXTENSIONS": allowed} if allowed is not None else None
    mod = support.load("openPipeline.py", env)
    event = support.open_event(inputS3AssetFilePath=f"s3://abkt/xidM/scan{extension}")
    return support.run_open_pipeline(mod, event)


@pytest.mark.unit
class TestOpenPipelineExtensionGate:
    @pytest.mark.parametrize("extension", sorted(set(PREFIXES)))
    def test_prefix_of_a_listed_extension_is_rejected(self, extension):
        resp, start, _, send_failure = _open(extension)
        assert resp["statusCode"] == 400
        start.assert_not_called()
        # The workflow task waits on the callback token, so the rejection is reported, not only returned.
        assert send_failure.call_count == 1
        assert send_failure.call_args.kwargs["taskToken"] == "tok-123"

    @pytest.mark.parametrize("extension", LISTED + [e.upper() for e in LISTED] + [".Laz", ".PlY"])
    def test_listed_extension_is_accepted(self, extension):
        resp, start, _, send_failure = _open(extension)
        assert resp["statusCode"] == 200
        start.assert_called_once()
        send_failure.assert_not_called()

    @pytest.mark.parametrize("name", ["scan", "scan.json", "scan.detections.json", "scan.pdf", "scan.xyz", "scan.laz.bak"])
    def test_other_names_are_rejected(self, name):
        resp, start, _, _ = _open_name(name)
        assert resp["statusCode"] == 400
        start.assert_not_called()

    def test_whitespace_around_list_members_is_tolerated(self):
        resp, start, _, _ = _open(".laz", allowed=".e57, .las , .laz,.ply")
        assert resp["statusCode"] == 200
        start.assert_called_once()

    def test_a_folder_is_rejected_and_reported(self):
        mod = support.load("openPipeline.py")
        resp, start, _, send_failure = support.run_open_pipeline(
            mod, support.open_event(inputS3AssetFilePath="s3://abkt/xidM/folder/"))
        assert resp["statusCode"] == 400
        start.assert_not_called()
        assert send_failure.call_count == 1

    def test_the_builder_supplies_the_allow_list(self):
        """openPipeline reads ALLOWED_INPUT_FILEEXTENSIONS at import with no default, so the function's own
        builder must set it, else every cold start raises KeyError while synth and these tests still pass.
        The builder belongs to the infrastructure package and may not exist yet in this checkout."""
        builder = os.path.normpath(os.path.join(
            support.BACKEND_PIPELINES_DIR, "..", "infra", "lib", "nestedStacks", "pipelines", "analysis",
            "pointCloudLabeling", "lambdaBuilder", "pointCloudLabelingFunctions.ts"))
        if not os.path.isfile(builder):
            pytest.skip("the CDK builder is not part of this checkout")
        with open(builder, encoding="utf-8") as fh:
            source = fh.read()
        start = source.index("export function buildOpenPipelineFunction")
        end = source.find("\nexport function", start + 1)
        assert "ALLOWED_INPUT_FILEEXTENSIONS" in source[start:end if end != -1 else len(source)]


def _open_name(name):
    mod = support.load("openPipeline.py")
    event = support.open_event(inputS3AssetFilePath=f"s3://abkt/xidM/{name}")
    return support.run_open_pipeline(mod, event)


@pytest.mark.unit
class TestVamsExecuteExtensionGate:
    @pytest.mark.parametrize("key", ["xidM/a.e57", "xidM/a.LAS", "xidM/dir.d/a.laz", "xidM/a.b.PLY"])
    def test_a_listed_file_is_launched(self, key):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        manifest = support.manifest(key=key)
        resp, invoke, send_failure, _ = support.run_vams_execute(mod, manifest_doc=manifest)
        assert resp["statusCode"] == 200
        invoke.assert_called_once()
        send_failure.assert_not_called()

    @pytest.mark.parametrize("key", ["xidM/a.l", "xidM/a.las,", "xidM/a.txt", "xidM/a", "xidM/a.detections.json",
                                     "xidM/a.laz.previewFile.gif", "xidM/a.previewFile.ply", "xidM/.ply"])
    def test_any_other_file_is_refused_and_reported_before_the_pipeline_starts(self, key):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        manifest = support.manifest(key=key)
        resp, invoke, send_failure, head = support.run_vams_execute(mod, manifest_doc=manifest)
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        head.head_object.assert_not_called()
        assert send_failure.call_count == 1
        assert send_failure.call_args.kwargs["taskToken"] == "tok-123"
        assert send_failure.call_args.kwargs["error"] == "PointCloudLabelingRefused"

    def test_the_gate_matches_the_bundle_filters(self):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        assert list(mod.ALLOWED_INPUT_FILE_EXTENSIONS) == LISTED
