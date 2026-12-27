#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The orbit camera keeps the whole framed box inside the frame at every angle (#1447).

The camera distance came from the box's half extents at the focal point. The camera looks down at the
orbit's elevation, so it also sees the box's top, and the corners nearest to it project larger than
the extents at the focal point. A 1 m cube on a 60 m ground plane, whose ground the framing leaves
out, ran off the bottom of every orbit frame. The framing now keeps every corner of the box inside the
frame, with the same margin as before, at every orbit angle.

The projection tests run anywhere: they place the camera as the renderer does and project the eight
corners. The render test needs the real pyvista/VTK and runs inside the pipeline image (or a venv
holding its requirements, under a display).
"""

import numpy as np
import pytest

from conftest import requires_real
from preview_pipeline import renderer

# VTK's default view angle: 30 degrees from the bottom to the top of the frame.
_TAN_HALF_VIEW = np.tan(np.radians(15.0))

# Every angle the renderer places the camera at: the orbit frames, the still preview, and the still
# frames for image analysis (1 to MAX_STILL_VIEWS views from the still angle).
ORBIT_ANGLES = [i * 360.0 / renderer.DEFAULT_N_FRAMES for i in range(renderer.DEFAULT_N_FRAMES)]
STILL_ANGLES = [renderer.STILL_VIEW_DEG + i * 360.0 / n
                for n in range(1, renderer.MAX_STILL_VIEWS + 1) for i in range(n)]
ANGLES = ORBIT_ANGLES + STILL_ANGLES

RESOLUTIONS = [renderer.DEFAULT_RESOLUTION, renderer.DEFAULT_STILL_RESOLUTION,
               renderer.SPARSE_CHECK_RESOLUTION, (600, 800)]

# (lo, hi) of each framed box.
CUBE = ((-0.5, 0.0, -0.5), (0.5, 1.0, 0.5))  # the issue's 1 m cube; its 60 m ground is left out
CASES = {
    "cube_1m": CUBE,
    "flat_wide": ((-5.0, 0.0, -2.0), (5.0, 0.1, 2.0)),
    "tall_thin": ((-0.1, 0.0, -0.1), (0.1, 3.0, 0.1)),
    "off_centre": ((10.0, 5.0, -20.0), (11.5, 6.0, -19.0)),
    "backdrop_test_model": ((-0.5, 0.0, -0.3), (0.5, 0.7, 0.3)),  # MODEL in the backdrop tests
    "furniture": ((-4.0, 0.0, -3.0), (4.0, 2.5, 3.0)),
    "flat_square_sheet": ((-1.0, 0.0, -1.0), (1.0, 0.0, 1.0)),
    "vertical_sheet": ((-1.0, 0.0, 0.0), (1.0, 2.0, 0.0)),
}


def _corners(lo, hi):
    return np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])],
                    dtype=float)


def _projected(points, focal, radius, elevation, angle_deg, resolution):
    """Each point's screen position as a share of the half frame (in frame within [-1, 1] on both
    axes) and its depth, for the camera the renderer places at ``angle_deg``."""
    angle = np.radians(angle_deg)
    camera = focal + np.array([radius * np.cos(angle), elevation, radius * np.sin(angle)])
    forward = (focal - camera) / np.linalg.norm(focal - camera)
    right = np.cross(forward, (0.0, 1.0, 0.0))
    right /= np.linalg.norm(right)
    up = np.cross(right, forward)
    rel = points - camera
    depth = rel @ forward
    tan_h = _TAN_HALF_VIEW * resolution[0] / resolution[1]
    return (rel @ right) / (depth * tan_h), (rel @ up) / (depth * _TAN_HALF_VIEW), depth


def _worst_share(lo, hi, use_full_bounds, resolution):
    """The largest share of the half frame any corner reaches at any of the renderer's angles."""
    lo, hi = np.asarray(lo, dtype=float), np.asarray(hi, dtype=float)
    focal, radius, elevation = renderer._framing_for_bounds(lo, hi, use_full_bounds, resolution)
    corners = _corners(lo, hi)
    worst = 0.0
    for angle in ANGLES:
        x, y, depth = _projected(corners, focal, radius, elevation, angle, resolution)
        assert (depth > 0).all()
        worst = max(worst, float(np.abs(x).max()), float(np.abs(y).max()))
    return worst


@pytest.mark.unit
class TestEveryCornerInFrame:
    @pytest.mark.parametrize("resolution", RESOLUTIONS)
    @pytest.mark.parametrize("use_full_bounds", [True, False])
    @pytest.mark.parametrize("case", sorted(CASES))
    def test_every_corner_stays_inside_the_margin(self, case, use_full_bounds, resolution):
        padding = 1.15 if use_full_bounds else 1.25
        worst = _worst_share(*CASES[case], use_full_bounds, resolution)
        assert worst <= 1.0 / padding + 1e-9, f"{case}: a corner reaches {worst:.3f} of the half frame"

    def test_the_issue_cube_reaches_the_margin_and_no_further(self):
        """The framing is as close as the margin allows: some corner of the cube is on the margin."""
        worst = _worst_share(*CUBE, True, renderer.DEFAULT_RESOLUTION)
        assert worst == pytest.approx(1.0 / 1.15, rel=0.02)

    def test_moving_the_box_does_not_change_the_framing(self):
        lo, hi = np.array(CUBE[0]), np.array(CUBE[1])
        offset = np.array([10.0, 5.0, -20.0])
        _, radius, elevation = renderer._framing_for_bounds(lo, hi, True, renderer.DEFAULT_RESOLUTION)
        focal, moved_radius, moved_elevation = renderer._framing_for_bounds(
            lo + offset, hi + offset, True, renderer.DEFAULT_RESOLUTION)
        np.testing.assert_allclose(focal, (lo + hi) / 2 + offset)
        assert moved_radius == pytest.approx(radius) and moved_elevation == pytest.approx(elevation)

    def test_a_model_is_never_framed_closer_than_by_its_extents(self):
        """The extent-based distance is the lower bound: a flat wide model whose corners fit at that
        distance keeps it."""
        lo, hi = np.array(CASES["flat_wide"][0]), np.array(CASES["flat_wide"][1])
        _, radius, _ = renderer._framing_for_bounds(lo, hi, True, renderer.DEFAULT_RESOLUTION)
        tan_h = _TAN_HALF_VIEW * renderer.DEFAULT_RESOLUTION[0] / renderer.DEFAULT_RESOLUTION[1]
        by_extents = np.hypot(10.0, 4.0) / 2 / tan_h * 1.15
        assert radius == pytest.approx(by_extents)

    def test_a_single_point_keeps_a_positive_radius(self):
        point = np.zeros(3)
        _, radius, elevation = renderer._framing_for_bounds(point, point, True, renderer.DEFAULT_RESOLUTION)
        assert radius > 0 and elevation > 0


MODEL_RGB = (230, 40, 40)
GROUND_RGB = (40, 40, 230)


def _cube_on_plane():
    """The issue's scene: a red 1 m cube on a blue 60 m x 60 m ground plane, parts recorded, the plane
    drawn (as data whose backdrop no loader dropped)."""
    import pyvista as pv

    from preview_pipeline import scene_parts

    parts = []
    for bounds, colour in ((( -0.5, 0.5, 0.0, 1.0, -0.5, 0.5), MODEL_RGB),
                           ((-30.0, 30.0, 0.0, 0.0, -30.0, 30.0), GROUND_RGB)):
        part = pv.Box(bounds=bounds, level=2).triangulate()
        part = pv.PolyData(np.asarray(part.points), np.asarray(part.faces))
        part.point_data["RGB"] = np.tile(np.asarray(colour, np.uint8), (part.n_points, 1))
        parts.append(part)
    merged = parts[0].append_polydata(parts[1])
    return scene_parts.record_parts(merged, [part.n_points for part in parts])


def _model_mask(frame):
    """Pixels that are a shade of the model's red (lighting may darken it, no blue mixed in)."""
    rgb = frame[..., :3].astype(np.float64)
    rgb /= np.linalg.norm(rgb, axis=-1, keepdims=True) + 1e-9
    reference = np.asarray(MODEL_RGB, dtype=np.float64)
    reference /= np.linalg.norm(reference)
    return (frame[..., 3] == 255) & (rgb @ reference >= 0.99)


@pytest.mark.unit
@requires_real("pyvista", "vtk")
class TestRender:
    def test_the_cube_on_a_ground_plane_is_whole_in_every_orbit_frame(self):
        data = _cube_on_plane()
        focal, _, _ = renderer._compute_camera_framing(data, use_full_bounds=True)
        np.testing.assert_allclose(focal, [0.0, 0.5, 0.0], atol=1e-6)  # framed on the cube, not the plane
        frames = renderer.generate_rotating_frames(data, n_frames=12, resolution=(200, 150))
        for index, frame in enumerate(frames):
            mask = _model_mask(frame)
            assert mask.sum() > 0.05 * mask.size, f"frame {index}: the cube covers too little"
            border = np.concatenate([mask[0], mask[-1], mask[:, 0], mask[:, -1]])
            assert not border.any(), f"frame {index}: the cube touches the edge of the frame"
