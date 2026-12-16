#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A preview is staged at its input's own path below the run's output files folder, empty segments kept.

The workflow's output step writes a file staged at ``files/<p>`` to the asset path ``/<p>``, so a key
below the folder that starts with ``/`` names a file whose path starts with ``//``. ``//x.glb`` is its
own file (an empty segment after the asset's folder), so its preview is staged at
``files//x.glb.previewFile.png``; staging it at ``files/x.glb...`` would replace the preview of the other
file ``/x.glb``. Paths without a leading empty segment are staged as before."""

import contextlib

import pytest

from preview_pipeline import core
from preview_pipeline.utils.pipeline.objects import StageInput, StageOutput

ASSET_ID = "xd130a6d6"
OUTPUT_FILES_DIR = "pipelines/preview3dThumbnail/j1/output/exec99/files/"

# (manifest relativePath, the key the preview is staged at below the output files folder)
CASES = [
    ("/x.glb", "x.glb.previewFile.png"),
    ("//x.glb", "/x.glb.previewFile.png"),
    ("///x.glb", "//x.glb.previewFile.png"),
    ("/a//b.glb", "a//b.glb.previewFile.png"),
    ("/sub/y.glb", "sub/y.glb.previewFile.png"),
]


class _Timer:
    @contextlib.contextmanager
    def phase(self, _name):
        yield


def _staged_key(monkeypatch, relative_path):
    uploads = []
    monkeypatch.setattr(core.s3, "upload", lambda bucket, key, path: uploads.append(key) or {"ok": True})
    stage_input = StageInput(bucketName="asset-bucket", objectKey=ASSET_ID + relative_path, fileExtension=".glb")
    stage_output = StageOutput(bucketName="asset-bucket", objectDir=OUTPUT_FILES_DIR)
    asset = {"relativePath": relative_path, "assetRootS3Key": f"{ASSET_ID}/", "assetRootBucket": "asset-bucket"}
    subdir = core._relative_subdir(stage_input, stage_output, ASSET_ID, asset)
    name = relative_path.rsplit("/", 1)[1] + ".previewFile.png"
    assert core._publish_preview(None, stage_output, subdir, f"/tmp/out/{name}", False, _Timer()) is None
    assert len(uploads) == 1
    assert uploads[0].startswith(OUTPUT_FILES_DIR)
    return uploads[0][len(OUTPUT_FILES_DIR):]


@pytest.mark.unit
@pytest.mark.parametrize("relative_path, staged", CASES)
def test_the_preview_is_staged_at_the_inputs_own_path(monkeypatch, relative_path, staged):
    assert _staged_key(monkeypatch, relative_path) == staged


@pytest.mark.unit
def test_a_double_slash_file_beside_its_single_slash_neighbour_gets_its_own_preview(monkeypatch):
    assert _staged_key(monkeypatch, "//x.glb") != _staged_key(monkeypatch, "/x.glb")


@pytest.mark.unit
@pytest.mark.parametrize("key, subdir", [
    (f"{ASSET_ID}//x.glb", "/"),
    (f"{ASSET_ID}///x.glb", "//"),
    (f"{ASSET_ID}/a//b.glb", "a//"),
    (f"{ASSET_ID}/x.glb", ""),
])
def test_without_the_manifest_the_key_keeps_its_empty_segments(key, subdir):
    stage_input = StageInput(bucketName="asset-bucket", objectKey=key, fileExtension=".glb")
    stage_output = StageOutput(bucketName="run-bucket", objectDir=OUTPUT_FILES_DIR)
    assert core._relative_subdir(stage_input, stage_output, ASSET_ID) == subdir


@pytest.mark.unit
def test_a_chained_double_slash_input_keeps_its_folder():
    # An earlier step staged //x.glb at files//x.glb.
    stage_input = StageInput(bucketName="run-bucket", objectKey=f"{OUTPUT_FILES_DIR}/x.glb", fileExtension=".glb")
    stage_output = StageOutput(bucketName="run-bucket", objectDir=OUTPUT_FILES_DIR)
    assert core._relative_subdir(stage_input, stage_output, ASSET_ID) == "/"
