# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A failed input check names the file by its path in the asset, not by its path in the container.

The container downloads each input under its own input directory and checks the copy. The person reading a
failed run knows the file by where it sits in the asset (``/inputs/bad.png``); a path under the container's
input directory means nothing to them. Two halves are held here: ``__main__.input_asset_path`` works the
asset path out of the pipeline definition, and ``preprocess.validate_image`` names it, and never the local
path, in each of its refusals.
"""

import importlib.util
import os
from unittest.mock import MagicMock

import pytest

import preprocess

_CONTAINER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def main_module():
    spec = importlib.util.spec_from_file_location(
        "imageto3d_container_main_asset_path", os.path.join(_CONTAINER_DIR, "__main__.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.unit
class TestInputAssetPath:
    def test_the_primary_input_is_named_by_its_manifest_relative_path(self, main_module):
        definition = {"assetId": "x1", "inputRelativePath": "/inputs/bad.png",
                      "inputFile": {"bucketName": "b", "objectKey": "projects/site-a/inputs/bad.png"}}
        assert main_module.input_asset_path("projects/site-a/inputs/bad.png", definition) == "/inputs/bad.png"

    def test_another_view_is_placed_by_the_asset_root_key(self, main_module):
        """Only the primary input carries a relativePath; the other views sit under the same asset root."""
        definition = {"assetId": "x1", "inputRelativePath": "/views/cat_front.png",
                      "inputAssetRootS3Key": "projects/site-a/",
                      "inputFile": {"bucketName": "b", "objectKey": "projects/site-a/views/cat_front.png"}}
        assert main_module.input_asset_path(
            "projects/site-a/views/cat_back.png", definition) == "/views/cat_back.png"

    def test_an_empty_folder_name_below_the_root_is_kept(self, main_module):
        definition = {"inputAssetRootS3Key": "projects/site-a/"}
        assert main_module.input_asset_path("projects/site-a//odd.png", definition) == "//odd.png"

    def test_without_a_root_the_asset_id_segment_of_the_key_places_the_file(self, main_module):
        definition = {"assetId": "x1", "inputFile": {"bucketName": "b", "objectKey": "x1/inputs/bad.png"}}
        assert main_module.input_asset_path("x1/inputs/bad.png", definition) == "/inputs/bad.png"

    def test_a_key_nothing_places_is_named_by_its_file_name(self, main_module):
        assert main_module.input_asset_path("pipelines/job/output/step/bad.png", {}) == "bad.png"

    def test_the_download_records_each_local_path_with_its_asset_path(self, main_module, monkeypatch):
        monkeypatch.setattr(main_module, "download_input_image",
                            lambda entry, **_: f"/tmp/input/{os.path.basename(entry['objectKey'])}")
        asset_paths = {}
        paths = main_module.download_input_images({
            "assetId": "x1", "inputRelativePath": "/views/cat_front.png",
            "inputAssetRootS3Key": "x1/",
            "inputFile": {"bucketName": "b", "objectKey": "x1/views/cat_front.png"},
            "inputFiles": [{"bucketName": "b", "objectKey": "x1/views/cat_front.png"},
                           {"bucketName": "b", "objectKey": "x1/views/cat_back.png"}],
        }, asset_paths)
        assert asset_paths == {str(paths[0]): "/views/cat_front.png", str(paths[1]): "/views/cat_back.png"}


PIL = pytest.importorskip("PIL")
_NO_PILLOW = isinstance(PIL, MagicMock)


@pytest.mark.unit
@pytest.mark.skipif(_NO_PILLOW, reason="Pillow is not installed; these tests decode real files")
class TestValidateImageNamesTheAssetPath:
    ASSET_PATH = "/inputs/bad.png"

    def _refusal(self, local_path, asset_path=ASSET_PATH):
        with pytest.raises(preprocess.PreprocessError) as refused:
            preprocess.validate_image(local_path, asset_path)
        return str(refused.value)

    def _assert_names_the_asset_path_only(self, message, tmp_path):
        assert self.ASSET_PATH in message
        assert str(tmp_path) not in message
        assert str(tmp_path).replace("\\", "/") not in message

    def test_a_missing_file(self, tmp_path):
        message = self._refusal(os.path.join(str(tmp_path), "bad.png"))
        assert message == "Input image not found: /inputs/bad.png"

    def test_an_empty_file(self, tmp_path):
        local = os.path.join(str(tmp_path), "bad.png")
        open(local, "wb").close()
        assert self._refusal(local) == "Input image is empty: /inputs/bad.png"

    def test_a_file_that_is_not_an_image(self, tmp_path):
        local = os.path.join(str(tmp_path), "bad.png")
        with open(local, "wb") as handle:
            handle.write(b"this is not an image")
        message = self._refusal(local)
        assert message.startswith("Input file is not a PNG or JPEG image: /inputs/bad.png. ")
        self._assert_names_the_asset_path_only(message, tmp_path)

    def test_a_png_that_cannot_be_read(self, tmp_path):
        from PIL import Image

        local = os.path.join(str(tmp_path), "bad.png")
        Image.new("RGB", (300, 300), (40, 160, 90)).save(local, format="PNG")
        with open(local, "rb") as handle:
            content = handle.read()
        # The signature and the header chunk stay, so the PNG decoder opens the file; one byte of the image
        # data is changed, so its checksum no longer matches and the structure check refuses it.
        middle = len(content) // 2
        with open(local, "wb") as handle:
            handle.write(content[:middle] + bytes([content[middle] ^ 0xFF]) + content[middle + 1:])
        message = self._refusal(local)
        assert message.startswith("Input file is not a readable image: /inputs/bad.png (")
        self._assert_names_the_asset_path_only(message, tmp_path)

    def test_without_an_asset_path_the_file_name_is_named_not_the_local_path(self, tmp_path):
        local = os.path.join(str(tmp_path), "bad.png")
        open(local, "wb").close()
        assert self._refusal(local, "") == "Input image is empty: bad.png"

    def test_prepare_input_image_passes_the_asset_path_on(self, tmp_path):
        local = os.path.join(str(tmp_path), "bad.png")
        open(local, "wb").close()
        with pytest.raises(preprocess.PreprocessError, match="^Input image is empty: /inputs/bad.png$"):
            preprocess.prepare_input_image(local, str(tmp_path), "none", asset_path=self.ASSET_PATH)
