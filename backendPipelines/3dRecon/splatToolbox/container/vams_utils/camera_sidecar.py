# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Training camera poses for a Splat Toolbox run, written beside its splat outputs as
``<stem>.cameras.json``.

The poses are in the trained model's frame, the frame of ``exports/splat.ply``. ``files`` maps that
frame onto the stored coordinates of each delivered file (``.ply``, ``.sog``, ``.spz``). Each map is
measured by matching the file's gaussians against the model's rather than read from the export
settings: the export chain rotates by multiples of 90 degrees, so the map is a signed axis permutation,
and the search over all 48 of them finds it whatever rotation settings the run used. ``initialView``
names the camera a viewer opens on and the point it looks at: the training image in which COLMAP
triangulated the most points, weighted by how far away they are, so a blurred frame or one facing a
nearby blank wall is not chosen. ``nearPlane`` is the near plane the model was trained with; a viewer
that draws closer than it shows floaters training never saw from the camera they sit in front of.

Best-effort: a missing input or a map that does not fit yields no file (or no entry for that format)."""

import glob
import gzip
import itertools
import json
import math
import os
import struct

import numpy as np

SIDECAR_SUFFIX = ".cameras.json"
SIDECAR_SCHEMA = "vams.splat.cameras"
SIDECAR_VERSION = 1

# Local export intermediates whose stored coordinates are those of the uploaded file of each extension:
# `main.py` uploads orig.ply as the .ply, builds the .sog from sog.ply without moving any gaussian, and
# uploads spz.spz as the .spz.
EXPORT_SOURCES = {".ply": "orig.ply", ".sog": "sog.ply", ".spz": "spz.spz"}
MODEL_PLY = "splat.ply"
# nerfstudio writes the transform from the reconstruction to the model frame beside each training
# run's config.yml, under the trainer's outputs/ directory in the code path.
DATAPARSER_TRANSFORMS = "dataparser_transforms.json"
# The applied_transform nerfstudio assumes for a transforms.json without one beside a COLMAP model.
LEGACY_COLMAP_APPLIED_TRANSFORM = [[0, 1, 0, 0], [1, 0, 0, 0], [0, 0, -1, 0]]

# Gaussians compared per candidate map.
MATCH_SAMPLE = 5000
# The near plane splatfacto rasterizes with (nerfstudio/models/splatfacto.py), in model units.
SPLATFACTO_NEAR_PLANE = 0.01
# The COLMAP model, relative to the dataset path.
COLMAP_MODEL = os.path.join("colmap", "sparse", "0")
# A map fits when the median distance from a file gaussian to the nearest model gaussian is within this
# fraction of the scene extent, and is at most this fraction of the next-best map's.
MATCH_TOLERANCE = 1e-3
MATCH_MARGIN = 0.25

_PLY_TYPES = {
    "char": "i1", "int8": "i1", "uchar": "u1", "uint8": "u1",
    "short": "i2", "int16": "i2", "ushort": "u2", "uint16": "u2",
    "int": "i4", "int32": "i4", "uint": "u4", "uint32": "u4",
    "float": "f4", "float32": "f4", "double": "f8", "float64": "f8",
}
_SPZ_MAGIC = 0x5053474E


def read_ply_positions(path):
    """The ``x``, ``y``, ``z`` columns of a binary little-endian PLY's vertex element, as float64."""
    with open(path, "rb") as handle:
        header = []
        while True:
            line = handle.readline()
            if not line:
                raise ValueError("PLY header has no end_header line")
            text = line.decode("ascii", "replace").strip()
            header.append(text)
            if text == "end_header":
                break
        if "format binary_little_endian 1.0" not in header:
            raise ValueError("only binary little-endian PLY files are supported")
        count, fields, in_vertex = 0, [], False
        for text in header:
            parts = text.split()
            if parts[:1] == ["element"]:
                in_vertex = parts[1] == "vertex"
                if in_vertex:
                    count = int(parts[2])
            elif parts[:1] == ["property"] and in_vertex:
                if parts[1] == "list":
                    raise ValueError("list properties on the vertex element are not supported")
                fields.append((parts[2], "<" + _PLY_TYPES[parts[1]]))
        data = np.frombuffer(handle.read(count * np.dtype(fields).itemsize), dtype=np.dtype(fields),
                             count=count)
    return np.stack([data["x"], data["y"], data["z"]], axis=1).astype(np.float64)


def read_spz_positions(path):
    """The gaussian centres of an SPZ file, as stored (before any viewer's axis convention)."""
    with gzip.open(path, "rb") as handle:
        raw = handle.read()
    magic, version, count, _sh_degree, fractional_bits, _flags, _reserved = struct.unpack_from(
        "<IIIBBBB", raw, 0)
    if magic != _SPZ_MAGIC:
        raise ValueError("not an SPZ file")
    if version == 1:
        return np.frombuffer(raw, dtype="<f2", count=count * 3, offset=16).astype(
            np.float64).reshape(count, 3)
    packed = np.frombuffer(raw, dtype=np.uint8, count=count * 9, offset=16).reshape(
        count, 3, 3).astype(np.int32)
    values = packed[..., 0] | (packed[..., 1] << 8) | (packed[..., 2] << 16)
    values = np.where(values & 0x800000, values - 0x1000000, values)
    return values.astype(np.float64) / float(1 << fractional_bits)


def read_positions(path):
    """Gaussian centres of a PLY or SPZ file, chosen by extension."""
    if path.lower().endswith(".spz"):
        return read_spz_positions(path)
    return read_ply_positions(path)


def read_colmap_points(path):
    """``(ids, xyz)`` of a COLMAP ``points3D.bin``, ids ascending."""
    with open(path, "rb") as handle:
        data = handle.read()
    (count,) = struct.unpack_from("<Q", data, 0)
    ids, xyz, offset = np.empty(count, np.int64), np.empty((count, 3)), 8
    for index in range(count):
        point_id, x, y, z = struct.unpack_from("<Q3d", data, offset)
        (track_length,) = struct.unpack_from("<Q", data, offset + 43)  # after rgb (3B) and error (8B)
        ids[index], xyz[index] = point_id, (x, y, z)
        offset += 51 + 8 * track_length
    order = np.argsort(ids)
    return ids[order], xyz[order]


def read_colmap_images(path):
    """``[(name, rotation, translation, observed point ids)]`` of a COLMAP ``images.bin``; the pose maps
    world to camera, whose +Z looks forward."""
    with open(path, "rb") as handle:
        data = handle.read()
    (count,) = struct.unpack_from("<Q", data, 0)
    images, offset = [], 8
    for _ in range(count):
        _image_id, qw, qx, qy, qz, tx, ty, tz, _camera_id = struct.unpack_from("<i7di", data, offset)
        offset += 64
        end = data.index(b"\x00", offset)
        name = data[offset:end].decode("utf-8", "replace")
        offset = end + 1
        (observations,) = struct.unpack_from("<Q", data, offset)
        offset += 8
        point_ids = np.frombuffer(data, dtype="<i8", count=observations * 3, offset=offset)[2::3]
        offset += 24 * observations
        rotation = np.array([
            [1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - qw * qz), 2 * (qz * qx + qw * qy)],
            [2 * (qx * qy + qw * qz), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - qw * qx)],
            [2 * (qz * qx - qw * qy), 2 * (qy * qz + qw * qx), 1 - 2 * (qx * qx + qy * qy)]])
        images.append((name, rotation, np.array([tx, ty, tz]), point_ids[point_ids >= 0]))
    return images


def colmap_view_scores(model_dir):
    """``{image name: (points seen, their median depth)}`` from a COLMAP model, depth in its units."""
    ids, xyz = read_colmap_points(os.path.join(model_dir, "points3D.bin"))
    scores = {}
    for name, rotation, translation, point_ids in read_colmap_images(os.path.join(model_dir, "images.bin")):
        rows = np.searchsorted(ids, point_ids)
        rows = rows[(rows < len(ids)) & (ids[np.minimum(rows, len(ids) - 1)] == point_ids)]
        depth = (xyz[rows] @ rotation.T + translation)[:, 2]
        depth = depth[depth > 0]
        scores[os.path.basename(name)] = (len(depth), float(np.median(depth)) if len(depth) else 0.0)
    return scores


def dataparser_matrix(document):
    """The 4x4 map, scale folded in, from nerfstudio's ``dataparser_transforms.json`` document:
    ``model = scale * (transform @ world)``."""
    matrix = np.eye(4)
    matrix[:3, :] = float(document["scale"]) * np.array(document["transform"], dtype=np.float64)[:3]
    return matrix


def find_dataparser_transforms(code_path):
    """The newest ``dataparser_transforms.json`` under ``<code_path>/outputs``, or ``None``: a resumed
    training run writes a second one, and the export reads the last."""
    found = glob.glob(os.path.join(code_path, "outputs", "**", DATAPARSER_TRANSFORMS), recursive=True)
    return max(found, key=os.path.getmtime) if found else None


def _signed_permutations():
    for order in itertools.permutations(range(3)):
        for signs in itertools.product((1.0, -1.0), repeat=3):
            matrix = np.zeros((3, 3))
            for row, (column, sign) in enumerate(zip(order, signs)):
                matrix[row, column] = sign
            yield matrix


def scene_extent(points):
    """Diagonal of the box holding the central 98% of the points along each axis."""
    low, high = np.percentile(points, [1, 99], axis=0)
    return float(np.linalg.norm(high - low))


def signed_axis_map(model_points, file_points, sample=MATCH_SAMPLE, seed=0):
    """The signed axis permutation ``M`` with ``file = M @ model``, or ``None`` when none fits.

    Distances run from file gaussians to model gaussians, so a file that keeps only part of the model
    (an output crop) still matches. The file's order need not follow the model's."""
    from scipy.spatial import cKDTree

    if len(model_points) == 0 or len(file_points) == 0:
        return None
    rng = np.random.default_rng(seed)
    if len(file_points) > sample:
        file_points = file_points[rng.choice(len(file_points), sample, replace=False)]
    tree = cKDTree(model_points)
    scored = []
    for matrix in _signed_permutations():
        distances, _ = tree.query(file_points @ matrix, k=1)  # row @ M == (M.T @ p).T, the inverse map
        scored.append((float(np.median(distances)), matrix))
    scored.sort(key=lambda item: item[0])
    (best, matrix), (second, _) = scored[0], scored[1]
    if best > MATCH_TOLERANCE * scene_extent(model_points) or best > MATCH_MARGIN * second:
        return None
    return matrix


def _unit(vector):
    norm = np.linalg.norm(vector)
    return vector / norm if norm > 0 else vector


def training_cameras(transforms, model_matrix):
    """The training cameras in the model frame, from a nerfstudio ``transforms.json``.

    ``model_matrix`` (4x4, scale folded in, see ``dataparser_matrix``) maps the reconstruction's world,
    before the ``applied_transform`` the COLMAP conversion recorded, into the model frame; the frames'
    poses already carry that transform, so it is undone first. Poses use the OpenGL camera axes: ``-Z``
    forward, ``+Y`` up."""
    model = np.array(model_matrix, dtype=np.float64)
    applied = transforms.get("applied_transform")
    if applied is not None:
        applied = np.vstack([np.array(applied, dtype=np.float64)[:3], [0.0, 0.0, 0.0, 1.0]])
        model = model @ np.linalg.inv(applied)
    linear, offset = model[:3, :3], model[:3, 3]
    cameras = []
    for frame in transforms.get("frames", []):
        pose = np.array(frame["transform_matrix"], dtype=np.float64)
        width = float(frame.get("w", transforms.get("w", 0)) or 0)
        height = float(frame.get("h", transforms.get("h", 0)) or 0)
        focal_y = float(frame.get("fl_y", transforms.get("fl_y", 0)) or 0)
        camera = {
            "image": os.path.basename(str(frame.get("file_path", ""))),
            "position": linear @ pose[:3, 3] + offset,
            "forward": _unit(linear @ -pose[:3, 2]),
            "up": _unit(linear @ pose[:3, 1]),
        }
        if height > 0 and focal_y > 0:
            camera["fovY"] = math.degrees(2.0 * math.atan(height / (2.0 * focal_y)))
            if width > 0:
                camera["aspect"] = width / height
        cameras.append(camera)
    return cameras


def pick_initial_view(cameras, view_scores, depth_scale, fallback_distance):
    """``(camera index, target)`` for the viewer to open on.

    The camera is the one whose image has the highest ``points seen x median depth`` in ``view_scores``
    (see ``colmap_view_scores``), and the target lies along its view direction at that median depth,
    converted to model units by ``depth_scale``. Without scores for any camera, the middle camera of
    the capture and a target ``fallback_distance`` ahead of it."""
    best_index, best_score, distance = None, 0.0, fallback_distance
    for index, camera in enumerate(cameras):
        seen, depth = view_scores.get(camera["image"], (0, 0.0))
        if seen * depth > best_score:
            best_index, best_score, distance = index, seen * depth, depth * depth_scale
    if best_index is None:
        best_index = sorted(range(len(cameras)), key=lambda i: cameras[i]["image"])[len(cameras) // 2]
        distance = fallback_distance
    camera = cameras[best_index]
    return best_index, camera["position"] + camera["forward"] * distance


def _rounded(vector, digits=6):
    return [round(float(value), digits) for value in vector]


def build_sidecar(transforms, model_matrix, model_points, file_points, view_scores=None):
    """The sidecar document, or ``None`` when there is no camera or no format whose map fits.

    ``file_points`` maps an extension (``.ply``) to the gaussian centres stored in that file;
    ``view_scores`` are the training images' ``colmap_view_scores``."""
    cameras = training_cameras(transforms, model_matrix)
    if not cameras:
        return None
    files = {}
    for extension, points in sorted(file_points.items()):
        matrix = signed_axis_map(model_points, points)
        if matrix is not None:
            files[extension] = {"matrix": [[int(value) for value in row] for row in matrix]}
    if not files:
        return None
    depth_scale = float(np.linalg.norm(np.array(model_matrix, dtype=np.float64)[:3, 0]))
    index, target = pick_initial_view(cameras, view_scores or {}, depth_scale,
                                      0.25 * scene_extent(model_points))
    up = _unit(np.mean([camera["up"] for camera in cameras], axis=0))
    entries = []
    for camera in cameras:
        entry = {"image": camera["image"], "position": _rounded(camera["position"]),
                 "forward": _rounded(camera["forward"]), "up": _rounded(camera["up"])}
        if "fovY" in camera:
            entry["fovY"] = round(camera["fovY"], 4)
        if "aspect" in camera:
            entry["aspect"] = round(camera["aspect"], 6)
        entries.append(entry)
    return {
        "schema": SIDECAR_SCHEMA,
        "version": SIDECAR_VERSION,
        "frame": "model",
        "up": _rounded(up),
        "nearPlane": SPLATFACTO_NEAR_PLANE,
        "files": files,
        "initialView": {"camera": index, "target": _rounded(target)},
        "cameras": entries,
    }


def sidecar_key(file_key):
    """``a/b/scene.sog`` -> ``a/b/scene.cameras.json``."""
    return os.path.splitext(file_key)[0] + SIDECAR_SUFFIX


def output_stems(keys, prefix):
    """``{stem: {extension, ...}}`` for the splat files directly under ``prefix``."""
    stems = {}
    for key in keys:
        name = key[len(prefix):] if key.startswith(prefix) else None
        if not name or "/" in name:
            continue
        stem, extension = os.path.splitext(name)
        if extension.lower() in EXPORT_SOURCES:
            stems.setdefault(stem, set()).add(extension.lower())
    return stems


def _list_keys(s3_client, bucket, prefix):
    keys, kwargs = [], {"Bucket": bucket, "Prefix": prefix}
    while True:
        response = s3_client.list_objects_v2(**kwargs)
        keys.extend(item["Key"] for item in response.get("Contents", []))
        if "NextContinuationToken" not in response:
            return keys
        kwargs["ContinuationToken"] = response["NextContinuationToken"]


def publish(dataset_path, code_path, bucket, prefix, s3_client, log=print):
    """Write ``<stem>.cameras.json`` beside each splat output under ``s3://bucket/prefix``.

    Returns the keys written. Never raises: the camera file is an aid to viewing, not a run output."""
    try:
        exports = os.path.join(dataset_path, "exports")
        transforms_path = os.path.join(dataset_path, "transforms.json")
        model_path = os.path.join(exports, MODEL_PLY)
        dataparser_path = find_dataparser_transforms(code_path)
        missing = [os.path.basename(path) for path in (transforms_path, model_path)
                   if not os.path.exists(path)]
        if dataparser_path is None:
            missing.append(DATAPARSER_TRANSFORMS)
        if missing:
            log(f"Camera file skipped: missing {', '.join(missing)}")
            return []
        if prefix and not prefix.endswith("/"):
            prefix += "/"
        stems = output_stems(_list_keys(s3_client, bucket, prefix), prefix)
        if not stems:
            log("Camera file skipped: no .ply, .sog or .spz output")
            return []
        with open(transforms_path, "r", encoding="utf-8") as handle:
            transforms = json.load(handle)
        if "applied_scale" in transforms:
            log("Camera file skipped: transforms.json carries an applied_scale")
            return []
        if ("applied_transform" not in transforms
                and os.path.isdir(os.path.join(dataset_path, "colmap", "sparse", "0"))):
            transforms["applied_transform"] = LEGACY_COLMAP_APPLIED_TRANSFORM
        with open(dataparser_path, "r", encoding="utf-8") as handle:
            model_matrix = dataparser_matrix(json.load(handle))
        model_points = read_ply_positions(model_path)
        view_scores = {}
        colmap_dir = os.path.join(dataset_path, COLMAP_MODEL)
        if os.path.exists(os.path.join(colmap_dir, "images.bin")):
            try:
                view_scores = colmap_view_scores(colmap_dir)
            except (OSError, ValueError, struct.error) as error:
                log(f"Camera file: COLMAP model unreadable ({error}); opening at the middle camera")
        file_points = {}
        for extension in sorted(set().union(*stems.values())):
            source = os.path.join(exports, EXPORT_SOURCES[extension])
            if os.path.exists(source):
                file_points[extension] = read_positions(source)
        written = []
        for stem, extensions in sorted(stems.items()):
            document = build_sidecar(transforms, model_matrix, model_points,
                                     {ext: pts for ext, pts in file_points.items() if ext in extensions},
                                     view_scores)
            if document is None:
                log(f"Camera file skipped for {stem}: no output matched the model's gaussians")
                continue
            key = f"{prefix}{stem}{SIDECAR_SUFFIX}"
            s3_client.put_object(Bucket=bucket, Key=key, Body=json.dumps(document).encode("utf-8"),
                                 ContentType="application/json")
            log(f"Wrote camera file s3://{bucket}/{key} ({len(document['cameras'])} cameras, "
                f"formats {', '.join(document['files'])})")
            written.append(key)
        return written
    except Exception as error:  # noqa: BLE001 - best-effort aid; the run's outputs are already uploaded
        log(f"Camera file skipped: {type(error).__name__}: {error}")
        return []
