#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The card a light rig draws behind its light is left out of the preview (#1427, review D1).

The OpenUSD StandardShaderBall sample keeps its lights under ``lights/emitterLeft`` and
``lights/emitterTop``: each holds a RectLight and a ``backplane`` sheet (20.6 x 20.6 and 63 x 63 units
against a ball of about 9). Neither sheet is a backdrop (they are 2.3 and 7 times the model, and no
enclosure), so the camera framed the card and the ball filled a corner of the frame. A flat sheet beside a
UsdLux light is a light card and follows the rule of a backdrop sheet. The stage below builds the sample's
shape; the sample itself gives a ball framed alone (bounds about 9 wide) where it gave a frame 20 wide."""

import numpy as np
import pytest

from conftest import requires_real
from preview_pipeline import scene_parts
from preview_pipeline.format_handlers import usd_handler


def _sheet(width, height, at=(0.0, 0.0, 0.0)):
    """Four points of a flat sheet in the x-z plane."""
    x, z = width / 2.0, height / 2.0
    return np.array([(-x, 0, -z), (x, 0, -z), (-x, 0, z), (x, 0, z)], dtype=np.float64) + np.asarray(at)


def _block(size=8.0):
    half = size / 2.0
    corners = [(x, y, z) for x in (-half, half) for y in (0, size) for z in (-half, half)]
    return np.array(corners, dtype=np.float64)


@pytest.mark.unit
class TestLightCardKeep:
    def test_a_flat_sheet_beside_a_light_is_left_out(self):
        keep = scene_parts.light_card_keep([_block(), _sheet(20.6, 20.6, (-30, 18, 17))], [False, True])
        assert keep.tolist() == [True, False]

    def test_a_sheet_that_is_not_beside_a_light_is_kept(self):
        assert scene_parts.light_card_keep([_block(), _sheet(20.6, 20.6)], [False, False]) is None

    def test_a_part_beside_a_light_that_is_not_a_flat_sheet_is_kept(self):
        """A lamp's bulb or shade stands beside its light and is real geometry."""
        assert scene_parts.light_card_keep([_block(), _block(3.0)], [False, True]) is None

    def test_both_cards_of_the_sample_go_and_the_model_stays(self):
        parts = [_block(), _sheet(20.6, 20.6, (-30, 18, 17)), _sheet(63.1, 63.3, (16, 61, 3)), _block(5.0)]
        assert scene_parts.light_card_keep(parts, [False, True, True, False]).tolist() == [True, False, False, True]

    def test_nothing_is_left_out_when_no_other_part_would_be_drawn(self):
        assert scene_parts.light_card_keep([_sheet(20, 20), _sheet(30, 30)], [True, True]) is None

    def test_a_part_without_points_is_kept_and_does_not_count_as_content(self):
        empty = np.zeros((0, 3))
        assert scene_parts.light_card_keep([_sheet(20, 20), empty], [True, False]) is None
        assert scene_parts.light_card_keep([_block(), _sheet(20, 20), empty], [False, True, False]).tolist() \
            == [True, False, True]

    def test_the_flags_must_match_the_parts(self):
        assert scene_parts.light_card_keep([_block(), _sheet(20, 20)], [True]) is None


def _stage(path, card_beside_light=True):
    from pxr import Gf, Usd, UsdGeom, UsdLux

    stage = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageUpAxis(stage, "Y")
    world = UsdGeom.Xform.Define(stage, "/World")
    stage.SetDefaultPrim(world.GetPrim())

    def mesh(prim_path, points, counts, indices):
        m = UsdGeom.Mesh.Define(stage, prim_path)
        m.GetPointsAttr().Set([Gf.Vec3f(*p) for p in points])
        m.GetFaceVertexCountsAttr().Set(counts)
        m.GetFaceVertexIndicesAttr().Set(indices)
        return m

    cube = [(x, y, z) for x in (-4, 4) for y in (0, 8) for z in (-4, 4)]
    mesh("/World/ball", cube, [4] * 6, [0, 1, 3, 2, 4, 6, 7, 5, 0, 4, 5, 1, 2, 3, 7, 6, 0, 2, 6, 4, 1, 5, 7, 3])

    UsdGeom.Xform.Define(stage, "/World/lights")
    UsdGeom.Xform.Define(stage, "/World/lights/emitterLeft")
    UsdLux.RectLight.Define(stage, "/World/lights/emitterLeft/light")
    sheet = [(-10, 0, -10), (10, 0, -10), (-10, 0, 10), (10, 0, 10)]
    mesh("/World/lights/emitterLeft/backplane", sheet, [3, 3], [0, 3, 1, 3, 0, 2])
    if not card_beside_light:
        UsdGeom.Xform.Define(stage, "/World/panel")
        mesh("/World/panel/backplane", sheet, [3, 3], [0, 3, 1, 3, 0, 2])
        stage.RemovePrim("/World/lights/emitterLeft/backplane")
    stage.GetRootLayer().Save()
    return str(path)


@pytest.mark.unit
@requires_real("pxr")
class TestUsdLightRig:
    def test_the_card_beside_a_light_is_not_drawn_or_framed(self, tmp_path):
        mesh = usd_handler.load(_stage(tmp_path / "rig.usda"))
        assert mesh.n_points == 8
        lo, hi = np.array(mesh.bounds[::2]), np.array(mesh.bounds[1::2])
        assert (hi - lo).max() == pytest.approx(8.0)

    def test_the_same_sheet_with_no_light_beside_it_is_still_drawn(self, tmp_path):
        mesh = usd_handler.load(_stage(tmp_path / "panel.usda", card_beside_light=False))
        assert mesh.n_points == 12
        lo, hi = np.array(mesh.bounds[::2]), np.array(mesh.bounds[1::2])
        assert (hi - lo).max() == pytest.approx(20.0)
