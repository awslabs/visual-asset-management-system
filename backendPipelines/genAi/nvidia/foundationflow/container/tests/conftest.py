#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Pytest configuration for the NVIDIA FoundationFlow container tests.

The suites run on a CPU with numpy, Pillow and OpenCV and never import torch or the upstream package:
fixtures are generated in code (Pillow writes the PNGs, numpy the arrays, zipfile the bundles), so
nothing binary is committed.
"""

import io
import os
import sys
import zipfile

import numpy as np
import pytest
from PIL import Image

CONTAINER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONTAINER_DIR not in sys.path:
    sys.path.insert(0, CONTAINER_DIR)


def pytest_configure(config):
    config.addinivalue_line("markers", "unit: standalone unit test (no AWS calls)")


def png_bytes(array, mode=None):
    buffer = io.BytesIO()
    Image.fromarray(array, mode=mode).save(buffer, format="PNG")
    return buffer.getvalue()


def depth_png_bytes(depth_mm):
    """A 16-bit single-channel PNG of millimetre depth."""
    buffer = io.BytesIO()
    Image.fromarray(depth_mm.astype(np.uint16)).save(buffer, format="PNG")
    return buffer.getvalue()


def npy_bytes(array):
    buffer = io.BytesIO()
    np.save(buffer, array, allow_pickle=False)
    return buffer.getvalue()


def synthetic_pair(width=64, height=48):
    """Two textured frames and their millimetre depth: a plane at 2 m and a square at 1 m."""
    rng = np.random.default_rng(7)
    rgb = rng.integers(0, 255, size=(height, width, 3), dtype=np.uint8)
    depth = np.full((height, width), 2000, dtype=np.uint16)
    depth[10:30, 20:40] = 1000
    return rgb, rgb.copy(), depth, depth.copy()


K_TEXT = b"60 0 32\n0 60 24\n0 0 1\n"


def pair_members(width=64, height=48, depth_format="png"):
    rgb1, rgb2, depth1, depth2 = synthetic_pair(width, height)
    if depth_format == "npy":
        d1, d2 = npy_bytes(depth1.astype(np.float32) / 1000), npy_bytes(depth2.astype(np.float32) / 1000)
        names = ("depth1.npy", "depth2.npy")
    else:
        d1, d2 = depth_png_bytes(depth1), depth_png_bytes(depth2)
        names = ("depth1.png", "depth2.png")
    return {"rgb1.png": png_bytes(rgb1), "rgb2.png": png_bytes(rgb2), names[0]: d1, names[1]: d2, "K.txt": K_TEXT}


def write_zip(path, members, compression=zipfile.ZIP_DEFLATED):
    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return path


@pytest.fixture
def options():
    import sceneflow_rules
    return dict(sceneflow_rules.DEFAULT_OPTIONS)
