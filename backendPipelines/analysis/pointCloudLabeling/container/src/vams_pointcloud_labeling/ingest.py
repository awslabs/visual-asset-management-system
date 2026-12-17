# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Input handling: confinement to the asset root, size and disk checks, staging, route planning, counts."""

import logging
import os
import re
import shutil

from .errors import (InputConfinementError, InputFormatError, InputTooLargeError, OutputPathError, PclError,
                     format_mismatch_message, input_too_large_message, unsupported_format_message)

logger = logging.getLogger("vams_pointcloud_labeling")

ALLOWED_EXTENSIONS = (".e57", ".las", ".laz", ".ply")

# Free disk the run needs, as a multiple of the input size plus a fixed margin. The factor allows for the
# input and the working copy a streaming read may write; it is unmeasured.
DISK_FACTOR = 3
DISK_MARGIN_BYTES = 2 * 1024 ** 3

ROUTE_WHOLE = "whole"
ROUTE_STREAMING = "streaming"

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def confine_input_key(bucket, key, root_bucket, root_key):
    """Refuse an input key that is not inside the input asset's root.

    A single-file asset root has no trailing slash, and its object is the root itself or sits below
    ``{root}/``. A run with no asset root is refused: the root is never guessed from the key.
    """
    if not root_bucket or not root_key:
        raise InputConfinementError("The launch names no input asset root, so the input cannot be confined to its asset.")
    if bucket != root_bucket:
        raise InputConfinementError("The input is not in the bucket of its asset.")
    if _CONTROL.search(key) or "://" in key or any(part == ".." for part in key.split("/")):
        raise InputConfinementError("The input key is not a plain object key.")
    prefix = root_key if root_key.endswith("/") else root_key + "/"
    if not (key.startswith(prefix) or key == root_key):
        raise InputConfinementError("The input key is outside its asset's root.")


def input_extension(key):
    """The lower-case extension of an input key when it is an allowed point cloud type."""
    extension = os.path.splitext(key.rsplit("/", 1)[-1])[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        shown = re.sub(r"[^A-Za-z0-9.]", "", extension)[:16]
        raise InputFormatError(
            f"The input file type {shown or '(none)'} is not supported. Supported: {', '.join(ALLOWED_EXTENSIONS)}.")
    return extension


def check_size_and_disk(size, max_input_bytes, work_dir, disk_usage=shutil.disk_usage):
    """Refuse an input larger than the deployer's ceiling or than the free disk can hold (exit 14)."""
    if size > max_input_bytes:
        raise InputTooLargeError(
            f"The input is {size} bytes, more than the {max_input_bytes} bytes this deployment allows. "
            "Use a smaller file, or ask the deployment administrator to raise maxInputFileBytes.")
    free = disk_usage(work_dir).free
    needed = size * DISK_FACTOR + DISK_MARGIN_BYTES
    if free < needed:
        raise InputTooLargeError(
            f"The input needs about {needed} bytes of free disk and the job has {free}. Use a smaller file.")


def stage_name(extension):
    return f"input{extension}"


def relative_subdir(relative_path, input_key, asset_id):
    """The input's folder inside its asset as ``""`` or a string ending in ``/``, empty segments kept.

    The manifest's relative path decides. Without it the folder comes from the segments after the asset ID in
    the key, or from the segments after ``output/<execution>/files/`` for a chained step. A key that is
    neither shape is refused.
    """
    relative = relative_path or ""
    if relative:
        relative = relative[1:] if relative.startswith("/") else relative
        relative = relative.rstrip("/")
        return relative.rsplit("/", 1)[0] + "/" if "/" in relative else ""
    parts = input_key.split("/")
    if asset_id and asset_id in parts:
        return "".join(part + "/" for part in parts[parts.index(asset_id) + 1:-1])
    match = re.search(r"/output/[^/]+/files/(.*)$", "/" + input_key)
    if match:
        tail = match.group(1)
        return tail.rsplit("/", 1)[0] + "/" if "/" in tail else ""
    raise OutputPathError("The input's folder inside its asset cannot be derived without guessing.")


def source_asset_path(relative_path, subdir, name):
    """The asset-relative path of the source file for the sidecar."""
    if relative_path:
        return relative_path if relative_path.startswith("/") else "/" + relative_path
    return "/" + subdir + name


def plan_route(pipeline_module, config, input_path, input_name=None):
    """Ask the upstream planner which route the file takes, without the user's point cap.

    Returns ``ROUTE_STREAMING`` or ``ROUTE_WHOLE``. A PLY over the memory budget becomes exit 14, and an
    extension and content that disagree become exit 13.
    The messages name the selected file by ``input_name``; upstream's text carries the container path and is
    not copied.
    """
    from pointcloud_detect import io_readers  # pyright: ignore[reportMissingImports]

    try:
        use_streaming, _, _ = pipeline_module._plan_ingest(input_path, config)
    except io_readers.FormatMismatchError as error:
        raise InputFormatError(format_mismatch_message(input_name), error_name="FormatMismatchError") from error
    except io_readers.UnsupportedFormatError as error:
        raise InputFormatError(unsupported_format_message(input_name), error_name="UnsupportedFormatError") from error
    except ValueError as error:
        raise InputTooLargeError(input_too_large_message(input_name), error_name="InputTooLarge") from error
    return ROUTE_STREAMING if use_streaming else ROUTE_WHOLE


def header_point_count(input_path):
    """The point count from the file header for a streamable format, or None when it cannot be read."""
    try:
        from pointcloud_detect import io_readers, streaming  # pyright: ignore[reportMissingImports]

        fmt = io_readers.detect_format(input_path)
        if not streaming.is_streamable(fmt):
            return None
        return int(streaming.scan_bounds(input_path, fmt)[2])
    except Exception:
        return None


class CountingHooks:
    """Wraps the upstream read and preprocess calls on the pipeline module to count points.

    ``points_read`` is the count after the reader (and any cap); ``points_after_voxel`` is the count after
    preprocessing. Both stay ``None`` on the streaming route, which never calls these functions.
    """

    def __init__(self, pipeline_module):
        self._module = pipeline_module
        self._originals = {}
        self.points_read = None
        self.points_after_voxel = None

    def __enter__(self):
        for name, handler in (("read_point_cloud", self._wrap_read), ("preprocess", self._wrap_preprocess)):
            original = getattr(self._module, name, None)
            if original is not None:
                self._originals[name] = original
                setattr(self._module, name, handler(original))
        return self

    def __exit__(self, *exc):
        for name, original in self._originals.items():
            setattr(self._module, name, original)
        return False

    def _wrap_read(self, original):
        def counted_read(*args, **kwargs):
            cloud = original(*args, **kwargs)
            self.points_read = int(cloud.num_points)
            return cloud
        return counted_read

    def _wrap_preprocess(self, original):
        def counted_preprocess(*args, **kwargs):
            cloud = original(*args, **kwargs)
            self.points_after_voxel = int(cloud.num_points)
            return cloud
        return counted_preprocess


MEMORY_BUDGET_GB = 16.0
DEVICE = "cuda:0"


def build_config(config_class, options, weights_path, output_dir, max_points):
    """The upstream PipelineConfig for a run, built in Python.

    Segmentation is off in both places it can be switched on, normalisation is off, the device is the GPU,
    and the output folder is the scratch folder. ``model.mode`` stays at its default: the architecture
    alone picks the model. ``weights_path`` is a local file, or ``pretrained`` for the opt-in path.
    """
    voxel = options.downsample_voxel_m
    raw = {
        "name": "vams-pointcloud-labeling",
        "preprocessing": {
            "downsample": voxel > 0,
            "voxel_size_m": voxel if voxel > 0 else 0.02,
            "use_color": options.use_color,
            "use_intensity": options.use_intensity,
            "use_normals": False,
            "coord_frame": options.coord_frame,
            "max_points": max_points,
        },
        "model": {
            "detection": {
                "backend": "mmdetection3d",
                "config": options.architecture,
                "weights": weights_path,
            },
            "segmentation": {"enabled": False},
        },
        "tiling": {"memory_budget_gb": MEMORY_BUDGET_GB},
        "inference": {"device": DEVICE},
        "postprocessing": {"confidence_threshold": options.confidence},
        "output": {
            "directory": str(output_dir),
            "include_segmentation": False,
            "normalize_coordinates": False,
        },
    }
    return config_class.model_validate(raw)


def assert_no_segmentation_output(output_dir):
    """Fail when upstream left a per-point segmentation file in the scratch output folder."""
    for name in os.listdir(output_dir):
        if name.endswith("_segmentation.json"):
            raise PclError("A segmentation file was produced although segmentation is off.",
                           error_name="SegmentationProduced")
