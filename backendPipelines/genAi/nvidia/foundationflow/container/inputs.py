#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Reads and checks a FoundationFlow run's RGB-D input: the bundle, the frames, the intrinsics.

Every check runs before the data reaches the model, and a refusal names the file and the limit:
- a bundle's central directory is checked by the shared bundle rules before anything is extracted, its
  total size against the free disk, and each member is extracted to a path that stays under the
  extraction folder;
- an image's pixel count is read from its header (Pillow opens lazily) and checked before it is
  decoded; both frames must share one size; RGB is 8-bit, depth a 16-bit single-channel PNG or a 2-D
  ``.npy`` loaded without pickle;
- intrinsics are nine finite numbers (or fx, fy, cx, cy) with positive focal lengths and the principal
  point inside the image.
"""

import json
import math
import os
import posixpath
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

import sceneflow_rules
from sceneflow_rules import RuleError

# The largest frame read at all, whatever the GPU: 64 MP (an 8K frame is 33 MP). The budget from the GPU's
# memory is usually lower and is checked separately.
MAX_FRAME_PIXELS = 64_000_000
# A run whose frame-1 and frame-2 pixels with valid depth are under this fraction of the frame fails.
MIN_VALID_DEPTH_FRACTION = 0.01
# Free disk kept beyond the extracted bundle, for the outputs of the run.
OUTPUT_HEADROOM_BYTES = 2 * 1024 ** 3
# Fitted to the published bf16 peaks (3.31 GiB at 0.47 MP, 10.40 GiB at 2.07 MP): about 1.2 GiB plus
# 4.4 GiB per megapixel. fp32 needs about 16% more per megapixel.
BUDGET_FIXED_BYTES = int(1.2 * 1024 ** 3)
BUDGET_BYTES_PER_PIXEL = {"bf16": 4.4 * 1024 ** 3 / 1e6, "fp32": 5.1 * 1024 ** 3 / 1e6}
# The share of the GPU's free memory the budget may plan for.
BUDGET_MEMORY_SHARE = 0.9

Image.MAX_IMAGE_PIXELS = MAX_FRAME_PIXELS


@dataclass
class PairFiles:
    rgb1: Path
    rgb2: Path
    depth1: Path
    depth2: Path
    intrinsics: Path
    name: str = ""


@dataclass
class Frames:
    """One decoded, checked frame pair."""
    rgb1: np.ndarray
    rgb2: np.ndarray
    depth1: np.ndarray
    depth2: np.ndarray
    intrinsics: np.ndarray
    valid_fraction: float
    downscale_factor: float = 1.0
    original_size: Tuple[int, int] = (0, 0)


@dataclass
class Bundle:
    """What a run processes: its frame pairs, and the option overrides a pair bundle's settings file gives."""
    pairs: List[PairFiles]
    overrides: Dict[str, object] = field(default_factory=dict)


# --- bundles ----------------------------------------------------------------------------------------

def zip_entries(archive: zipfile.ZipFile) -> List[dict]:
    """The central-directory entries in the form the bundle rules read."""
    entries = []
    for info in archive.infolist():
        is_unix = info.create_system == 3
        mode = (info.external_attr >> 16) & 0o170000
        entries.append({
            "name": info.filename,
            "compressed": info.compress_size,
            "uncompressed": info.file_size,
            "method": info.compress_type,
            "encrypted": bool(info.flag_bits & 0x1),
            "symlink": is_unix and mode == 0o120000,
        })
    return entries


def check_free_disk(path: Path, needed_bytes: int, what: str) -> None:
    free = shutil.disk_usage(str(path)).free
    if needed_bytes > free:
        raise RuleError(
            f"{what} needs {needed_bytes} bytes of disk with output headroom, and only {free} bytes are free")


def _extract_member(archive: zipfile.ZipFile, name: str, root: Path) -> Path:
    """Extracts one member under ``root``, refusing a path that would leave it."""
    target = (root / name).resolve()
    root_resolved = root.resolve()
    if os.path.commonpath([str(target), str(root_resolved)]) != str(root_resolved):
        raise RuleError(f"bundle member {name!r} would be written outside the extraction folder")
    target.parent.mkdir(parents=True, exist_ok=True)
    # ZipExtFile stops at the size the central directory declares and checks the CRC at the end.
    with archive.open(name) as source, open(target, "wb") as sink:
        shutil.copyfileobj(source, sink, 8 * 1024 * 1024)
    return target


def open_bundle(zip_path: Path, extract_root: Path, input_form: str, options: dict) -> Bundle:
    """Checks a bundle and extracts the members the run reads. Raises RuleError."""
    name = zip_path.name
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as error:
        raise RuleError(f"{name} is not a readable ZIP archive: {error}")
    with archive:
        entries = zip_entries(archive)
        relative = sceneflow_rules.check_archive_entries(entries, input_form, options, bundle_name=name)
        prefix, by_relative = sceneflow_rules.strip_top_folder([entry["name"] for entry in entries])
        sizes = {entry["name"]: entry["uncompressed"] for entry in entries}
        extract_root.mkdir(parents=True, exist_ok=True)

        if input_form == sceneflow_rules.INPUT_FORM_SEQUENCE_BUNDLE:
            rgb, depth, intrinsics, pairs = sceneflow_rules.sequence_frames(
                relative, options["PAIR_STRIDE"], options["MAX_PAIRS"])
            needed_frames = sorted({frame for pair in pairs for frame in pair})
            members = [by_relative[intrinsics]] + [by_relative[rgb[f]] for f in needed_frames] + \
                [by_relative[depth[f]] for f in needed_frames]
            check_free_disk(extract_root, sum(sizes[m] for m in members) + OUTPUT_HEADROOM_BYTES, name)
            extracted = {member: _extract_member(archive, member, extract_root) for member in members}
            k_path = extracted[by_relative[intrinsics]]
            return Bundle(pairs=[
                PairFiles(rgb1=extracted[by_relative[rgb[a]]], rgb2=extracted[by_relative[rgb[b]]],
                          depth1=extracted[by_relative[depth[a]]], depth2=extracted[by_relative[depth[b]]],
                          intrinsics=k_path, name=f"pair_{a:06d}")
                for a, b in pairs])

        # Pair bundle: the roles from the file names, or from sceneflow.json when the bundle has one.
        settings_member = next(
            (by_relative[r] for r in relative if r.lower() == sceneflow_rules.BUNDLE_SETTINGS_NAME), None)
        overrides: Dict[str, object] = {}
        if settings_member is not None:
            if sizes[settings_member] > sceneflow_rules.BUNDLE_SETTINGS_MAX_BYTES:
                raise RuleError(
                    f"{sceneflow_rules.BUNDLE_SETTINGS_NAME} is larger than "
                    f"{sceneflow_rules.BUNDLE_SETTINGS_MAX_BYTES} bytes")
            text = archive.read(settings_member).decode("utf-8", errors="strict")
            named, overrides = sceneflow_rules.parse_bundle_settings(text, set(relative))
            roles = dict(named)
            # A role the settings file does not name is taken from the file names, at the top level.
            for name in relative:
                role = sceneflow_rules.role_of(name) if "/" not in name else None
                if role is not None and role not in roles and name not in roles.values():
                    roles[role] = name
            missing = [role for role in sceneflow_rules.PAIR_ROLES if role not in roles]
            if missing:
                raise RuleError(
                    f"{name} has no file for {', '.join(missing)}, by its name or in "
                    f"{sceneflow_rules.BUNDLE_SETTINGS_NAME}")
        else:
            roles = sceneflow_rules.pair_roles(relative)
        members = [by_relative[roles[role]] for role in sceneflow_rules.PAIR_ROLES]
        check_free_disk(extract_root, sum(sizes[m] for m in members) + OUTPUT_HEADROOM_BYTES, name)
        extracted = {role: _extract_member(archive, by_relative[roles[role]], extract_root)
                     for role in sceneflow_rules.PAIR_ROLES}
        return Bundle(pairs=[PairFiles(name="pair", **extracted)], overrides=overrides)


# --- frames -----------------------------------------------------------------------------------------

def image_header(path: Path) -> Tuple[int, int, str]:
    """(width, height, mode) from the image header; nothing is decoded."""
    try:
        with Image.open(path) as image:
            width, height = image.size
            return width, height, image.mode
    except Image.DecompressionBombError:
        raise RuleError(f"{path.name} is larger than the {MAX_FRAME_PIXELS} pixels a frame may have")
    except Exception as error:
        raise RuleError(f"{path.name} is not a readable image: {type(error).__name__}")


def load_rgb(path: Path) -> np.ndarray:
    """An 8-bit RGB frame as (H, W, 3) uint8. Grayscale and palette images are converted; a 16-bit
    colour image is refused."""
    width, height, mode = image_header(path)
    if mode not in ("RGB", "RGBA", "L", "P", "LA"):
        raise RuleError(f"{path.name} is a {mode} image; an RGB frame must be 8-bit colour or grayscale")
    try:
        with Image.open(path) as image:
            rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
    except Exception as error:
        raise RuleError(f"{path.name} could not be decoded: {type(error).__name__}")
    if rgb.shape != (height, width, 3):
        raise RuleError(f"{path.name} decoded to {rgb.shape}, not the {width}x{height} its header gives")
    return rgb


def load_depth(path: Path, size: Tuple[int, int], png_units_per_meter: float) -> np.ndarray:
    """Depth in metres as (H, W) float32. A PNG must be 16-bit single-channel in ``png_units_per_meter``
    units; an ``.npy`` is 2-D float32, float64 or uint16 (uint16 read in the PNG units). Zero, negative
    and non-finite values mark missing depth."""
    width, height = size
    ext = path.suffix.lower()
    if ext == ".npy":
        try:
            array = np.load(path, allow_pickle=False, mmap_mode="r")
        except ValueError as error:
            raise RuleError(f"{path.name} is not a plain numeric array (pickled objects are refused): {error}")
        except Exception as error:
            raise RuleError(f"{path.name} is not a readable .npy array: {type(error).__name__}")
        if array.ndim != 2:
            raise RuleError(f"{path.name} has {array.ndim} dimensions; depth must be a 2-D array")
        if array.dtype not in (np.float32, np.float64, np.uint16):
            raise RuleError(f"{path.name} is {array.dtype}; depth arrays must be float32, float64 or uint16")
        if array.shape != (height, width):
            raise RuleError(
                f"{path.name} is {array.shape[1]}x{array.shape[0]}, not the {width}x{height} of the RGB frames")
        depth = np.array(array, dtype=np.float32)
        if array.dtype == np.uint16:
            depth = depth / float(png_units_per_meter)
        return depth
    dwidth, dheight, mode = image_header(path)
    if mode not in ("I;16", "I;16B", "I;16L", "I"):
        raise RuleError(
            f"{path.name} is a {mode} image; a depth PNG must be 16-bit single-channel (an 8-bit depth image "
            "cannot hold metric depth)")
    if (dwidth, dheight) != (width, height):
        raise RuleError(f"{path.name} is {dwidth}x{dheight}, not the {width}x{height} of the RGB frames")
    try:
        with Image.open(path) as image:
            raw = np.asarray(image)
    except Exception as error:
        raise RuleError(f"{path.name} could not be decoded: {type(error).__name__}")
    if raw.ndim != 2:
        raise RuleError(f"{path.name} decoded with {raw.ndim} dimensions; depth must be single-channel")
    return raw.astype(np.float32) / float(png_units_per_meter)


def _numbers(text: str) -> List[float]:
    tokens = text.replace(",", " ").replace(";", " ").replace("[", " ").replace("]", " ").split()
    try:
        return [float(token) for token in tokens]
    except ValueError:
        raise RuleError("the intrinsics file holds text that is not a number")


def load_intrinsics(path: Path, size: Tuple[int, int]) -> np.ndarray:
    """The 3x3 camera matrix from ``K.txt``/``intrinsics.txt`` (nine numbers, row-major) or a JSON file
    with ``fx, fy, cx, cy`` or a ``K`` matrix. Raises RuleError for a value outside the rules."""
    width, height = size
    if path.stat().st_size > 64 * 1024:
        raise RuleError(f"{path.name} is larger than 64 KiB; an intrinsics file holds nine numbers")
    text = path.read_text(encoding="utf-8", errors="strict")
    if path.suffix.lower() == ".json":
        try:
            data = json.loads(text)
        except ValueError as error:
            raise RuleError(f"{path.name} is not valid JSON: {error}")
        if isinstance(data, dict) and all(k in data for k in ("fx", "fy", "cx", "cy")):
            values = [float(data["fx"]), 0.0, float(data["cx"]), 0.0, float(data["fy"]), float(data["cy"]),
                      0.0, 0.0, 1.0]
        elif isinstance(data, dict) and "K" in data:
            values = _numbers(json.dumps(data["K"]))
        else:
            values = _numbers(json.dumps(data))
    else:
        values = _numbers(text)
    if len(values) != 9:
        raise RuleError(f"{path.name} holds {len(values)} numbers; the camera matrix needs 9 (3x3, row-major)")
    if not all(math.isfinite(v) for v in values):
        raise RuleError(f"{path.name} holds a number that is not finite")
    matrix = np.array(values, dtype=np.float64).reshape(3, 3)
    fx, fy, cx, cy = matrix[0, 0], matrix[1, 1], matrix[0, 2], matrix[1, 2]
    if fx <= 0 or fy <= 0:
        raise RuleError(f"{path.name} has focal lengths fx={fx:g}, fy={fy:g}; both must be greater than 0")
    if not (0 <= cx <= width and 0 <= cy <= height):
        raise RuleError(
            f"{path.name} puts the principal point at ({cx:g}, {cy:g}), outside the {width}x{height} frame")
    if not np.allclose(matrix[2], [0.0, 0.0, 1.0]) or abs(matrix[0, 1]) > 1e-6 * fx or matrix[1, 0] != 0:
        raise RuleError(f"{path.name} is not a pinhole camera matrix (last row must be 0 0 1, no skew)")
    return matrix


def valid_depth_mask(depth1: np.ndarray, depth2: np.ndarray) -> np.ndarray:
    return np.isfinite(depth1) & (depth1 > 0) & np.isfinite(depth2) & (depth2 > 0)


# --- sizing -----------------------------------------------------------------------------------------

def pixel_budget(free_gpu_bytes: int, precision: str) -> int:
    """The most pixels per frame the GPU's free memory fits, by the fitted memory line."""
    usable = free_gpu_bytes * BUDGET_MEMORY_SHARE - BUDGET_FIXED_BYTES
    if usable <= 0:
        return 0
    return int(usable / BUDGET_BYTES_PER_PIXEL.get(precision, BUDGET_BYTES_PER_PIXEL["fp32"]))


def downscale_size(width: int, height: int, budget_pixels: int) -> Tuple[int, int, float]:
    """(new width, new height, factor) that fits ``budget_pixels``; the factor is 1 when it already fits."""
    pixels = width * height
    if pixels <= budget_pixels or budget_pixels <= 0:
        return width, height, 1.0
    factor = math.sqrt(budget_pixels / pixels)
    new_width, new_height = max(1, int(width * factor)), max(1, int(height * factor))
    return new_width, new_height, new_width / width


def scale_intrinsics(matrix: np.ndarray, sx: float, sy: float) -> np.ndarray:
    """The camera matrix of an image resized by (sx, sy), with pixel centres kept aligned."""
    scaled = matrix.copy()
    scaled[0, 0] *= sx
    scaled[1, 1] *= sy
    scaled[0, 2] = (matrix[0, 2] + 0.5) * sx - 0.5
    scaled[1, 2] = (matrix[1, 2] + 0.5) * sy - 0.5
    return scaled


def _resize(array: np.ndarray, size: Tuple[int, int], nearest: bool) -> np.ndarray:
    import cv2  # noqa: PLC0415 - only the downscale path needs OpenCV
    interpolation = cv2.INTER_NEAREST if nearest else cv2.INTER_AREA
    return cv2.resize(array, size, interpolation=interpolation)


def load_frames(pair: PairFiles, options: dict, budget_pixels: Optional[int]) -> Frames:
    """Decodes and checks one pair. With ``budget_pixels`` set, a frame above it fails before it is
    decoded, unless DOWNSCALE_TO_FIT is on: then RGB is resized with area filtering, depth with nearest
    neighbour, and the camera matrix by the same factor."""
    width1, height1, _ = image_header(pair.rgb1)
    width2, height2, _ = image_header(pair.rgb2)
    if (width1, height1) != (width2, height2):
        raise RuleError(
            f"{pair.rgb1.name} is {width1}x{height1} and {pair.rgb2.name} is {width2}x{height2}; both frames "
            "must have one size")
    size = (width1, height1)
    if budget_pixels is not None and width1 * height1 > budget_pixels and not options["DOWNSCALE_TO_FIT"]:
        raise RuleError(
            f"{pair.rgb1.name} is {width1}x{height1} ({width1 * height1} pixels); this GPU's memory fits about "
            f"{budget_pixels} pixels per frame. Turn on DOWNSCALE_TO_FIT, or use an instance type with more "
            "GPU memory")
    intrinsics = load_intrinsics(pair.intrinsics, size)
    rgb1, rgb2 = load_rgb(pair.rgb1), load_rgb(pair.rgb2)
    units = options["DEPTH_PNG_UNITS_PER_METER"]
    depth1, depth2 = load_depth(pair.depth1, size, units), load_depth(pair.depth2, size, units)
    factor = 1.0
    if budget_pixels is not None:
        new_width, new_height, factor = downscale_size(width1, height1, budget_pixels)
        if factor < 1.0:
            rgb1 = _resize(rgb1, (new_width, new_height), nearest=False)
            rgb2 = _resize(rgb2, (new_width, new_height), nearest=False)
            depth1 = _resize(depth1, (new_width, new_height), nearest=True)
            depth2 = _resize(depth2, (new_width, new_height), nearest=True)
            intrinsics = scale_intrinsics(intrinsics, new_width / width1, new_height / height1)
    valid = valid_depth_mask(depth1, depth2)
    fraction = float(valid.mean()) if valid.size else 0.0
    if fraction < MIN_VALID_DEPTH_FRACTION:
        raise RuleError(
            f"{pair.depth1.name} and {pair.depth2.name} have valid depth at {fraction:.2%} of the pixels, under "
            f"the {MIN_VALID_DEPTH_FRACTION:.0%} a run needs; check DEPTH_PNG_UNITS_PER_METER and the depth files")
    return Frames(rgb1=rgb1, rgb2=rgb2, depth1=depth1, depth2=depth2, intrinsics=intrinsics,
                  valid_fraction=fraction, downscale_factor=factor, original_size=size)


def stem_of(filename: str) -> str:
    """The output stem of an input file name: its name without the extension."""
    return posixpath.splitext(posixpath.basename(filename))[0] or "sceneflow"
