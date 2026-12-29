#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Writes FoundationFlow's outputs: the scene-flow arrays, the visualization, a flow-coloured point
cloud, the sequence video, the per-file attribute documents and the run report.

Point clouds are in metres in OpenCV camera axes of frame 1 (x right, y down, z forward), the frame
FoundationFlow reports its 3D flow in.
"""

import json
import math
import struct
import subprocess  # nosec B404 - ffmpeg, with an argument list only
from pathlib import Path
from typing import Dict, List

import numpy as np
from PIL import Image

# Points that move less than this are grey in the point cloud: they are treated as static.
STATIC_MOTION_METRES = 0.005
AXES = "opencv-camera-frame1 (x right, y down, z forward), metres"
# Results-folder documents are read as UTF-8 text onto the execution, so the report stays small.
REPORT_MAX_BYTES = 64 * 1024
LICENCE = "NVIDIA License (non-commercial research or evaluation use); DINOv3 License"


def write_npz(path: Path, flow, intrinsics: np.ndarray, valid_mask: np.ndarray, depth_scale: float) -> None:
    """The scene flow arrays, float32 and compressed: flow2d (H, W, 2) px, inverse_depth_change (H, W)
    1/m, flow3d (H, W, 3) m in the frame-1 camera, depth2 (H, W) m, the camera matrix, the valid-depth
    mask and the depth scale."""
    np.savez_compressed(
        path,
        flow2d=np.asarray(flow.flow2d, dtype=np.float32),
        inverse_depth_change=np.asarray(flow.inverse_depth_change, dtype=np.float32),
        flow3d=np.asarray(flow.flow3d, dtype=np.float32),
        depth2=np.asarray(flow.depth2, dtype=np.float32),
        intrinsics=np.asarray(intrinsics, dtype=np.float32),
        valid_mask=np.asarray(valid_mask, dtype=bool),
        depth_scale=np.float32(depth_scale),
    )


def visualization(rgb1: np.ndarray, rgb2: np.ndarray, flow) -> np.ndarray:
    """Upstream's demo panel: frames 1 and 2 on top; optical flow (colour wheel) and depth change below
    (blue toward the camera, red away)."""
    from foundationflow.utils.visualization import flow_to_color, signed_to_color  # noqa: PLC0415

    top = np.concatenate((rgb1, rgb2), axis=1)
    bottom = np.concatenate((flow_to_color(flow.flow2d), signed_to_color(flow.flow3d[..., 2])), axis=1)
    return np.concatenate((top, bottom), axis=0).astype(np.uint8)


def write_png(path: Path, image: np.ndarray) -> None:
    Image.fromarray(image).save(path, format="PNG", optimize=True)


def point_colours(flow3d: np.ndarray) -> np.ndarray:
    """RGB per point: hue from the 3D direction, brightness from the speed (relative to the 99th
    percentile), grey for points that move less than STATIC_MOTION_METRES."""
    speed = np.linalg.norm(flow3d, axis=-1)
    reference = max(float(np.percentile(speed, 99)) if speed.size else 0.0, STATIC_MOTION_METRES)
    direction = flow3d / np.maximum(speed[..., None], 1e-9)
    brightness = np.clip(0.35 + 0.65 * speed / reference, 0.0, 1.0)[..., None]
    colours = (0.5 + 0.5 * direction) * 255.0 * brightness
    colours[speed < STATIC_MOTION_METRES] = 128.0
    return np.clip(colours, 0, 255).astype(np.uint8)


def point_cloud(depth1: np.ndarray, intrinsics: np.ndarray, flow3d: np.ndarray, valid: np.ndarray,
                max_points: int):
    """(xyz, flow, rgb) of the frame-1 points with valid depth, taking every k-th one so there are at
    most ``max_points``."""
    rows, cols = np.nonzero(valid)
    count = rows.size
    if count > max_points:
        step = int(math.ceil(count / max_points))
        rows, cols = rows[::step], cols[::step]
    fx, fy, cx, cy = intrinsics[0, 0], intrinsics[1, 1], intrinsics[0, 2], intrinsics[1, 2]
    z = depth1[rows, cols].astype(np.float32)
    x = ((cols - cx) * z / fx).astype(np.float32)
    y = ((rows - cy) * z / fy).astype(np.float32)
    xyz = np.stack((x, y, z), axis=-1)
    flow = flow3d[rows, cols].astype(np.float32)
    return xyz, flow, point_colours(flow)


def write_ply(path: Path, xyz: np.ndarray, flow: np.ndarray, rgb: np.ndarray) -> int:
    """A binary little-endian PLY: x, y, z (float, metres), red, green, blue (uchar) and flow_dx,
    flow_dy, flow_dz (float, metres). Returns the number of points."""
    count = int(xyz.shape[0])
    header = (
        "ply\nformat binary_little_endian 1.0\n"
        f"comment NVIDIA FoundationFlow scene flow; axes {AXES}\n"
        f"element vertex {count}\n"
        "property float x\nproperty float y\nproperty float z\n"
        "property uchar red\nproperty uchar green\nproperty uchar blue\n"
        "property float flow_dx\nproperty float flow_dy\nproperty float flow_dz\n"
        "end_header\n"
    )
    record = np.dtype([("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("red", "u1"), ("green", "u1"), ("blue", "u1"),
                       ("flow_dx", "<f4"), ("flow_dy", "<f4"), ("flow_dz", "<f4")])
    data = np.empty(count, dtype=record)
    data["x"], data["y"], data["z"] = xyz[:, 0], xyz[:, 1], xyz[:, 2]
    data["red"], data["green"], data["blue"] = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    data["flow_dx"], data["flow_dy"], data["flow_dz"] = flow[:, 0], flow[:, 1], flow[:, 2]
    with open(path, "wb") as handle:
        handle.write(header.encode("ascii"))
        handle.write(data.tobytes())
    return count


def encode_video(frame_paths: List[Path], out_path: Path, fps: int = 5) -> None:
    """An H.264 MP4 (yuv420p, even dimensions) of the visualization frames, in order, with ffmpeg."""
    if not frame_paths:
        raise ValueError("no frames to encode")
    pattern_dir = frame_paths[0].parent
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-framerate", str(fps), "-i", str(pattern_dir / "frame_%06d.png"),
        "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", str(out_path),
    ]
    result = subprocess.run(command, capture_output=True, text=True)  # nosemgrep: dangerous-subprocess-use-audit
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg could not encode the sequence video: {result.stderr[-500:]}")


def attribute_document(values: Dict[str, str]) -> str:
    """A file attribute document (``<file>.attribute.json``) of string values."""
    return json.dumps({
        "type": "attribute",
        "updateType": "update",
        "metadata": [
            {"metadataKey": key, "metadataValue": str(value), "metadataValueType": "string"}
            for key, value in values.items()
        ],
    })


def flow_statistics(flow, valid: np.ndarray) -> Dict[str, float]:
    """Mean 2D flow (px) and 3D flow (mm) over the pixels with valid depth."""
    if not valid.any():
        return {"mean_flow2d_px": 0.0, "mean_flow3d_mm": 0.0}
    flow2d = np.linalg.norm(flow.flow2d[valid], axis=-1)
    flow3d = np.linalg.norm(flow.flow3d[valid], axis=-1)
    return {"mean_flow2d_px": float(flow2d.mean()), "mean_flow3d_mm": float(1000.0 * flow3d.mean())}


def report_text(report: dict) -> str:
    """The run report as JSON, shortened to REPORT_MAX_BYTES by dropping per-pair rows from the end."""
    text = json.dumps(report, indent=2)
    pairs = list(report.get("pairs", []))
    while len(text.encode("utf-8")) > REPORT_MAX_BYTES and pairs:
        pairs = pairs[: max(0, len(pairs) // 2)]
        report = {**report, "pairs": pairs, "pairsTruncated": True}
        text = json.dumps(report, indent=2)
    return text


def ply_header_struct() -> struct.Struct:
    """The packed layout of one PLY vertex record (12 + 3 + 12 bytes)."""
    return struct.Struct("<fffBBBfff")
