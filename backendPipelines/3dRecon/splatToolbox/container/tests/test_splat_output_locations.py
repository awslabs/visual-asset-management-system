#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Where the output step lands a splat output, and where that file's viewer data goes.

The camera file is written before the output step runs, at the viewer data key of the file the output
will become, so the key must be the one the output step lands the output at and the one the auxiliary
preview stream reads. ``backendPipelines/tests/test_splat_output_location_rule_matches_core.py`` pins the
copied rules to the core; these tests pin how the container composes them.
"""

import pytest

from vams_utils import output_locations as ol


@pytest.mark.unit
class TestOutputFileKey:
    @pytest.mark.parametrize("location,extension,relative,key", [
        # The workflow's default /{{executionId}}/ extension names the leaf folder of each output.
        ("asset-1/", "/exec-1/", "scene.ply", "asset-1/exec-1/scene.ply"),
        ("asset-1/", "/exec-1/", "output/model.tar.gz", "asset-1/output/exec-1/model.tar.gz"),
        # A bucket registered under a base prefix: the location carries it.
        ("imports/asset-1/", "/exec-1/", "scene.sog", "imports/asset-1/exec-1/scene.sog"),
        # A stored leading '/' is not part of the key.
        ("/scans/", "/exec-1/", "scene.sog", "scans/exec-1/scene.sog"),
        # No extension, or one without a trailing '/', which is glued onto the file name.
        ("asset-1/", "/", "scene.ply", "asset-1/scene.ply"),
        ("asset-1/", "", "scene.ply", "asset-1/scene.ply"),
        ("asset-1/", "run-", "scene.ply", "asset-1/run-scene.ply"),
        # A single-file asset holds its outputs in its companion folder.
        ("uploads/capture.mp4", "/exec-1/", "scene.ply", "uploads/capture.mp4/exec-1/scene.ply"),
        # A path made only of a single-file asset's name names a key up its name chain.
        ("uploads/capture.mp4", "/", "capture.mp4/capture.mp4", "uploads/capture.mp4/capture.mp4"),
    ])
    def test_the_key_is_where_the_output_step_lands_the_output(self, location, extension, relative, key):
        assert ol.output_file_key(location, extension, relative) == key

    @pytest.mark.parametrize("location,relative", [
        ("", "scene.ply"),
        ("/", "scene.ply"),
        ("asset-1/", "../scene.ply"),
        # The file of a single-file asset, which the output step refuses to replace.
        ("uploads/capture.mp4", "capture.mp4"),
    ])
    def test_an_output_that_lands_in_no_file_has_none(self, location, relative):
        assert ol.output_file_key(location, "/", relative) is None


@pytest.mark.unit
class TestViewerDataKey:
    @pytest.mark.parametrize("suffix,key", [
        ("", "db1/asset-1/exec-1/scene.ply/preview/cameras.json"),
        ("/SplatViewer", "db1/asset-1/exec-1/scene.ply/preview/SplatViewer/cameras.json"),
        ("SplatViewer/", "db1/asset-1/exec-1/scene.ply/preview/SplatViewer/cameras.json"),
    ])
    def test_the_key_is_under_the_files_preview_folder_and_the_pipelines_subfolder(self, suffix, key):
        assert ol.viewer_data_key("db1", "asset-1/exec-1/scene.ply", suffix, "cameras.json") == key

    def test_the_stream_route_reads_the_same_key_for_the_files_full_key(self):
        """The viewer asks for ``{file key}/preview/cameras.json``; the stream route reads a full key under
        ``{databaseId}/`` (``streamAuxiliaryPreviewAsset.resolve_aux_preview_key``)."""
        file_key = "imports/asset-1/exec-1/scene.sog"
        key = ol.viewer_data_key("db1", file_key, "", "cameras.json")
        assert key == f"db1/{file_key}/preview/cameras.json"
