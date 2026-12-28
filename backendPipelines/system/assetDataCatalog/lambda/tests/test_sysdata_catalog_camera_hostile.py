#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Hostile camera bags under a memory limit: the address space of the extracting process is capped a fixed amount
above its post-import size, so any allocation sized from the file's claims fails the test instead of the host."""

import json
import os
import subprocess
import sys

import pytest

from sysdata_catalog_camera_fixtures import (COMPRESSED, IMAGE, compressed_message, db3_of, gradient_rgb,
                                             image_message, mcap_bag, png_bytes, png_with_declared_size)

pytestmark = pytest.mark.unit

CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sysdata_catalog_camera_child.py")
HEADROOM_MIB = 700


def run_child(tmp_path, kind, topics, max_pixels, headroom=HEADROOM_MIB):
    path = tmp_path / ("bag." + kind)
    path.write_bytes(db3_of(topics) if kind == "db3" else mcap_bag(topics))
    done = subprocess.run([sys.executable, CHILD, str(path), kind, str(max_pixels), str(headroom)],
                          capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("kind", ["db3", "mcap"])
def test_frames_that_claim_enormous_sizes_are_refused_without_allocating(tmp_path, kind):
    claims = [(i + 1, image_message(w, h, "rgb8", b"\x00" * 48, step=s)) for i, (w, h, s) in enumerate(
        [(2 ** 32 - 1, 2 ** 32 - 1, 2 ** 32 - 1), (1 << 20, 1 << 20, 3 << 20), (65536, 65536, 196608),
         (2 ** 31, 1, 2 ** 31), (1, 2 ** 31, 3), (46341, 46341, 139023)])]
    compressed_claims = [(i + 10, compressed_message("png", png_with_declared_size(60000 + i, 60000)))
                         for i in range(3)]
    outcome = run_child(tmp_path, kind, [("/cam", IMAGE, claims), ("/png", COMPRESSED, compressed_claims)], 4_000_000)
    assert outcome["memoryError"] is False and outcome["status"] == "complete" and outcome["frames"] == 0
    assert sum(outcome["skipped"]["/cam"].values()) == len(claims)
    assert outcome["skipped"]["/png"] == {"pixelLimitExceeded": 3}
    assert outcome["peakGrowthMiB"] < 250


@pytest.mark.parametrize("kind", ["db3", "mcap"])
def test_frames_at_the_cap_decode_inside_the_headroom(tmp_path, kind):
    side = 1500   # 2.25 million pixels, under a 4 million pixel cap
    scene = gradient_rgb(side, side)
    frames = [(1, image_message(side, side, "rgb8", scene.tobytes(), step=side * 3)),
              (2, image_message(side, side, "bayer_rggb8", scene[:, :, 0].tobytes(), step=side)),
              (3, image_message(side, side, "mono16", bytes(side * side * 2), step=side * 2))]
    compressed = [(4, compressed_message("png", png_bytes(scene)))]
    outcome = run_child(tmp_path, kind, [("/cam", IMAGE, frames), ("/png", COMPRESSED, compressed)], 4_000_000)
    assert outcome["memoryError"] is False and outcome["frames"] == 4
    assert outcome["peakGrowthMiB"] < HEADROOM_MIB


def test_the_limit_is_real_a_frame_that_needs_more_than_the_headroom_is_skipped_not_crashed(tmp_path):
    side = 1500
    frames = [(1, image_message(side, side, "rgb8", gradient_rgb(side, side).tobytes(), step=side * 3))]
    outcome = run_child(tmp_path, "mcap", [("/cam", IMAGE, frames)], 4_000_000, headroom=12)
    # Either the bag read or the frame buffer hits the ceiling: the run ends with a reason, the process survives.
    assert outcome["memoryError"] or outcome["frames"] == 0
    assert outcome.get("status") in (None, "failed") or outcome["skipped"]["/cam"] == {"outOfMemory": 1}
