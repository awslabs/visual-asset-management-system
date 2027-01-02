# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Training camera poses for a Splat Toolbox run, written into the viewer data of each splat file the run
outputs: ``cameras.json`` in ``{databaseId}/{file key}/preview`` in the auxiliary bucket
(``output_locations``), the folder the auxiliary preview stream reads. As viewer data it stays out of the
asset's file list, versions and search, starts no workflow trigger, and is deleted, moved and copied with its
file.

The poses are in the trained model's frame, the frame of ``exports/splat.ply``. ``files`` maps that frame
onto the stored coordinates of the file the document describes (``.ply``, ``.sog`` or ``.spz``). The map is
measured by matching the file's gaussians against the model's rather than read from the export settings: the
export chain rotates by multiples of 90 degrees, so the map is a signed axis permutation, and the search over
all 48 of them finds it whatever rotation settings the run used. ``initialView`` names the camera a viewer
opens on and the point it looks at: the training image in which COLMAP triangulated the most points, weighted
by how far away they are, so a blurred frame or one facing a nearby blank wall is not chosen. ``nearPlane`` is
the near plane the model was trained with; a viewer that draws closer than it shows floaters training never
saw from the camera they sit in front of.

``output`` names the asset the run writes the file into and the run's workflow execution. The camera file is
written before the workflow's output step decides whether it lands each output, so an output it does not
land (a refused write, an aborted run) still leaves a camera file at that output's path. A viewer therefore
uses the document only for a file of that asset whose viewed version the execution wrote (the version's
``changeWorkflowExecutionId``).

Best-effort: a missing input, or a file whose map does not fit, gets no camera file."""

import glob
import gzip
import itertools
import json
import math
import os
import struct
from typing import NamedTuple

import numpy as np
from scipy.spatial import cKDTree

from vams_utils import output_locations

SIDECAR_SCHEMA = "vams.splat.cameras"
SIDECAR_VERSION = 1
# The camera file's name in each splat file's viewer data (plus the pipeline's viewer subfolder, if any).
CAMERA_FILE_NAME = "cameras.json"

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
_SPZ_HEADER = struct.Struct("<IIIBBBB")


def _ply_vertex_layout(path):
    """``(offset, count, dtype)`` of a binary little-endian PLY's vertex records: where they start, how many
    there are and the layout of one. The vertex element must be the first element, as in a splat PLY."""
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
        offset = handle.tell()
    if "format binary_little_endian 1.0" not in header:
        raise ValueError("only binary little-endian PLY files are supported")
    elements = [text.split() for text in header if text.split()[:1] == ["element"]]
    if not elements or elements[0][1:2] != ["vertex"]:
        raise ValueError("the vertex element must be the first element of the PLY")
    fields, in_vertex = [], False
    for text in header:
        parts = text.split()
        if parts[:1] == ["element"]:
            in_vertex = parts[1] == "vertex"
        elif parts[:1] == ["property"] and in_vertex:
            if parts[1] == "list":
                raise ValueError("list properties on the vertex element are not supported")
            fields.append((parts[2], "<" + _PLY_TYPES[parts[1]]))
    return offset, int(elements[0][2]), np.dtype(fields)


def read_ply_positions(path, chunk_records=65536):
    """The ``x``, ``y``, ``z`` columns of a binary little-endian PLY's vertex element, as float64.

    A splat PLY carries about 60 properties per gaussian, so the vertex records are read a chunk at a time
    into one reused buffer and only the three position columns are kept: the memory held is the positions
    (24 bytes per gaussian) and one chunk, not the file."""
    offset, count, dtype = _ply_vertex_layout(path)
    positions = np.empty((count, 3), dtype=np.float64)
    records = np.empty(min(chunk_records, count), dtype=dtype)
    raw = records.view(np.uint8)
    with open(path, "rb") as handle:
        handle.seek(offset)
        for start in range(0, count, chunk_records):
            rows = min(chunk_records, count - start)
            size = rows * dtype.itemsize
            if handle.readinto(raw[:size]) != size:
                raise ValueError("the PLY ends inside its vertex records")
            for column, name in enumerate(("x", "y", "z")):
                positions[start:start + rows, column] = records[name][:rows]
    return positions


def read_spz_positions(path):
    """The gaussian centres of an SPZ file, as stored (before any viewer's axis convention).

    The positions are the first block after the header, so only the header and that block are
    decompressed: 9 bytes per gaussian (6 in version 1) of a record of about 60."""
    with gzip.open(path, "rb") as handle:
        header = handle.read(_SPZ_HEADER.size)
        if len(header) < _SPZ_HEADER.size:
            raise ValueError("not an SPZ file")
        magic, version, count, _sh_degree, fractional_bits, _flags, _reserved = _SPZ_HEADER.unpack(header)
        if magic != _SPZ_MAGIC:
            raise ValueError("not an SPZ file")
        size = count * (6 if version == 1 else 9)
        raw = handle.read(size)
    if len(raw) < size:
        raise ValueError("the SPZ file ends inside its positions")
    if version == 1:
        return np.frombuffer(raw, dtype="<f2", count=count * 3).astype(np.float64).reshape(count, 3)
    packed = np.frombuffer(raw, dtype=np.uint8, count=count * 9).reshape(count, 3, 3)
    values = (packed[..., 0].astype(np.int32) | (packed[..., 1].astype(np.int32) << 8)
              | (packed[..., 2].astype(np.int32) << 16))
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


def signed_axis_map(model_tree, model_extent, file_points, sample=MATCH_SAMPLE, seed=0):
    """The signed axis permutation ``M`` with ``file = M @ model``, or ``None`` when none fits.

    ``model_tree`` is a KD-tree over the model's gaussian centres and ``model_extent`` their
    ``scene_extent``, built once and shared by every format's match. Distances run from file gaussians to
    model gaussians, so a file that keeps only part of the model (an output crop) still matches. The file's
    order need not follow the model's."""
    if model_tree.n == 0 or len(file_points) == 0:
        return None
    rng = np.random.default_rng(seed)
    if len(file_points) > sample:
        file_points = file_points[rng.choice(len(file_points), sample, replace=False)]
    scored = []
    for matrix in _signed_permutations():
        # row @ M == (M.T @ p).T, the inverse map
        distances, _ = model_tree.query(file_points @ matrix, k=1)
        scored.append((float(np.median(distances)), matrix))
    scored.sort(key=lambda item: item[0])
    (best, matrix), (second, _) = scored[0], scored[1]
    if best > MATCH_TOLERANCE * model_extent or best > MATCH_MARGIN * second:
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


def build_sidecar(transforms, model_matrix, model_extent, file_maps, view_scores=None):
    """The camera document, or ``None`` when there is no camera or no format with a map.

    ``file_maps`` maps an extension (``.ply``) to the signed axis permutation measured for that format
    (``signed_axis_map``); ``model_extent`` is the model's ``scene_extent``; ``view_scores`` are the
    training images' ``colmap_view_scores``."""
    cameras = training_cameras(transforms, model_matrix)
    if not cameras or not file_maps:
        return None
    files = {extension: {"matrix": [[int(value) for value in row] for row in matrix]}
             for extension, matrix in sorted(file_maps.items())}
    depth_scale = float(np.linalg.norm(np.array(model_matrix, dtype=np.float64)[:3, 0]))
    index, target = pick_initial_view(cameras, view_scores or {}, depth_scale, 0.25 * model_extent)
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


class ViewerDataTarget(NamedTuple):
    """Where the workflow's output step lands this run's files and where their viewer data goes, from the
    stage's ``outputViewerData`` block (``constructPipeline.output_viewer_data``)."""

    bucket: str  # the auxiliary bucket the run's manifest names (auxBucket)
    database_id: str  # the output asset's database (outputTarget.databaseId)
    asset_id: str  # the output asset (outputTarget.assetId)
    location: str  # the output asset's location in its bucket (outputTarget.assetRootS3Key)
    path_extension: str  # the run's output path extension (outputTarget.fileBaseExecutionPathExtension)
    pipeline_suffix: str  # the pipeline's viewer subfolder (auxPreviewPipelineSuffix), empty by default
    execution_id: str  # the run's workflow execution, which the output step stamps on each output it lands

    def output_record(self):
        """The document's ``output`` block: the asset the run writes into and the run's execution."""
        return {"databaseId": self.database_id, "assetId": self.asset_id, "executionId": self.execution_id}

    def camera_file_key(self, relative_path):
        """The auxiliary key of the camera file of the output staged at ``relative_path`` below the run's
        output files folder, or None when the output step lands that output in no file of the asset
        (``output_locations.output_file_key``)."""
        file_key = output_locations.output_file_key(self.location, self.path_extension, relative_path)
        if not file_key:
            return None
        return output_locations.viewer_data_key(self.database_id, file_key, self.pipeline_suffix,
                                                CAMERA_FILE_NAME)


def viewer_data_target(block):
    """The ``ViewerDataTarget`` of a stage's ``outputViewerData`` block, or None when the block names no
    auxiliary bucket, output asset (database, id and location) or workflow execution (a definition without
    the block: a run without a manifest, a run whose outputs go to no asset, or a definition an older Lambda
    wrote). Without the execution no viewer could tell the run's outputs from other files at their paths."""
    block = block if isinstance(block, dict) else {}
    target = ViewerDataTarget(
        bucket=str(block.get("bucketName") or ""),
        database_id=str(block.get("databaseId") or ""),
        asset_id=str(block.get("assetId") or ""),
        location=str(block.get("assetRootS3Key") or ""),
        path_extension=str(block.get("fileBaseExecutionPathExtension") or output_locations.NO_EXTENSION),
        pipeline_suffix=str(block.get("pipelineSuffix") or ""),
        execution_id=str(block.get("executionId") or ""),
    )
    if not (target.bucket and target.database_id and target.asset_id and target.location
            and target.execution_id):
        return None
    return target


def splat_outputs(keys, prefix):
    """``[(name, extension)]`` of the splat files directly under ``prefix``: each ``.ply``, ``.sog`` and
    ``.spz`` by the name it was staged under, with its extension in lower case."""
    outputs = []
    for key in keys:
        name = key[len(prefix):] if key.startswith(prefix) else None
        if not name or "/" in name:
            continue
        extension = os.path.splitext(name)[1].lower()
        if extension in EXPORT_SOURCES:
            outputs.append((name, extension))
    return sorted(outputs)


def _list_keys(s3_client, bucket, prefix):
    keys, kwargs = [], {"Bucket": bucket, "Prefix": prefix}
    while True:
        response = s3_client.list_objects_v2(**kwargs)
        keys.extend(item["Key"] for item in response.get("Contents", []))
        if "NextContinuationToken" not in response:
            return keys
        kwargs["ContinuationToken"] = response["NextContinuationToken"]


def publish(dataset_path, code_path, output_bucket, output_prefix, output_client, target,
            viewer_data_client, log=print):
    """Write a camera file into the viewer data of each splat output under
    ``s3://output_bucket/output_prefix``.

    ``target`` (``viewer_data_target``) says where the workflow's output step lands each output and where its
    viewer data goes. Each document describes the one file whose viewer data holds it, so its ``files`` holds
    that file's format only, and its ``output`` names the asset and execution the file is written by. Each
    write has its own guard, so a failed write leaves the other outputs' camera files written. Returns the
    auxiliary keys written. Never raises: the camera file is an aid to viewing, not a run output."""
    try:
        if target is None:
            log("Camera file skipped: the pipeline definition names no output asset or execution to "
                "write it for")
            return []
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
        if output_prefix and not output_prefix.endswith("/"):
            output_prefix += "/"
        outputs = splat_outputs(_list_keys(output_client, output_bucket, output_prefix), output_prefix)
        if not outputs:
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
        if not len(model_points):
            log("Camera file skipped: the model has no gaussians")
            return []
        # Built once and shared by every format's match.
        model_tree, model_extent = cKDTree(model_points), scene_extent(model_points)
        view_scores = {}
        colmap_dir = os.path.join(dataset_path, COLMAP_MODEL)
        if os.path.exists(os.path.join(colmap_dir, "images.bin")):
            try:
                view_scores = colmap_view_scores(colmap_dir)
            except (OSError, ValueError, struct.error) as error:
                log(f"Camera file: COLMAP model unreadable ({error}); opening at the middle camera")
        # One format at a time, so only one file's positions are held beside the tree.
        file_maps = {}
        for extension in sorted({extension for _, extension in outputs}):
            source = os.path.join(exports, EXPORT_SOURCES[extension])
            if os.path.exists(source):
                matrix = signed_axis_map(model_tree, model_extent, read_positions(source))
                if matrix is not None:
                    file_maps[extension] = matrix
        document = build_sidecar(transforms, model_matrix, model_extent, file_maps, view_scores)
        if document is None:
            log("Camera file skipped: no output matched the model's gaussians")
            return []
        written = []
        for name, extension in outputs:
            if extension not in document["files"]:
                log(f"Camera file skipped for {name}: its gaussians do not match the model's")
                continue
            key = target.camera_file_key(name)
            if key is None:
                log(f"Camera file skipped for {name}: the output asset location names no key for it")
                continue
            body = dict(document, files={extension: document["files"][extension]},
                        output=target.output_record())
            try:
                viewer_data_client.put_object(Bucket=target.bucket, Key=key,
                                              Body=json.dumps(body).encode("utf-8"),
                                              ContentType="application/json")
            except Exception as error:  # noqa: BLE001 - the other outputs' camera files are still written
                log(f"Camera file skipped for {name}: {type(error).__name__}: {error}")
                continue
            log(f"Wrote camera file s3://{target.bucket}/{key} for {name} ({len(body['cameras'])} cameras)")
            written.append(key)
        return written
    except Exception as error:  # noqa: BLE001 - best-effort aid; the run's outputs are already uploaded
        log(f"Camera file skipped: {type(error).__name__}: {error}")
        return []
