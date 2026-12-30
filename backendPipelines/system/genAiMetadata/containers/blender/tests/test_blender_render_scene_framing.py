# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The camera framing and view table of `renderScene.py`.

The framing helpers are pure functions over tuples and `math` -- no `bpy`, no `mathutils` -- precisely
so they can be executed here (through `ast`, because the module imports `bpy` at the top). What they pin:
eight views (six orthographic + two perspective) in a fixed order, deterministic file names per view, and
a frame computed over the union of EVERY object's bounds. The legacy script framed only the last selected
mesh and scaled by its Y extent, so a multi-part model showed one part and a flat model divided by zero.
"""

import math

import pytest

from test_blender_render_scene_dispatch import exec_named_nodes

_FRAMING_NAMES = [
    "RENDER_FILE_PREFIX", "PERSPECTIVE_LENS_MM", "SENSOR_WIDTH_MM", "FRAMING_PADDING",
    "ORTHO_DISTANCE_FACTOR", "VIEW_DIRECTIONS", "VIEW_ORDER", "select_views", "render_file_name",
    "normalized", "combine_bounds", "camera_placement", "BACKDROP_FLAT_RATIO", "BACKDROP_SHEET_RATIO",
    "BACKDROP_SCALE", "BACKDROP_CENTRE_SHARE", "BACKDROP_SPREAD_SCALE", "BACKDROP_OBJECT_GAP_SHARE",
    "BACKDROP_MAX_OBJECT_BOXES", "largest_object", "backdrop_mask", "framing_bounds",
]


@pytest.fixture
def scene():
    return exec_named_nodes(_FRAMING_NAMES, {"math": math})


def _cube_corners(center, half=0.5):
    cx, cy, cz = center
    return [(cx + sx * half, cy + sy * half, cz + sz * half) for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]


@pytest.mark.unit
def test_eight_views_six_orthographic_two_perspective(scene):
    views = scene["VIEW_DIRECTIONS"]
    assert len(views) == 8
    perspective = [name for name, (_direction, is_persp) in views.items() if is_persp]
    assert sorted(perspective) == ["perspective_back", "perspective_front"]
    assert scene["VIEW_ORDER"] == tuple(views)
    assert scene["VIEW_ORDER"][0] == "perspective_front", "RENDER_VIEWS=1 must yield the most informative view"
    assert len(set(scene["VIEW_ORDER"])) == 8


@pytest.mark.unit
def test_orthographic_directions_are_the_six_axis_views(scene):
    views = scene["VIEW_DIRECTIONS"]
    assert views["front"][0] == (0.0, -1.0, 0.0)
    assert views["back"][0] == (0.0, 1.0, 0.0)
    assert views["right"][0] == (1.0, 0.0, 0.0)
    assert views["left"][0] == (-1.0, 0.0, 0.0)
    assert views["top"][0] == (0.0, 0.0, 1.0)
    assert views["bottom"][0] == (0.0, 0.0, -1.0)


@pytest.mark.unit
def test_select_views_takes_the_first_n_in_order_and_clamps(scene):
    order = scene["VIEW_ORDER"]
    assert scene["select_views"](8) == order
    assert scene["select_views"](2) == order[:2]
    assert scene["select_views"](0) == order[:1]
    assert scene["select_views"](-5) == order[:1]
    assert scene["select_views"](99) == order
    assert scene["select_views"]("3") == order[:3]


@pytest.mark.unit
def test_render_file_names_are_deterministic_per_view(scene):
    assert scene["RENDER_FILE_PREFIX"] == "render_"
    assert scene["render_file_name"]("perspective_front") == "render_perspective_front.png"
    names = [scene["render_file_name"](v) for v in scene["VIEW_ORDER"]]
    assert len(set(names)) == 8


@pytest.mark.unit
def test_bounds_are_the_union_over_all_objects_not_the_last_one(scene):
    corners = _cube_corners((0.0, 0.0, 0.0)) + _cube_corners((5.0, 0.0, 0.0))
    center, size = scene["combine_bounds"](corners)
    assert center == (2.5, 0.0, 0.0)
    assert size == (6.0, 1.0, 1.0)
    last_only_center, _ = scene["combine_bounds"](_cube_corners((5.0, 0.0, 0.0)))
    assert last_only_center == (5.0, 0.0, 0.0), "control: the last object alone frames differently"


@pytest.mark.unit
def test_bounds_with_no_corners_raise(scene):
    with pytest.raises(ValueError):
        scene["combine_bounds"]([])


@pytest.mark.unit
def test_orthographic_placement_covers_the_two_visible_axes(scene):
    center, size = (1.0, 2.0, 3.0), (2.0, 1.0, 3.0)
    placement = scene["camera_placement"](center, size, (0.0, -1.0, 0.0), False)
    # Looking along Y: the visible extents are X (2) and Z (3); the larger one, padded, is the ortho scale.
    assert placement["ortho_scale"] == pytest.approx(3.0 * scene["FRAMING_PADDING"])
    assert placement["distance"] == pytest.approx(3.0 * scene["ORTHO_DISTANCE_FACTOR"])
    assert placement["location"] == pytest.approx((1.0, 2.0 - placement["distance"], 3.0))
    assert placement["clip_end"] > placement["distance"] + math.sqrt(2.0 ** 2 + 1.0 + 3.0 ** 2)


@pytest.mark.unit
def test_perspective_placement_fits_the_bounding_sphere(scene):
    center, size = (0.0, 0.0, 0.0), (2.0, 2.0, 2.0)
    direction = (1.0, -1.0, 0.75)
    placement = scene["camera_placement"](center, size, direction, True)
    radius = 0.5 * math.sqrt(12.0)
    half_fov = math.atan(scene["SENSOR_WIDTH_MM"] / (2.0 * scene["PERSPECTIVE_LENS_MM"]))
    assert placement["ortho_scale"] is None
    # The sphere of radius r sits inside the cone when distance * sin(half_fov) >= r (times the padding).
    assert placement["distance"] * math.sin(half_fov) == pytest.approx(radius * scene["FRAMING_PADDING"])
    unit = scene["normalized"](direction)
    assert placement["location"] == pytest.approx(tuple(unit[i] * placement["distance"] for i in range(3)))
    assert placement["clip_end"] > placement["distance"] + 2.0 * radius


@pytest.mark.unit
def test_flat_and_tiny_objects_still_get_a_positive_frame(scene):
    flat = scene["camera_placement"]((0.0, 0.0, 0.0), (2.0, 2.0, 0.0), (0.0, 0.0, 1.0), False)
    assert flat["ortho_scale"] > 0 and flat["distance"] > 0
    point = scene["camera_placement"]((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (1.0, -1.0, 0.75), True)
    assert point["distance"] > 0 and point["clip_end"] > point["distance"]
    with pytest.raises(ValueError):
        scene["normalized"]((0.0, 0.0, 0.0))


def _box(center, size):
    return (tuple(c - s / 2.0 for c, s in zip(center, size)), tuple(c + s / 2.0 for c, s in zip(center, size)))


@pytest.mark.unit
def test_a_large_ground_plane_under_the_model_is_left_out_of_the_framing(scene):
    """A robot (1 m) on a 100 m ground plane of zero thickness: the camera frames the robot."""
    robot = _box((0.0, 0.0, 0.5), (1.0, 0.6, 1.0))
    ground = _box((0.0, 0.0, 0.0), (100.0, 100.0, 0.0))
    center, size = scene["framing_bounds"]([robot, ground])
    assert size == pytest.approx((1.0, 0.6, 1.0)) and center == pytest.approx((0.0, 0.0, 0.5))
    assert scene["backdrop_mask"]([robot, ground]) == [False, True]


@pytest.mark.unit
@pytest.mark.parametrize("sheet", [
    _box((40.0, 40.0, 0.0), (100.0, 100.0, 0.0)),   # not centred on the model
    _box((0.0, 0.0, 0.0), (10.0, 10.0, 0.0)),       # not 20x the model
    _box((0.0, 0.0, 0.0), (100.0, 100.0, 5.0)),     # not near-flat
])
def test_a_sheet_that_is_not_a_backdrop_stays_in_the_framing(scene, sheet):
    robot = _box((0.0, 0.0, 0.5), (1.0, 0.6, 1.0))
    assert scene["backdrop_mask"]([robot, sheet]) == [False, False]
    center, size = scene["framing_bounds"]([robot, sheet])
    assert (center, size) == scene["combine_bounds"]([corner for box in (robot, sheet) for corner in box])


@pytest.mark.unit
def test_a_scene_of_sheets_only_or_one_object_frames_everything(scene):
    floor = _box((0.0, 0.0, 0.0), (100.0, 100.0, 0.0))
    sign = _box((0.0, 0.0, 1.0), (2.0, 1.0, 0.0))
    assert scene["backdrop_mask"]([floor, sign]) == [False, False]
    assert scene["backdrop_mask"]([floor]) == [False]


# A 10 m cube model, and a ground sheet of zero thickness.
def _model(x, y):
    return _box((x, y, 5.0), (10.0, 10.0, 10.0))


def _ground(side):
    return _box((0.0, 0.0, 0.0), (side, side, 0.0))


@pytest.mark.unit
@pytest.mark.parametrize("models, framed", [
    # The #1637 scene: two models 600 m apart on a 2 km ground.
    ([_model(-300.0, 0.0), _model(300.0, 0.0)], (610.0, 10.0, 10.0)),
    # Four models on the corners of a 600 m square.
    ([_model(x, y) for x in (-300.0, 300.0) for y in (-300.0, 300.0)], (610.0, 610.0, 10.0)),
])
def test_a_large_ground_under_spread_models_is_left_out_of_the_framing(scene, models, framed):
    """The models' union (610 m) leaves the 2 km ground under 20x it, but each model is 10 m and leaves
    the ground mostly empty: the camera frames the models, not the ground."""
    boxes = models + [_ground(2000.0)]
    assert scene["backdrop_mask"](boxes) == [False] * len(models) + [True]
    _center, size = scene["framing_bounds"](boxes)
    assert size == pytest.approx(framed)


@pytest.mark.unit
def test_a_floor_the_models_cover_stays_in_the_framing(scene):
    """Models at the corners of a 90 m square on a 100 m floor: the floor is under twice their union, so
    it is framed with them (a room, a city tile)."""
    models = [_model(x, y) for x in (-40.0, 40.0) for y in (-40.0, 40.0)]
    floor = _ground(100.0)
    assert scene["backdrop_mask"](models + [floor]) == [False] * 4 + [False]


@pytest.mark.unit
def test_the_parts_of_one_model_are_one_object(scene):
    """A 10 m model made of ten touching 1 m parts on a 150 m ground: the ground is 150 times each part
    but 15 times the model, under BACKDROP_SCALE, so it stays framed as before."""
    parts = [_box((i + 0.5, 0.0, 0.5), (1.0, 1.0, 1.0)) for i in range(-5, 5)]
    ground = _ground(150.0)
    assert scene["largest_object"](parts, 10.0) == pytest.approx(10.0)
    assert scene["backdrop_mask"](parts + [ground]) == [False] * 11


@pytest.mark.unit
def test_largest_object_groups_boxes_within_the_gap_and_bounds_its_work(scene):
    near = [_box((0.0, 0.0, 0.0), (1.0, 1.0, 1.0)), _box((1.05, 0.0, 0.0), (1.0, 1.0, 1.0))]
    # A gap of 0.05 m is within 1% of a 10 m scene, so the two boxes are one 2.05 m object.
    assert scene["largest_object"](near, 10.0) == pytest.approx(2.05)
    # Within 1% of a 1 m scene it is not: two 1 m objects.
    assert scene["largest_object"](near, 1.0) == pytest.approx(1.0)
    limit = scene["BACKDROP_MAX_OBJECT_BOXES"]
    many = [_box((3.0 * i, 0.0, 0.0), (1.0, 1.0, 1.0)) for i in range(limit + 1)]
    assert scene["largest_object"](many, 3.0 * limit) is None
    assert scene["largest_object"]([], 1.0) is None


@pytest.mark.unit
def test_a_scene_of_too_many_boxes_follows_the_union_test_alone(scene):
    """Past BACKDROP_MAX_OBJECT_BOXES content boxes the objects are not grouped, so a ground under twice
    but not 20 times the union stays framed."""
    assert scene["BACKDROP_MAX_OBJECT_BOXES"] < 65 * 64
    # 0.1 m models 1 m apart on a 65 x 64 grid: each one an object of its own (the 0.9 m gaps are over 1%
    # of the 64 m union), so grouped they would leave the 500 m ground out.
    models = [_box((x - 32.0, y - 31.5, 0.05), (0.1, 0.1, 0.1)) for x in range(65) for y in range(64)]
    ground = _ground(500.0)
    assert scene["backdrop_mask"](models + [ground])[-1] is False
    few = models[:: 2]
    assert scene["largest_object"](few, 64.1) == pytest.approx(0.1)
