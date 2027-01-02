#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The LAS files the web playback tests read (``lasFixtures.testdata.ts``) still match what the point cloud job's own
writer (``ros2PointCloud.write_las``) produces: the same header (scale, offset, bounds, counts) and the same quantised
x, y, z of every record. If the writer changes, this fails and the fixture is regenerated."""

import base64
import re
from pathlib import Path

import pytest

import ros2PointCloud as pc

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).resolve().parents[5] / "web/src/addons/assetDataCatalog/playback/lasFixtures.testdata.ts"
HEADER_BYTES = 227


def _fixture():
    text = FIXTURE.read_text()
    points = [tuple(float(v) for v in row.split(",")) for row in re.findall(r"\[([-\d.,\s]+)\],", text.split("export const LAS_PLAIN")[0])]
    plain = base64.b64decode(re.search(r'LAS_PLAIN_BASE64 =\s*"([^"]+)"', text).group(1))
    colour = base64.b64decode(re.search(r'LAS_COLOUR_BASE64 =\s*"([^"]+)"', text).group(1))
    return points, plain, colour


def _written(tmp_path, points, with_colour):
    cloud = pc.Cloud()
    for x, y, z in points:
        cloud.xyz.extend((x, y, z))
        cloud.intensity.append(0.0)
        if with_colour:
            cloud.rgb.extend((0, 0, 0))
    cloud.has_color = with_colour
    path = tmp_path / "w.las"
    pc.write_las(str(path), cloud)
    return path.read_bytes()


@pytest.mark.parametrize("with_colour", [False, True])
def test_the_web_fixture_matches_the_writers_header_and_coordinates(tmp_path, with_colour):
    points, plain, colour = _fixture()
    assert len(points) == 4
    fixture = colour if with_colour else plain
    written = _written(tmp_path, points, with_colour)
    record = 26 if with_colour else 20
    assert len(fixture) == len(written) == HEADER_BYTES + 4 * record
    assert fixture[:HEADER_BYTES] == written[:HEADER_BYTES]
    for index in range(4):
        start = HEADER_BYTES + index * record
        assert fixture[start:start + 12] == written[start:start + 12]
