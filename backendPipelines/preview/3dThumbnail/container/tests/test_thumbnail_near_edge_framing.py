#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The orbit camera keeps the whole framed box inside the frame at every angle (#1447).

The camera distance came from the box's half extents at the focal point. The camera looks down at the
orbit's elevation, so it also sees the box's top, and the corners nearest to it project larger than
the extents at the focal point. A 1 m cube on a 60 m ground plane, whose ground the framing leaves
out, ran off the bottom of every orbit frame. The framing now keeps every corner of the box inside the
frame, with the same margin as before, at every orbit angle.

The tests give `_compute_camera_framing` a data object with a `points` array (all it reads, so no
VTK is needed), place the camera as the renderer does and project the eight corners.
"""

from types import SimpleNamespace

import numpy as np
import pytest

from preview_pipeline import renderer

# VTK's default view angle: 30 degrees from the bottom to the top of the frame.
_TAN_HALF_VIEW = np.tan(np.radians(15.0))

# Every angle the renderer places the camera at: the orbit frames and the still frame (45 degrees).
ANGLES = [i * 360.0 / renderer.DEFAULT_N_FRAMES for i in range(renderer.DEFAULT_N_FRAMES)] + [45.0]

RESOLUTIONS = [renderer.DEFAULT_RESOLUTION, (600, 800), (200, 150)]

# (lo, hi) of each framed box.
CUBE = ((-0.5, 0.0, -0.5), (0.5, 1.0, 0.5))  # the issue's 1 m cube; its 60 m ground is left out
CASES = {
    "cube_1m": CUBE,
    "flat_wide": ((-5.0, 0.0, -2.0), (5.0, 0.1, 2.0)),
    "tall_thin": ((-0.1, 0.0, -0.1), (0.1, 3.0, 0.1)),
    "off_centre": ((10.0, 5.0, -20.0), (11.5, 6.0, -19.0)),
    "furniture": ((-4.0, 0.0, -3.0), (4.0, 2.5, 3.0)),
    "flat_square_sheet": ((-1.0, 0.0, -1.0), (1.0, 0.0, 1.0)),
    "vertical_sheet": ((-1.0, 0.0, 0.0), (1.0, 2.0, 0.0)),
}


def _corners(lo, hi):
    return np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])],
                    dtype=float)


def _data(lo, hi):
    """Data whose points fill the box: each corner many times, so that the 2nd and 98th percentiles
    (the framing's bounds when it is not given the full bounds) are the box itself."""
    return SimpleNamespace(points=np.repeat(_corners(lo, hi), 100, axis=0))


def _framing(lo, hi, use_full_bounds, resolution):
    return renderer._compute_camera_framing(_data(lo, hi), use_full_bounds=use_full_bounds,
                                            resolution=resolution)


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
    focal, radius, elevation = _framing(lo, hi, use_full_bounds, resolution)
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
        _, radius, elevation = _framing(lo, hi, True, renderer.DEFAULT_RESOLUTION)
        focal, moved_radius, moved_elevation = _framing(lo + offset, hi + offset, True,
                                                        renderer.DEFAULT_RESOLUTION)
        np.testing.assert_allclose(focal, (lo + hi) / 2 + offset)
        assert moved_radius == pytest.approx(radius) and moved_elevation == pytest.approx(elevation)

    def test_a_model_is_never_framed_closer_than_by_its_extents(self):
        """The extent-based distance is the lower bound: a flat wide model whose corners fit at that
        distance keeps it."""
        lo, hi = CASES["flat_wide"]
        _, radius, _ = _framing(lo, hi, True, renderer.DEFAULT_RESOLUTION)
        tan_h = _TAN_HALF_VIEW * renderer.DEFAULT_RESOLUTION[0] / renderer.DEFAULT_RESOLUTION[1]
        by_extents = np.hypot(10.0, 4.0) / 2 / tan_h * 1.15
        assert radius == pytest.approx(by_extents)

    def test_a_single_point_keeps_a_positive_radius(self):
        point = np.zeros(3)
        _, radius, elevation = _framing(point, point, True, renderer.DEFAULT_RESOLUTION)
        assert radius > 0 and elevation > 0
