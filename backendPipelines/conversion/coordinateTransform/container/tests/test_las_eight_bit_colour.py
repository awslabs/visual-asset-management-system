# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""#1406: a LAS file that stores 8-bit colour in the 16-bit colour fields keeps its colours.

OpenDroneMap and several other tools write colour values from 0 to 255 in the LAS 16-bit fields. The
reader shifted every value right by 8 bits, which gives 0 for all of them, so the transformed cloud was
black. Whether a file is 8-bit is decided over the whole file (a dark chunk of 16-bit data must not read
as 8-bit). These tests write real LAS files with laspy and are skipped where it is not installed.
"""

import os
import sys

import numpy as np
import pytest

laspy = pytest.importorskip("laspy")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))

from coord_xform.config import ColorDepth, TransformConfig  # noqa: E402
from coord_xform.readers import LasReader  # noqa: E402

pytestmark = pytest.mark.unit


def _write(path, red, green, blue):
    header = laspy.LasHeader(point_format=2, version="1.2")
    header.scales = [0.01, 0.01, 0.01]
    las = laspy.LasData(header)
    count = len(red)
    las.x = np.arange(count, dtype=np.float64)
    las.y = np.arange(count, dtype=np.float64)
    las.z = np.zeros(count)
    las.red = np.asarray(red, dtype=np.uint16)
    las.green = np.asarray(green, dtype=np.uint16)
    las.blue = np.asarray(blue, dtype=np.uint16)
    las.write(str(path))
    return path


def _colours(path, chunk_size=1000, depth=None):
    reader = LasReader()
    if depth is not None:
        reader.colour_depth = ColorDepth.parse(depth)
    chunks = list(reader.read_chunks(path, chunk_size))
    return np.vstack([chunk.rgb for chunk in chunks])


def test_eight_bit_colour_in_the_sixteen_bit_fields_is_kept(tmp_path):
    red, green, blue = [0, 103, 253, 255], [10, 120, 200, 255], [1, 2, 3, 4]
    rgb = _colours(_write(tmp_path / "odm.las", red, green, blue))
    assert rgb.tolist() == [[0, 10, 1], [103, 120, 2], [253, 200, 3], [255, 255, 4]]


def test_sixteen_bit_colour_keeps_its_high_byte(tmp_path):
    rgb = _colours(_write(tmp_path / "wide.las", [0, 256, 65280, 65535], [0, 512, 32768, 65535], [0, 0, 1, 65535]))
    assert rgb.tolist() == [[0, 0, 0], [1, 2, 0], [255, 128, 0], [255, 255, 255]]


def test_the_decision_is_made_over_the_whole_file_not_per_chunk(tmp_path):
    """The first chunk is all below 256 and the file holds 16-bit values later: it is 16-bit throughout."""
    red = [10, 20, 30, 40, 50000, 60000]
    rgb = _colours(_write(tmp_path / "mixed.las", red, red, red), chunk_size=3)
    assert rgb[:, 0].tolist() == [0, 0, 0, 0, 195, 234]


def test_an_8_bit_file_is_kept_across_chunks(tmp_path):
    red = list(range(0, 250, 25))
    rgb = _colours(_write(tmp_path / "chunks.las", red, red, red), chunk_size=3)
    assert rgb[:, 0].tolist() == red


def test_the_written_colours_read_back_the_same(tmp_path):
    """The writer scales 8-bit values by 256, which the next read takes as 16-bit and shifts back."""
    first = _colours(_write(tmp_path / "in.las", [0, 103, 255], [0, 50, 255], [0, 7, 255]))
    again = _write(tmp_path / "out.las", first[:, 0].astype(np.uint16) * 256, first[:, 1].astype(np.uint16) * 256,
                   first[:, 2].astype(np.uint16) * 256)
    assert _colours(again).tolist() == first.tolist()


# --- colorDepth (#1406, review D2): the setting that tells a dark 16-bit file from an 8-bit one ---

DARK_16_BIT = [0, 40, 127, 255]  # a very dark 16-bit scan: every value is 255 or below


def test_auto_reads_a_very_dark_16_bit_file_as_8_bit(tmp_path):
    """The documented limit of `auto`: values alone cannot tell the two apart."""
    path = _write(tmp_path / "dark.las", DARK_16_BIT, DARK_16_BIT, DARK_16_BIT)
    assert _colours(path)[:, 0].tolist() == DARK_16_BIT
    assert _colours(path, depth="auto")[:, 0].tolist() == DARK_16_BIT


def test_16_keeps_a_very_dark_16_bit_file_dark(tmp_path):
    """`16` never rescales: the high byte of each value is kept, which is 0 for all of these."""
    path = _write(tmp_path / "dark.las", DARK_16_BIT, DARK_16_BIT, DARK_16_BIT)
    assert _colours(path, depth="16")[:, 0].tolist() == [0, 0, 0, 0]


def test_8_always_treats_the_values_as_8_bit(tmp_path):
    """`8` on a file with values above 255 clips each value to 255 (it never wraps to the low byte)."""
    path = _write(tmp_path / "wide.las", [0, 256, 65280, 65535], [0, 0, 0, 0], [0, 0, 0, 0])
    assert _colours(path, depth="8")[:, 0].tolist() == [0, 255, 255, 255]
    assert _colours(path, depth="auto")[:, 0].tolist() == [0, 1, 255, 255]


def test_an_explicit_depth_skips_the_detection_pass(tmp_path, monkeypatch):
    import coord_xform.readers as readers

    def _never(*args, **kwargs):
        raise AssertionError("an explicit colorDepth must not read the file to decide")

    monkeypatch.setattr(readers, "_las_colour_is_eight_bit", _never)
    path = _write(tmp_path / "dark.las", DARK_16_BIT, DARK_16_BIT, DARK_16_BIT)
    assert _colours(path, depth="8")[:, 0].tolist() == DARK_16_BIT
    assert _colours(path, depth="16")[:, 0].tolist() == [0, 0, 0, 0]


@pytest.mark.parametrize("value, expected", [
    (None, ColorDepth.AUTO), ("", ColorDepth.AUTO), ("auto", ColorDepth.AUTO), (" AUTO ", ColorDepth.AUTO),
    (8, ColorDepth.EIGHT), ("8", ColorDepth.EIGHT), (16, ColorDepth.SIXTEEN), ("16", ColorDepth.SIXTEEN),
])
def test_color_depth_values(value, expected):
    assert ColorDepth.parse(value) is expected


@pytest.mark.parametrize("value", ["12", "8bit", 32, True, "sixteen", 0])
def test_an_unknown_color_depth_is_refused(value):
    with pytest.raises(ValueError, match="colorDepth must be auto, 8 or 16"):
        ColorDepth.parse(value)


def test_the_default_is_auto():
    assert TransformConfig().color_depth is ColorDepth.AUTO
    assert LasReader().colour_depth is ColorDepth.AUTO
