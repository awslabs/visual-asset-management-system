# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The detections sidecar: names, labels, frame record and document."""

import json
import re
from datetime import datetime, timezone

from . import PRODUCER_NAME, PRODUCER_VERSION, UPSTREAM_COMMIT, UPSTREAM_REPO
from .backend import BOX_CENTER_GRAVITY, TENSOR_BOX_CENTER, label_index
from .errors import OutputPathError

SCHEMA_VERSION = "1.0"
KIND = "pointcloud-detections"
SIDECAR_SUFFIX = ".detections.json"
ATTRIBUTE_SUFFIX = ".attribute.json"

# The box fields checked against the model on a GPU, per architecture. The heading of ``fcaf3d_scannet``
# is not listed: that model predicts boxes with no rotation, so its sign cannot be observed.
VERIFIED_BOX_FIELDS = {"fcaf3d_scannet": ("centerOrigin", "sizeOrder")}


def box_center_origin(architecture):
    """Where ``bbox_obb.center`` sits: ``gravity`` for an architecture whose centre the backend converts."""
    return BOX_CENTER_GRAVITY if architecture in TENSOR_BOX_CENTER else "unverified"


LABEL_PATTERN = re.compile(r"[A-Za-z0-9 _.\-]{1,64}")

# Rotations from each source frame to the model's Z-up frame, as ``model = matrix @ source``.
FRAME_MATRICES = {
    "z-up": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
    "y-up": [[1, 0, 0], [0, 0, 1], [0, -1, 0]],
    "x-up": [[0, 0, -1], [0, 1, 0], [1, 0, 0]],
    "ros": [[0, -1, 0], [1, 0, 0], [0, 0, 1]],
}

POINT_CAP_ALGORITHM = (
    "numpy default_rng(42) choice, sorted (LAS, LAZ, PLY); first N in storage order (E57)")
VOXEL_RULE = "first point per voxel over floor(xyz/size), grid anchored at the model-frame origin"

STREAMING_CAP_REASON = (
    "The file was processed in tiles. The point cap applies to a whole-cloud read only, and upstream "
    "refuses it on the tiled route, so it was not passed.")


def sidecar_name(source_name):
    """The sidecar's file name: the suffix is appended to the full source name."""
    if ".previewFile." in source_name:
        raise OutputPathError("The source file name carries a reserved preview marker.")
    return source_name + SIDECAR_SUFFIX


def attribute_name(source_name):
    return source_name + ATTRIBUTE_SUFFIX


def source_name_of(key):
    return key.rsplit("/", 1)[-1]


def apply_label_pattern(label, index):
    """``(label, labelRaw)``: the label when it matches the pattern, else ``class_<index>`` and the original."""
    if isinstance(label, str) and LABEL_PATTERN.fullmatch(label):
        return label, None
    return f"class_{index}", str(label)[:256]


def determinant(matrix):
    (a, b, c), (d, e, f), (g, h, i) = matrix
    return a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)


def frame_record(source_frame):
    matrix = FRAME_MATRICES[source_frame]
    return {
        "sourceFrame": source_frame,
        "applied": "none" if source_frame == "z-up" else "rotation",
        "matrix3x3": [list(row) for row in matrix],
        "determinant": determinant(matrix),
        "direction": "model = matrix3x3 @ source",
        "translation": [0, 0, 0],
        "normalized": False,
    }


def _floats(values):
    return [round(float(v), 6) for v in values]


def build_detections(common, classes):
    """The sidecar's detection list from the backend's common form, with the label pattern applied."""
    detections = []
    for position, entry in enumerate(common, start=1):
        index = label_index(classes, entry["label"])
        label, label_raw = apply_label_pattern(entry["label"], index)
        detection = {
            "id": f"det_{position:04d}",
            "label": label,
            "labelIndex": index,
            "confidence": round(float(entry["confidence"]), 4),
            "bbox_obb": {
                "center": _floats(entry["center"]),
                "size": _floats(entry["size"]),
                "heading": round(float(entry["heading"]), 4),
            },
            "origin": "model",
            "status": "proposed",
        }
        if label_raw is not None:
            detection["labelRaw"] = label_raw
        if entry.get("aabbMin") is not None and entry.get("aabbMax") is not None:
            detection["bbox_aabb"] = {"min": _floats(entry["aabbMin"]), "max": _floats(entry["aabbMax"])}
        detections.append(detection)
    return detections


def _count_block(before, after, source):
    return {"pointsBefore": before, "pointsAfter": after, "countSource": source}


def build_sidecar(run):
    """The sidecar document for a finished run.

    ``run`` is a dictionary with: source (path, versionId, size, sha256, format, pointCount), weights
    (WeightsInfo), architecture, options (RunOptions), route, cap (requested, applied), voxel counts, header
    count, bounds, detections (common form), execution_id, completed_at.
    """
    options = run["options"]
    weights = run["weights"]
    route = run["route"]
    cap_applied = route == "whole"
    voxel_applied = options.downsample_voxel_m > 0

    if route == "whole":
        cap_counts = _count_block(run.get("header_count"), run.get("points_read"),
                                  "header and reader" if run.get("header_count") is not None else "reader")
        voxel_counts = _count_block(run.get("points_read"), run.get("points_after_voxel"), "reader and preprocess")
    else:
        cap_counts = _count_block(run.get("header_count"), None, "header; the tiled route reports tiles only")
        voxel_counts = _count_block(None, None, "the tiled route reports tiles only")

    document = {
        "schemaVersion": SCHEMA_VERSION,
        "kind": KIND,
        "producer": {
            "name": PRODUCER_NAME,
            "version": PRODUCER_VERSION,
            "upstream": {"repo": UPSTREAM_REPO, "commit": UPSTREAM_COMMIT},
            "executionId": run.get("execution_id", ""),
            "completedAt": run["completed_at"],
            "origin": "pipeline",
        },
        "source": {
            "path": run["source"]["path"],
            "versionId": run["source"]["versionId"],
            "size": run["source"]["size"],
            "sha256": run["source"]["sha256"],
            "format": run["source"]["format"],
            "pointCount": run["source"].get("pointCount"),
        },
        "model": {
            "backend": "mmdetection3d",
            "architecture": run["architecture"],
            "weights": {
                "sha256": weights.sha256,
                "s3VersionId": weights.version_id,
                "size": weights.size,
                "origin": weights.origin,
            },
            "classListSource": weights.class_source,
            "boxConvention": {
                "centerOrigin": box_center_origin(run["architecture"]),
                "sizeOrder": ["dx", "dy", "dz"],
                "headingUnit": "rad",
                "headingAxis": "z",
                "verified": False,
                "verifiedFields": list(VERIFIED_BOX_FIELDS.get(run["architecture"], [])),
            },
        },
        "options": {
            "confidenceThreshold": options.confidence,
            "useColor": options.use_color,
            "useIntensity": options.use_intensity,
            "segmentation": False,
            "device": "cuda:0",
        },
        "frame": frame_record(options.coord_frame),
        "sampling": {
            "ingestMode": route,
            "pointCap": dict(
                {"requested": options.max_points, "applied": cap_applied,
                 "reason": "" if cap_applied else STREAMING_CAP_REASON, "algorithm": POINT_CAP_ALGORITHM},
                **cap_counts),
            "voxel": dict(
                {"sizeM": options.downsample_voxel_m, "applied": voxel_applied and route == "whole" or voxel_applied,
                 "rule": VOXEL_RULE},
                **voxel_counts),
            "detectionsRefer": "metric-coordinates",
            "indexSpace": "none",
        },
        "bounds": {"min": _floats(run["bounds_min"]), "max": _floats(run["bounds_max"]), "frame": "model"},
        "detections": build_detections(run["detections"], weights.classes),
        "artifacts": {"pointLabels": None},
        "extensions": {},
    }
    return document


def to_json_bytes(document):
    return json.dumps(document, ensure_ascii=True, separators=(",", ":")).encode("utf-8")


def utc_timestamp(now=None):
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
