# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Blender-side render script for the BLENDER branch of the SYSTEM - GenAI Metadata pipeline. It runs inside
# `blender --background -noaudio --python renderScene.py -- <arguments>` and is the only module in this image
# that imports bpy (hence the GPL licence header; the licence text is GPL3-license.txt beside it). It imports
# one model, frames the camera over every mesh object, renders the requested views with Cycles on CPU, and
# writes scene_facts.json beside the renders for handler.py to fold into the analysis manifest. For a USD
# scene it first runs OpenUSD's dependency check on the composed stage (usd_dependency_check), whose
# unresolved paths the handler reports as the scene's missing files.
#
# Exit codes: 0 at least one view rendered; 2 the model could not be imported or carries no faces; 3 every
# requested view failed to render; 4 bad arguments.

import argparse
import json
import math
import os
import sys
import time

import bmesh
import bpy
from mathutils import Vector

SCENE_FACTS_FILENAME = "scene_facts.json"
RENDER_FILE_PREFIX = "render_"
DEFAULT_RESOLUTION_PX = 768
DEFAULT_SAMPLES = 32

EXIT_OK = 0
EXIT_IMPORT_FAILED = 2
EXIT_NO_RENDERS = 3
EXIT_BAD_ARGUMENTS = 4

# Extensions this branch imports: the mesh and usd file classes, lower-case with the dot. `.abc` and `.blend`
# are renderer-capable but not allow-listed (no viewer declares them), so the classifier routes neither here
# today; both stay importable for a direct invocation and for the day a viewer adds the extension. COLLADA
# (`.dae`) is not here: Blender 5.0 removed its importer, and the classifier routes it to the 3D render image.
MESH_EXTENSIONS = (".glb", ".gltf", ".fbx", ".obj", ".abc", ".blend", ".stl", ".ply")
USD_EXTENSIONS = (".usd", ".usda", ".usdc", ".usdz")

# Formats whose declared unit the importer converts into scene metres, so the world-space numbers in the
# scene facts are metres: glTF is metres by specification; the FBX importer applies GlobalSettings
# UnitScaleFactor; the USD importer multiplies by the stage's metersPerUnit (apply_unit_conversion_scale=True).
# OBJ, STL, PLY, Alembic and .blend carry no unit the importer reads, so their numbers stay unlabelled.
METRE_CONVERTED_EXTENSIONS = (".glb", ".gltf", ".fbx") + USD_EXTENSIONS

# Direction from the subject toward the camera in Blender's Z-up world, and whether the view is perspective.
# Insertion order is the RENDER_VIEWS order: the first N entries are rendered, most informative first.
VIEW_DIRECTIONS = {
    "perspective_front": ((1.0, -1.0, 0.75), True),
    "front": ((0.0, -1.0, 0.0), False),
    "right": ((1.0, 0.0, 0.0), False),
    "top": ((0.0, 0.0, 1.0), False),
    "back": ((0.0, 1.0, 0.0), False),
    "left": ((-1.0, 0.0, 0.0), False),
    "bottom": ((0.0, 0.0, -1.0), False),
    "perspective_back": ((-1.0, 1.0, 0.75), True),
}
VIEW_ORDER = tuple(VIEW_DIRECTIONS)

PERSPECTIVE_LENS_MM = 50.0
SENSOR_WIDTH_MM = 36.0
FRAMING_PADDING = 1.15
ORTHO_DISTANCE_FACTOR = 3.0


class SceneImportError(Exception):
    """The model could not be imported into a renderable scene."""


def _import_blend(path):
    # Append every object of the file into the cleared scene. wm.open_mainfile would replace the scene and
    # its render settings; the file's own cameras and lights are culled by remove_cameras_and_lights().
    with bpy.data.libraries.load(path, link=False) as (data_from, data_to):
        data_to.objects = list(data_from.objects)
    for obj in data_to.objects:
        if obj is not None:
            bpy.context.scene.collection.objects.link(obj)


IMPORT_DISPATCH = {
    ".glb": lambda path: bpy.ops.import_scene.gltf(filepath=path),
    ".gltf": lambda path: bpy.ops.import_scene.gltf(filepath=path),
    ".fbx": lambda path: bpy.ops.import_scene.fbx(filepath=path),
    ".obj": lambda path: bpy.ops.wm.obj_import(filepath=path),
    ".abc": lambda path: bpy.ops.wm.alembic_import(filepath=path),
    ".blend": _import_blend,
    ".stl": lambda path: bpy.ops.wm.stl_import(filepath=path),
    ".ply": lambda path: bpy.ops.wm.ply_import(filepath=path),
    ".usd": lambda path: bpy.ops.wm.usd_import(filepath=path),
    ".usda": lambda path: bpy.ops.wm.usd_import(filepath=path),
    ".usdc": lambda path: bpy.ops.wm.usd_import(filepath=path),
    ".usdz": lambda path: bpy.ops.wm.usd_import(filepath=path),
}


def import_model(path):
    """Import `path` with the importer for its extension; raise SceneImportError when there is none."""
    extension = os.path.splitext(path)[1].lower()
    importer = IMPORT_DISPATCH.get(extension)
    if importer is None:
        raise SceneImportError(f"no Blender importer for extension {extension!r}")
    importer(path)


def imported_units(extension):
    """The unit of the scene's world-space numbers after import: "m" when the importer converted the
    format's declared unit into scene metres, None when the format carries none."""
    return "m" if (extension or "").lower() in METRE_CONVERTED_EXTENSIONS else None


# The `--views` value that asks for the scene facts alone: the model is imported and measured, no view is
# rendered. The analysis layer being off is the case; the facts are the attributes either way.
NO_VIEWS = "none"


def select_views(count):
    """The first `count` views of VIEW_ORDER, clamped to 1..len(VIEW_ORDER)."""
    count = max(1, min(int(count), len(VIEW_ORDER)))
    return VIEW_ORDER[:count]


def render_file_name(view):
    return f"{RENDER_FILE_PREFIX}{view}.png"


def normalized(vector):
    length = math.sqrt(sum(component * component for component in vector))
    if length == 0.0:
        raise ValueError("a view direction cannot be the zero vector")
    return tuple(component / length for component in vector)


def combine_bounds(corners):
    """Centre and size of the axis-aligned box enclosing every corner of every object.

    `corners` is an iterable of (x, y, z) tuples: the eight bound_box corners of each mesh object with its
    matrix_world applied. A corner with a NaN or infinite coordinate (a point whose position is not a
    number, D107) is left out, since `min` and `max` would keep a NaN that comes first. Raises ValueError
    when no finite corner is left."""
    corners = [corner for corner in corners if all(math.isfinite(value) for value in corner)]
    if not corners:
        raise ValueError("no corners to frame")
    mins = [min(corner[axis] for corner in corners) for axis in range(3)]
    maxs = [max(corner[axis] for corner in corners) for axis in range(3)]
    center = tuple((mins[axis] + maxs[axis]) / 2.0 for axis in range(3))
    size = tuple(maxs[axis] - mins[axis] for axis in range(3))
    return center, size


# The camera leaves a backdrop out of its framing: a near-flat sheet (smallest extent at most
# BACKDROP_FLAT_RATIO of its largest, middle extent at least BACKDROP_SHEET_RATIO of it), such as a ground or
# environment plane, centred on the other objects (their centre within BACKDROP_CENTRE_SHARE of the sheet's
# extent on its two large axes) and at least BACKDROP_SCALE times the largest extent of those objects
# together. The sheet is still rendered.
# Separate objects spread over a ground (two 10 m models 600 m apart on a 2 km ground) make the objects'
# union large while each object stays small, so against the union alone the ground stays in the framing
# and the objects render as specks. A centred sheet is therefore also a backdrop when its largest extent
# is at least BACKDROP_SCALE times that of the largest object on it and at least BACKDROP_SPREAD_SCALE
# times that of the union: the objects leave most of the sheet empty, while a floor they cover (a room, a
# city tile) stays framed. An object is a group of boxes that touch, within BACKDROP_OBJECT_GAP_SHARE of
# the union's largest extent, so the parts of one model are one object; a scene of more than
# BACKDROP_MAX_OBJECT_BOXES content boxes follows the union test alone.
# The 3D thumbnail's `scene_parts.backdrop_parts` follows the same form of rule (#2896) with its own
# BACKDROP_SCALE of 50 and an enclosure rule, and leaves the sheet out of the render as well.
BACKDROP_FLAT_RATIO = 0.005
BACKDROP_SHEET_RATIO = 0.1
BACKDROP_SCALE = 20.0
BACKDROP_CENTRE_SHARE = 0.25
BACKDROP_SPREAD_SCALE = 2.0
BACKDROP_OBJECT_GAP_SHARE = 0.01
BACKDROP_MAX_OBJECT_BOXES = 4096


def largest_object(boxes, content_largest):
    """The largest extent of an object among the (mins, maxs) `boxes`: a group of boxes that touch, within
    BACKDROP_OBJECT_GAP_SHARE of `content_largest`. None for more than BACKDROP_MAX_OBJECT_BOXES boxes."""
    count = len(boxes)
    if count == 0 or count > BACKDROP_MAX_OBJECT_BOXES:
        return None
    half_gap = BACKDROP_OBJECT_GAP_SHARE * content_largest / 2.0
    lows = [[lo[axis] - half_gap for axis in range(3)] for lo, _hi in boxes]
    highs = [[hi[axis] + half_gap for axis in range(3)] for _lo, hi in boxes]
    parent = list(range(count))

    def root(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    # Boxes sorted by their low x: a box can touch only the boxes after it that start before it ends.
    order = sorted(range(count), key=lambda index: lows[index][0])
    for position, first in enumerate(order):
        for second in order[position + 1:]:
            if lows[second][0] > highs[first][0]:
                break
            if all(lows[first][axis] <= highs[second][axis] and lows[second][axis] <= highs[first][axis]
                   for axis in (1, 2)):
                parent[root(first)] = root(second)
    group_lo, group_hi = {}, {}
    for index, (lo, hi) in enumerate(boxes):
        group = root(index)
        if group not in group_lo:
            group_lo[group], group_hi[group] = list(lo), list(hi)
        else:
            group_lo[group] = [min(group_lo[group][axis], lo[axis]) for axis in range(3)]
            group_hi[group] = [max(group_hi[group][axis], hi[axis]) for axis in range(3)]
    return max(group_hi[group][axis] - group_lo[group][axis] for group in group_lo for axis in range(3))


def backdrop_mask(boxes):
    """One flag per (mins, maxs) box: True for a backdrop (see the rule above BACKDROP_FLAT_RATIO). A box
    of zero size is neither a sheet nor content; a scene with no content box, or no sheet, has no
    backdrop."""
    boxes = [(tuple(lo), tuple(hi)) for lo, hi in boxes]
    mask = [False] * len(boxes)
    if len(boxes) < 2:
        return mask
    shapes = []
    for lo, hi in boxes:
        raw = [hi[axis] - lo[axis] for axis in range(3)]
        order = sorted(range(3), key=lambda axis: raw[axis])
        small, middle, largest = (raw[axis] for axis in order)
        flat = (largest > 0 and small <= BACKDROP_FLAT_RATIO * largest
                and middle >= BACKDROP_SHEET_RATIO * largest)
        shapes.append((raw, order, largest, flat))
    content = [index for index, (_raw, _order, largest, flat) in enumerate(shapes) if not flat and largest > 0]
    if not content or not any(shape[3] for shape in shapes):
        return mask
    content_lo = [min(boxes[index][0][axis] for index in content) for axis in range(3)]
    content_hi = [max(boxes[index][1][axis] for index in content) for axis in range(3)]
    content_largest = max(content_hi[axis] - content_lo[axis] for axis in range(3))
    if content_largest <= 0:
        return mask
    content_centre = [(content_lo[axis] + content_hi[axis]) / 2.0 for axis in range(3)]
    object_largest = None
    for index, (raw, order, largest, flat) in enumerate(shapes):
        if not flat or largest < BACKDROP_SPREAD_SCALE * content_largest:
            continue
        lo, hi = boxes[index]
        centre = [(lo[axis] + hi[axis]) / 2.0 for axis in range(3)]
        if not all(abs(content_centre[axis] - centre[axis]) <= BACKDROP_CENTRE_SHARE * raw[axis]
                   for axis in order[1:]):
            continue
        if largest >= BACKDROP_SCALE * content_largest:
            mask[index] = True
            continue
        # The objects are grouped only when a sheet could pass the spread test, which is rare.
        if object_largest is None:
            object_largest = largest_object([boxes[item] for item in content], content_largest)
            if object_largest is None:
                object_largest = content_largest
        mask[index] = largest >= BACKDROP_SCALE * object_largest
    return mask


def framing_bounds(boxes):
    """Centre and size of the box the camera frames: the union of every (mins, maxs) box that is not a
    backdrop (`backdrop_mask`), or of every box when none is."""
    boxes = [(lo, hi) for lo, hi in boxes
             if all(math.isfinite(value) for value in tuple(lo) + tuple(hi))]
    mask = backdrop_mask(boxes)
    kept = [box for box, backdrop in zip(boxes, mask) if not backdrop] or boxes
    corners = [corner for lo, hi in kept for corner in (tuple(lo), tuple(hi))]
    return combine_bounds(corners)


def camera_placement(center, size, direction, is_perspective,
                     lens_mm=PERSPECTIVE_LENS_MM, sensor_mm=SENSOR_WIDTH_MM, padding=FRAMING_PADDING):
    """Where the camera goes for one view so the whole bounding box is in frame.

    Perspective views fit the bounding SPHERE (radius = half the box diagonal) inside the lens' field of
    view, so a diagonal view cannot clip a corner. Orthographic views sit ORTHO_DISTANCE_FACTOR extents
    away with ortho_scale covering the two axes perpendicular to the dominant view axis."""
    direction = normalized(direction)
    radius = 0.5 * math.sqrt(sum(extent * extent for extent in size))
    if is_perspective:
        half_fov = math.atan(sensor_mm / (2.0 * lens_mm))
        distance = max((radius / math.sin(half_fov)) * padding, 0.01)
        ortho_scale = None
    else:
        distance = max(max(size) * ORTHO_DISTANCE_FACTOR, 0.01)
        dominant = max(range(3), key=lambda axis: abs(direction[axis]))
        visible = max(size[axis] for axis in range(3) if axis != dominant)
        ortho_scale = max(visible * padding, 0.01)
    location = tuple(center[axis] + direction[axis] * distance for axis in range(3))
    return {
        "location": location,
        "distance": distance,
        "ortho_scale": ortho_scale,
        "clip_end": distance + 2.0 * radius + 1.0,
    }


def clear_scene():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for collection in (bpy.data.meshes, bpy.data.materials, bpy.data.cameras, bpy.data.lights, bpy.data.images):
        for datablock in list(collection):
            if datablock.users == 0:
                collection.remove(datablock)


def remove_cameras_and_lights():
    for obj in list(bpy.data.objects):
        if obj.type in ("CAMERA", "LIGHT"):
            bpy.data.objects.remove(obj, do_unlink=True)


def mesh_objects():
    return [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]


def world_corners(objects):
    for obj in objects:
        for corner in obj.bound_box:
            world = obj.matrix_world @ Vector(corner)
            yield (world.x, world.y, world.z)


def world_boxes(objects):
    """The world-space axis-aligned (mins, maxs) box of each object."""
    for obj in objects:
        corners = list(world_corners([obj]))
        yield (tuple(min(corner[axis] for corner in corners) for axis in range(3)),
               tuple(max(corner[axis] for corner in corners) for axis in range(3)))


def ensure_materials(objects):
    """Node materials render; slots without one get a shared neutral grey so unlit files stay visible."""
    default = None
    for obj in objects:
        if any(material is not None for material in obj.data.materials):
            for material in obj.data.materials:
                if material is not None and not material.use_nodes:
                    material.use_nodes = True
            continue
        if default is None:
            default = bpy.data.materials.new(name="GenAiDefaultGrey")
            default.use_nodes = True
            bsdf = default.node_tree.nodes.get("Principled BSDF")
            if bsdf is not None:
                bsdf.inputs["Base Color"].default_value = (0.8, 0.8, 0.8, 1.0)
                bsdf.inputs["Roughness"].default_value = 0.6
        if len(obj.data.materials):
            obj.data.materials[0] = default
        else:
            obj.data.materials.append(default)


def look_at(obj, target):
    direction = Vector(target) - obj.location
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def setup_lighting(center, radius):
    """Three sun lights (key, fill, rim) around the subject and a neutral grey world background."""
    reach = max(radius, 1.0) * 2.0
    for name, offset, energy in (
        ("KeyLight", (1.0, -0.6, 2.0), 4.0),
        ("FillLight", (-1.0, 0.6, 1.0), 2.0),
        ("RimLight", (0.0, 1.0, 1.6), 1.5),
    ):
        light_data = bpy.data.lights.new(name=name, type="SUN")
        light_data.energy = energy
        light_data.angle = 0.2
        light = bpy.data.objects.new(name, light_data)
        light.location = tuple(center[axis] + offset[axis] * reach for axis in range(3))
        bpy.context.scene.collection.objects.link(light)
        look_at(light, center)
    world = bpy.context.scene.world
    if world is None:
        world = bpy.data.worlds.new("GenAiWorld")
        bpy.context.scene.world = world
    world.use_nodes = True
    nodes = world.node_tree.nodes
    nodes.clear()
    background = nodes.new(type="ShaderNodeBackground")
    background.inputs["Color"].default_value = (0.4, 0.4, 0.4, 1.0)
    background.inputs["Strength"].default_value = 1.0
    output = nodes.new(type="ShaderNodeOutputWorld")
    world.node_tree.links.new(background.outputs["Background"], output.inputs["Surface"])


def setup_camera():
    camera_data = bpy.data.cameras.new("GenAiCamera")
    camera = bpy.data.objects.new("GenAiCamera", camera_data)
    bpy.context.scene.collection.objects.link(camera)
    bpy.context.scene.camera = camera
    return camera


def configure_render(resolution_px, samples):
    """Cycles on CPU: the only engine that renders in --background with neither a display nor a GPU."""
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.adaptive_threshold = 0.1
    scene.cycles.use_denoising = True
    scene.cycles.denoiser = "OPENIMAGEDENOISE"
    scene.cycles.max_bounces = 4
    scene.render.use_persistent_data = True
    scene.render.resolution_x = resolution_px
    scene.render.resolution_y = resolution_px
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = False
    scene.render.use_file_extension = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.color_depth = "8"
    scene.render.image_settings.compression = 50
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"


def place_camera(camera, center, size, view):
    direction, is_perspective = VIEW_DIRECTIONS[view]
    placement = camera_placement(center, size, direction, is_perspective)
    camera.location = placement["location"]
    look_at(camera, center)
    camera.data.clip_start = 0.001
    camera.data.clip_end = placement["clip_end"]
    if is_perspective:
        camera.data.type = "PERSP"
        camera.data.lens = PERSPECTIVE_LENS_MM
        camera.data.sensor_width = SENSOR_WIDTH_MM
    else:
        camera.data.type = "ORTHO"
        camera.data.ortho_scale = placement["ortho_scale"]


def render_view(camera, center, size, view, output_dir):
    place_camera(camera, center, size, view)
    bpy.context.view_layer.update()
    target = os.path.join(output_dir, render_file_name(view))
    bpy.context.scene.render.filepath = target
    bpy.ops.render.render(write_still=True)
    if not os.path.isfile(target):
        raise RuntimeError(f"Blender wrote no file for view {view}")
    return target


def mesh_measurements(objects):
    """World-space surface area, closedness and volume over every mesh object, plus the UV / colour-attribute
    flags. Each mesh goes through a bmesh transformed by the object's matrix_world (scale included) before
    measuring; the set is watertight when every edge of every mesh is manifold, and only then is the summed
    volume reported -- an open mesh has no defined volume."""
    surface_area = 0.0
    volume = 0.0
    watertight = bool(objects)
    has_uv = False
    has_vertex_colors = False
    for obj in objects:
        mesh = obj.data
        if len(mesh.uv_layers) > 0:
            has_uv = True
        if len(mesh.color_attributes) > 0:
            has_vertex_colors = True
        bm = bmesh.new()
        try:
            bm.from_mesh(mesh)
            bm.transform(obj.matrix_world)
            surface_area += sum(face.calc_area() for face in bm.faces)
            if any(not edge.is_manifold for edge in bm.edges):
                watertight = False
            volume += bm.calc_volume(signed=False)
        finally:
            bm.free()
    measurements = {
        "surfaceArea": round(surface_area, 6),
        "watertight": watertight,
        "hasUv": has_uv,
        "hasVertexColors": has_vertex_colors,
    }
    if watertight:
        measurements["volume"] = round(volume, 6)
    return measurements


def usd_stage_meters_per_unit(path):
    """(metersPerUnit, authored) of a USD stage through Blender's bundled pxr module -- the composed stage's
    value, which also covers a binary .usdc the handler cannot parse -- or (None, None) when the module is
    absent or the stage does not open. LoadNone keeps payloads unloaded."""
    try:
        from pxr import Usd, UsdGeom
    except ImportError:
        return None, None
    try:
        stage = Usd.Stage.Open(path, Usd.Stage.LoadNone)
    except Exception:
        return None, None
    if stage is None:
        return None, None
    return float(UsdGeom.GetStageMetersPerUnit(stage)), bool(UsdGeom.StageHasAuthoredMetersPerUnit(stage))


# Unresolved paths the USD dependency check keeps in the scene facts; the count covers the rest.
MAX_UNRESOLVED_REPORTED = 200


def usd_dependency_check(path):
    """The composed stage's dependencies through Blender's bundled pxr module: `{layers, assets,
    unresolved, unresolvedCount}`, where `unresolved` lists the asset paths the stage names that resolve
    to no file on disk (the handler maps them to the asset's relative paths). Only the default
    file-system resolver runs: nothing is fetched. None when the module is absent; `{error}` when the
    check itself fails, which never stops the import."""
    try:
        from pxr import Sdf, UsdUtils
    except ImportError:
        return None
    try:
        layers, assets, unresolved = UsdUtils.ComputeAllDependencies(Sdf.AssetPath(path))
    except Exception as error:
        return {"error": f"{type(error).__name__}: {error}"[:500]}
    unresolved = [str(item) for item in unresolved]
    return {"layers": len(layers), "assets": len(assets), "unresolved": unresolved[:MAX_UNRESOLVED_REPORTED],
            "unresolvedCount": len(unresolved)}


def collect_scene_facts(objects, center, size, input_path):
    extension = os.path.splitext(input_path)[1].lower()
    counts = {}
    for obj in bpy.context.scene.objects:
        counts[obj.type] = counts.get(obj.type, 0) + 1
    vertices = faces = triangles = 0
    for obj in objects:
        mesh = obj.data
        vertices += len(mesh.vertices)
        faces += len(mesh.polygons)
        triangles += len(mesh.loop_triangles)
    material_names = sorted({
        slot.material.name for obj in objects for slot in obj.material_slots if slot.material is not None
    })
    images = [
        image for image in bpy.data.images
        if image.type == "IMAGE" and image.name not in ("Render Result", "Viewer Node")
    ]
    facts = {
        "schemaVersion": 1,
        "blenderVersion": bpy.app.version_string,
        "meshObjects": len(objects),
        "objectCounts": counts,
        "vertices": vertices,
        "faces": faces,
        "triangles": triangles,
        "boundsMin": [round(center[axis] - size[axis] / 2.0, 6) for axis in range(3)],
        "boundsMax": [round(center[axis] + size[axis] / 2.0, 6) for axis in range(3)],
        "dimensions": {"width": round(size[0], 6), "height": round(size[1], 6), "depth": round(size[2], 6)},
        "materials": len(material_names),
        "materialNames": material_names[:20],
        "images": len(images),
        "hasArmature": counts.get("ARMATURE", 0) > 0,
        "hasAnimation": len(bpy.data.actions) > 0,
        "upAxis": "Z",
    }
    facts.update(mesh_measurements(objects))
    units = imported_units(extension)
    if units:
        facts["units"] = units
    if extension in USD_EXTENSIONS:
        meters_per_unit, authored = usd_stage_meters_per_unit(input_path)
        if meters_per_unit is not None:
            facts["metersPerUnit"] = meters_per_unit
            facts["metersPerUnitAuthored"] = authored
    return facts


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="renderScene.py")
    parser.add_argument("--input", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--views", default=",".join(VIEW_ORDER))
    parser.add_argument("--resolution", type=int, default=DEFAULT_RESOLUTION_PX)
    parser.add_argument("--samples", type=int, default=DEFAULT_SAMPLES)
    return parser.parse_args(argv)


def script_arguments():
    if "--" in sys.argv:
        return sys.argv[sys.argv.index("--") + 1:]
    return []


def write_facts(output_dir, facts):
    with open(os.path.join(output_dir, SCENE_FACTS_FILENAME), "w", encoding="utf-8") as handle:
        json.dump(facts, handle)


def main():
    try:
        args = parse_args(script_arguments())
    except SystemExit:
        return EXIT_BAD_ARGUMENTS
    os.makedirs(args.output_dir, exist_ok=True)
    facts_only = args.views.strip().lower() == NO_VIEWS
    views = [] if facts_only else [view for view in args.views.split(",") if view]
    unknown = [view for view in views if view not in VIEW_DIRECTIONS]
    if unknown or (not views and not facts_only):
        write_facts(args.output_dir, {"schemaVersion": 1, "error": f"unknown views: {unknown or 'none requested'}"})
        return EXIT_BAD_ARGUMENTS

    started = time.monotonic()
    # The composed stage's unresolved paths are the authoritative missing list for a USD scene, so the
    # check runs before the import and is reported whether or not the import succeeds.
    usd_dependencies = None
    if os.path.splitext(args.input)[1].lower() in USD_EXTENSIONS:
        usd_dependencies = usd_dependency_check(args.input)
    clear_scene()
    try:
        import_model(args.input)
        remove_cameras_and_lights()
        bpy.context.view_layer.update()
        objects = mesh_objects()
        if not objects:
            raise SceneImportError("the file imported no mesh objects")
        if sum(len(obj.data.polygons) for obj in objects) == 0:
            raise SceneImportError("the imported mesh objects carry no faces")
        center, size = combine_bounds(world_corners(objects))
        # The camera and the lights frame the scene without a ground or environment plane far larger
        # than the model; the facts keep the whole scene's bounds.
        frame_center, frame_size = framing_bounds(world_boxes(objects))
        if (frame_center, frame_size) != (center, size):
            print(f"renderScene: camera framing leaves out a backdrop; framed size {frame_size}, scene "
                  f"size {size}", file=sys.stderr)
    except Exception as error:  # any loader failure is an import failure for this branch
        failure = {
            "schemaVersion": 1,
            "blenderVersion": bpy.app.version_string,
            "error": f"{type(error).__name__}: {error}",
        }
        if usd_dependencies is not None:
            failure["usdDependencies"] = usd_dependencies
        write_facts(args.output_dir, failure)
        print(f"renderScene: import failed: {type(error).__name__}: {error}", file=sys.stderr)
        return EXIT_IMPORT_FAILED

    facts = collect_scene_facts(objects, center, size, args.input)
    if usd_dependencies is not None:
        facts["usdDependencies"] = usd_dependencies
    facts["importSeconds"] = round(time.monotonic() - started, 3)
    if facts_only:
        facts["renderedViews"] = []
        facts["failedViews"] = {}
        facts["renderSeconds"] = round(time.monotonic() - started, 3)
        facts["factsOnly"] = True
        write_facts(args.output_dir, facts)
        return EXIT_OK
    ensure_materials(objects)
    configure_render(args.resolution, args.samples)
    setup_lighting(frame_center, 0.5 * math.sqrt(sum(extent * extent for extent in frame_size)))
    camera = setup_camera()

    rendered, failed = [], {}
    for view in views:
        try:
            render_view(camera, frame_center, frame_size, view, args.output_dir)
            rendered.append(view)
        except Exception as error:
            failed[view] = f"{type(error).__name__}: {error}"
            print(f"renderScene: view {view} failed: {failed[view]}", file=sys.stderr)
    facts["renderedViews"] = rendered
    facts["failedViews"] = failed
    facts["renderSeconds"] = round(time.monotonic() - started, 3)
    write_facts(args.output_dir, facts)
    return EXIT_OK if rendered else EXIT_NO_RENDERS


if __name__ == "__main__":
    sys.exit(main())
