#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The sheets of a room or environment box around a model are a backdrop (#1427).

The OpenUSD StandardShaderBall sample stands its shader ball (about 6 x 8 units) in a 100 x 76 x 100 box
of five wall and ceiling sheets and a ground sheet. Each sheet is about twelve times the model, under
BACKDROP_SCALE, so every one was kept and the preview showed the outside of the box. The bounds below are
the sample's own."""

import pytest

from preview_pipeline import scene_parts


def _box(lo, hi):
    return list(lo) + list(hi)


# The shader ball's three parts (core, base, sss bars), from the sample's shaderball layer
BALL = [
    _box((-2.7, 1.7, -2.7), (2.7, 7.1, 2.7)),
    _box((-3.1, 0.0, -3.1), (3.1, 1.1, 3.1)),
    _box((-0.5, 5.1, -0.5), (3.7, 8.1, 3.6)),
]
# The environment layer: a ground and the box's sheets, shifted by (3.25, 0, 0.3)
SHIFT_X, SHIFT_Z = 3.25, 0.3
GROUND = _box((-50 + SHIFT_X, 0, -50 + SHIFT_Z), (50 + SHIFT_X, 0, 50 + SHIFT_Z))
BACK = _box((-50 + SHIFT_X, 0, 50 + SHIFT_Z), (50 + SHIFT_X, 75.9, 50 + SHIFT_Z))
FRONT = _box((-50 + SHIFT_X, 0, -50 + SHIFT_Z), (50 + SHIFT_X, 75.9, -50 + SHIFT_Z))
RIGHT = _box((50 + SHIFT_X, 0, -50 + SHIFT_Z), (50 + SHIFT_X, 75.9, 50 + SHIFT_Z))
LEFT = _box((-50 + SHIFT_X, 0, -50 + SHIFT_Z), (-50 + SHIFT_X, 75.9, 50 + SHIFT_Z))
TOP = _box((-50 + SHIFT_X, 75.9, -50 + SHIFT_Z), (50 + SHIFT_X, 75.9, 50 + SHIFT_Z))
BOX = [GROUND, BACK, RIGHT, TOP, FRONT, LEFT]


@pytest.mark.unit
class TestEnclosure:
    def test_the_environment_box_of_the_shader_ball_sample_is_a_backdrop(self):
        mask = scene_parts.backdrop_parts(BALL + BOX)
        assert mask.tolist() == [False] * 3 + [True] * 6

    def test_the_order_of_the_parts_does_not_matter(self):
        mask = scene_parts.backdrop_parts(BOX[:3] + BALL + BOX[3:])
        assert mask.tolist() == [True] * 3 + [False] * 3 + [True] * 3

    def test_the_box_does_not_change_the_framing_of_the_model_alone(self):
        keep = scene_parts.backdrop_keep_bounds(BALL + BOX, [10] * 9, max_parts=100)
        assert keep.tolist() == [True] * 3 + [False] * 6

    def test_a_floor_and_one_wall_are_kept(self):
        """Two sheets are no enclosure: a model beside a wall, on its floor."""
        assert not scene_parts.backdrop_parts(BALL + [GROUND, BACK]).any()

    def test_a_floor_and_two_walls_of_one_orientation_are_kept(self):
        """Three sheets in two orientations are enough; two walls facing each other and no floor are not."""
        assert not scene_parts.backdrop_parts(BALL + [BACK, FRONT]).any()
        assert not scene_parts.backdrop_parts(BALL + [BACK, FRONT, BACK]).any()

    def test_a_room_whose_furniture_spans_it_is_kept(self):
        """Furniture across a 10 m room is not a model inside a box four times its size."""
        furniture = [_box((-4.0, 0.0, -3.0), (0.0, 2.0, 3.0)), _box((0.5, 0.0, -3.0), (4.0, 2.0, 3.0))]
        room = [_box((-5, 0, -4), (5, 0, 4)), _box((-5, 0, 4), (5, 3, 4)), _box((-5, 0, -4), (-5, 3, 4))]
        assert not scene_parts.backdrop_parts(furniture + room).any()

    def test_sheets_that_do_not_hold_the_model_in_their_footprint_are_kept(self):
        off = [_box((x + 80, y, z + 80), (x2 + 80, y2, z2 + 80)) for x, y, z, x2, y2, z2 in BOX]
        assert not scene_parts.backdrop_parts(BALL + off).any()

    def test_a_platform_the_model_stands_on_is_kept_inside_the_box(self):
        platform = _box((-9.0, 0.0, -9.0), (9.0, 0.1, 9.0))
        mask = scene_parts.backdrop_parts(BALL + [platform] + BOX)
        assert mask.tolist() == [False] * 4 + [True] * 6

    def test_the_existing_rule_for_one_far_larger_sheet_still_holds(self):
        big_ground = _box((-500, 0, -500), (500, 0, 500))
        assert scene_parts.backdrop_parts(BALL + [big_ground]).tolist() == [False, False, False, True]
