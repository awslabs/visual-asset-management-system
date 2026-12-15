#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A Gaussian splat stored in USD completes without a thumbnail instead of failing (#1445).

3DGRUT writes a splat to USD in two forms, neither of them meshes. Its USD exporter writes ParticleField
prims (``ParticleField3DGaussianSplat``; ``ParticleField`` with a surfel kernel for 2D splats) holding the
Gaussians as attributes. Its NuRec exporter, which the Splat Toolbox runs for its .usdz, writes an NVIDIA
Omniverse NuRec volume: a ``Volume`` with ``omni:nurec:isNuRecVolume`` true and two ``OmniNuRecFieldAsset``
fields naming the splat data in ``splat.nurec``, beside an invisible 8-point collision mesh
(``fixtures/splat-toolbox-nurec.usda`` holds that prim structure, with no splat data). The upload trigger
starts a thumbnail run on the .usdz, which failed with "No valid mesh geometry found in USD stage" once per
splat run. The loader has no renderer for either form (half or full precision positions, orientations,
scales, opacities and spherical harmonics, partitioned for a large scene; or a packed .nurec), so the run
completes and writes the no-preview result. The stage tests need the real pxr and run inside the pipeline
image."""

import json
import logging
import os
import shutil
from unittest.mock import MagicMock

import pytest

import test_thumbnail_incomplete_preview as base
from conftest import requires_real
from preview_pipeline import core, media_preview
from preview_pipeline.format_handlers import usd_handler
from preview_pipeline.utils.pipeline.objects import PipelineStatus

_MESH = """
    def Mesh "Tri"
    {
        int[] faceVertexCounts = [3]
        int[] faceVertexIndices = [0, 1, 2]
        point3f[] points = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
    }"""


def _splat(type_name="ParticleField3DGaussianSplat", name="Splat"):
    return (f'\n    def {type_name} "{name}"\n    {{\n'
            '        point3f[] positions = [(0, 0, 0), (1, 1, 1)]\n'
            '        float[] opacities = [0.5, 0.9]\n    }')


def _stage(tmp_path, body, name="splat.usda"):
    path = tmp_path / name
    path.write_text('#usda 1.0\n(\n    defaultPrim = "World"\n    upAxis = "Y"\n)\n'
                    f'def Xform "World"\n{{{body}\n}}\n')
    return str(path)


# The prim structure of the Splat Toolbox's .usdz: a NuRec volume, its two fields and the invisible
# collision mesh.
NUREC_FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "splat-toolbox-nurec.usda")


def _usdz(tmp_path, layer, name):
    """``layer`` packaged as ``name``.usdz, with a stand-in splat.nurec beside it that a layer naming one
    (the NuRec fixture) takes into the package, as the Splat Toolbox's .usdz holds its splat data."""
    from pxr import Sdf, UsdUtils

    folder = tmp_path / name
    folder.mkdir()
    root = folder / os.path.basename(layer)
    shutil.copyfile(layer, root)
    (folder / "splat.nurec").write_bytes(b"not splat data")
    package = str(tmp_path / f"{name}.usdz")
    assert UsdUtils.CreateNewUsdzPackage(Sdf.AssetPath(str(root)), package)
    return package


def _over_nurec(tmp_path, body):
    """A stage of the NuRec fixture with ``body`` added under /World."""
    path = tmp_path / "nurec-and-more.usda"
    path.write_text('#usda 1.0\n(\n    defaultPrim = "World"\n    upAxis = "Z"\n'
                    f'    subLayers = [@{NUREC_FIXTURE}@]\n)\n'
                    f'over "World"\n{{{body}\n}}\n')
    return str(path)


@pytest.mark.unit
@requires_real("pxr", "pyvista", "vtk", "PIL")
class TestTheLoader:
    @pytest.mark.parametrize("type_name", ["ParticleField3DGaussianSplat", "ParticleField"])
    def test_a_stage_of_only_a_splat_is_named_as_one(self, tmp_path, type_name):
        with pytest.raises(usd_handler.GaussianSplatInUsd) as raised:
            usd_handler.load(_stage(tmp_path, _splat(type_name)))
        assert str(raised.value) == usd_handler.GAUSSIAN_SPLAT_IN_USD_MESSAGE

    def test_partitions_of_one_splat_are_still_one_outcome(self, tmp_path):
        body = _splat(name="Part0") + _splat(name="Part1")
        with pytest.raises(usd_handler.GaussianSplatInUsd):
            usd_handler.load(_stage(tmp_path, body))

    def test_a_mesh_beside_a_splat_is_drawn_as_before(self, tmp_path):
        data = usd_handler.load(_stage(tmp_path, _MESH + _splat()))
        assert data.n_points == 3

    def test_a_stage_with_no_splat_keeps_its_error(self, tmp_path):
        with pytest.raises(ValueError) as raised:
            usd_handler.load(_stage(tmp_path, '\n    def Xform "Empty"\n    {\n    }'))
        assert not isinstance(raised.value, usd_handler.GaussianSplatInUsd)
        assert str(raised.value) == "No valid mesh geometry found in USD stage"

    def test_the_splat_toolboxs_nurec_volume_is_named_as_a_splat(self):
        with pytest.raises(usd_handler.GaussianSplatInUsd) as raised:
            usd_handler.load(NUREC_FIXTURE)
        assert str(raised.value) == usd_handler.GAUSSIAN_SPLAT_IN_USD_MESSAGE

    def test_the_nurec_volume_packaged_as_a_usdz_is_named_as_a_splat(self, tmp_path):
        with pytest.raises(usd_handler.GaussianSplatInUsd):
            usd_handler.load(_usdz(tmp_path, NUREC_FIXTURE, "splat"))

    @pytest.mark.parametrize("prim_type, marker", [
        ("Volume", ""),
        ("Volume", "custom bool omni:nurec:isNuRecVolume = 0"),
        ("Volume", 'custom string omni:nurec:isNuRecVolume = "false"'),
        ("Volume", "custom int omni:nurec:isNuRecVolume = 1"),
        ("Volume", "custom bool omni:nurec:isNuRecVolume"),
        ("Xform", "custom bool omni:nurec:isNuRecVolume = 1"),
    ], ids=["volume-no-marker", "volume-bool-false", "volume-string-false", "volume-int-1",
            "volume-bool-no-value", "xform-bool-true"])
    def test_no_splat_without_a_true_bool_marker_on_a_volume(self, tmp_path, prim_type, marker):
        extent = "\n        float3[] extent = [(-1, -1, -1), (1, 1, 1)]" if prim_type == "Volume" else ""
        body = f'\n    def {prim_type} "Cloud"\n    {{{extent}\n        {marker}\n    }}'
        with pytest.raises(ValueError) as raised:
            usd_handler.load(_stage(tmp_path, body, name="volume.usda"))
        assert not isinstance(raised.value, usd_handler.GaussianSplatInUsd)
        assert str(raised.value) == "No valid mesh geometry found in USD stage"

    def test_an_invisible_nurec_volume_is_not_counted(self, tmp_path):
        body = ('\n    over "gauss"\n    {\n        over "gauss"\n        {\n'
                '            token visibility = "invisible"\n        }\n    }')
        with pytest.raises(ValueError) as raised:
            usd_handler.load(_over_nurec(tmp_path, body))
        assert not isinstance(raised.value, usd_handler.GaussianSplatInUsd)
        assert str(raised.value) == "No valid mesh geometry found in USD stage"

    def test_a_visible_mesh_beside_a_nurec_volume_is_drawn_as_before(self, tmp_path):
        data = usd_handler.load(_over_nurec(tmp_path, _MESH))
        assert data.n_points == 3

    def test_a_mesh_usdz_is_drawn_as_before(self, tmp_path):
        data = usd_handler.load(_usdz(tmp_path, _stage(tmp_path, _MESH, name="mesh.usda"), "mesh"))
        assert data.n_points == 3


@pytest.mark.unit
class TestTheRun:
    def _load(self, *args, **kwargs):
        raise usd_handler.GaussianSplatInUsd(usd_handler.GAUSSIAN_SPLAT_IN_USD_MESSAGE)

    def test_the_run_completes_and_writes_the_no_preview_result(self, tmp_path, caplog):
        put_json = MagicMock(side_effect=lambda bucket, key, body: key)
        result, _ = base._run(tmp_path, caplog, base._fetch_skipping(), base.RESULTS, put_json, load=self._load)
        assert result.status == PipelineStatus.COMPLETE, result.errorMessage
        assert result.errorMessage in (None, "")
        put_json.assert_called_once()
        bucket, key, body = put_json.call_args.args
        assert key.endswith(media_preview.NO_PREVIEW_RESULT_FILENAME)
        document = json.loads(body)
        assert document["reason"] == "gaussianSplatInUsd"
        assert document["message"] == usd_handler.GAUSSIAN_SPLAT_IN_USD_MESSAGE

    def test_without_a_results_location_the_run_still_completes(self, tmp_path, caplog):
        result, _ = base._run(tmp_path, caplog, base._fetch_skipping(), None, MagicMock(), load=self._load)
        assert result.status == PipelineStatus.COMPLETE

    def test_another_load_error_still_fails_the_run(self, tmp_path, caplog):
        def broken(*args, **kwargs):
            raise ValueError("No valid mesh geometry found in USD stage")

        result, _ = base._run(tmp_path, caplog, base._fetch_skipping(), base.RESULTS, MagicMock(), load=broken)
        assert result.status == PipelineStatus.FAILED
        assert "No valid mesh geometry" in result.errorMessage
