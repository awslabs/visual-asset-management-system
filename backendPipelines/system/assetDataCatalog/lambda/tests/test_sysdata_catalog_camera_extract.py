#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Camera topics of db3 and MCAP bags to an image set: names, thumbnails, caps, reruns and hostile bags."""

import hashlib
import io
import json
import os

import numpy as np
import pytest
from PIL import Image

import catalogCameraExtract as camera
import catalogExtract
from sysdata_catalog_camera_fixtures import (COMPRESSED, IMAGE, SECOND, compressed_message, db3_of, gradient_rgb,
                                             image_message, mcap_bag, png_bytes, png_with_declared_size)
from sysdata_catalog_db3_fixtures import string_cdr

pytestmark = pytest.mark.unit

ROOT = "ros2-camera/rec/a_0"


def rgb_frame(seed=0, w=8, h=6):
    scene = (gradient_rgb(w, h).astype(np.int32) + seed) % 256
    return image_message(w, h, "rgb8", scene.astype(np.uint8).tobytes(), step=w * 3)


def mono_frame(w=4, h=4, fill=9):
    return image_message(w, h, "mono8", bytes([fill]) * (w * h), step=w)


def bag(kind, topics):
    data = db3_of(topics) if kind == "db3" else mcap_bag(topics)
    return data


@pytest.fixture(params=["db3", "mcap"])
def kind(request):
    return request.param


def run(tmp_path, kind, topics, limits=None, sink=None, root=ROOT):
    path = tmp_path / ("bag." + kind)
    path.write_bytes(bag(kind, topics))
    sink = sink if sink is not None else camera.MemorySink()
    report = camera.extract_camera_images(str(path), path.stat().st_size, kind, sink, root,
                                          limits or camera.CameraLimits())
    return report, sink


def three_topics():
    return [("/camera/front", IMAGE, [(10 * SECOND + i, rgb_frame(i)) for i in range(3)]),
            ("/camera/depth", IMAGE, [(20 * SECOND, image_message(4, 2, "16UC1", bytes(16), step=8))]),
            ("/camera/jpeg", COMPRESSED, [(30 * SECOND, compressed_message("png", png_bytes(gradient_rgb(9, 9))))]),
            ("/chatter", "std_msgs/msg/String", [(1, string_cdr("hello"))])]


def test_every_camera_topic_gets_named_frames_a_thumbnail_and_a_report(tmp_path, kind):
    report, sink = run(tmp_path, kind, three_topics())
    assert report["status"] == "complete" and report["stopReason"] is None and report["framesWritten"] == 5
    front = camera.topic_directory("/camera/front")
    names = sorted(sink.objects)
    assert "%s/%s/frame_%019d_000000.png" % (ROOT, front, 10 * SECOND) in names
    assert "%s/%s/frame_%019d_000002.png" % (ROOT, front, 10 * SECOND + 2) in names
    assert "%s/%s/thumbnail.png" % (ROOT, front) in names
    assert ROOT + "/" + camera.REPORT_NAME in names
    assert not any("chatter" in name for name in names)
    assert len([n for n in names if n.endswith("thumbnail.png")]) == 3
    by_topic = {t["topic"]: t for t in report["topics"]}
    assert by_topic["/camera/front"]["frames"] == 3 and by_topic["/camera/front"]["firstTimeNs"] == 10 * SECOND
    assert json.loads(sink.objects[ROOT + "/" + camera.REPORT_NAME])["framesWritten"] == 5
    frame = Image.open(io.BytesIO(sink.objects["%s/%s/frame_%019d_000000.png" % (ROOT, front, 10 * SECOND)]))
    assert frame.size == (8, 6) and frame.mode == "RGB"


def test_a_rerun_writes_nothing_new_and_the_report_is_identical(tmp_path, kind):
    first_report, sink = run(tmp_path, kind, three_topics())
    puts = []
    original = sink.put
    sink.put = lambda key, data: (puts.append(key), original(key, data))[1]
    second_report, _ = run(tmp_path, kind, three_topics(), sink=sink)
    assert puts == [] and second_report["framesWritten"] == first_report["framesWritten"]
    assert second_report == first_report


def test_names_do_not_depend_on_the_caps(tmp_path, kind):
    _, wide = run(tmp_path, kind, three_topics())
    _, narrow = run(tmp_path, kind, three_topics(), limits=camera.CameraLimits(max_frames=2))
    assert {k for k in narrow.objects if "frame_" in k} <= {k for k in wide.objects if "frame_" in k}


def test_the_frame_cap_ends_the_run_with_its_reason_and_keeps_what_was_written(tmp_path, kind):
    report, sink = run(tmp_path, kind, three_topics(), limits=camera.CameraLimits(max_frames=2))
    assert (report["status"], report["stopReason"], report["framesWritten"]) == ("partial", "frameLimit", 2)
    assert len([k for k in sink.objects if "frame_" in k]) == 2


def test_the_byte_cap_ends_the_run_with_its_reason(tmp_path, kind):
    report, _ = run(tmp_path, kind, three_topics(), limits=camera.CameraLimits(max_bytes=8 * 6 * 3 + 10))
    assert (report["status"], report["stopReason"], report["framesWritten"]) == ("partial", "byteLimit", 1)
    assert report["decodedBytes"] == 8 * 6 * 3


def test_the_time_cap_ends_the_run_with_its_reason(tmp_path, kind, monkeypatch):
    ticks = iter(range(0, 10_000))
    monkeypatch.setattr(catalogExtract, "_clock", lambda: float(next(ticks)))
    report, _ = run(tmp_path, kind, three_topics(), limits=camera.CameraLimits(max_seconds=3))
    assert (report["status"], report["stopReason"]) == ("partial", "timeLimit")


def test_a_frame_over_the_pixel_cap_is_skipped_and_counted_and_the_run_goes_on(tmp_path, kind):
    topics = [("/cam", IMAGE, [(1, mono_frame(4, 4)), (2, mono_frame(40, 40)), (3, mono_frame(4, 4))])]
    report, sink = run(tmp_path, kind, topics, limits=camera.CameraLimits(max_pixels=100))
    assert report["status"] == "complete" and report["framesWritten"] == 2
    assert report["topics"][0]["skipped"] == {"pixelLimitExceeded": 1}
    assert [k.rsplit("/", 1)[1] for k in sorted(sink.objects) if "frame_" in k] == [
        "frame_%019d_000000.png" % 1, "frame_%019d_000002.png" % 3]


def test_hostile_frames_are_counted_by_reason_and_never_stop_the_run(tmp_path, kind):
    good = mono_frame()
    topics = [("/cam", IMAGE, [
        (1, good),
        (2, image_message(0, 4, "mono8", b"", step=0)),
        (3, image_message(2 ** 32 - 1, 2 ** 32 - 1, "rgb8", b"\x00" * 12, step=12)),
        (4, image_message(4, 4, "mono8", bytes(16), step=2)),
        (5, image_message(4, 4, "mono8", bytes(7), step=4)),
        (6, image_message(4, 4, "nv12", bytes(16), step=4)),
        (7, b"\x00\x01\x00\x00" + b"\xff" * 40),
        (8, good)]),
        ("/png", COMPRESSED, [(1, compressed_message("png", png_with_declared_size(60000, 60000))),
                              (2, compressed_message("jpeg", png_bytes(gradient_rgb(4, 4)))),
                              (3, compressed_message("png", png_bytes(gradient_rgb(4, 4))[:40]))])]
    report, _ = run(tmp_path, kind, topics)
    assert report["status"] == "complete" and report["framesWritten"] == 2
    by_topic = {t["topic"]: t for t in report["topics"]}
    assert by_topic["/cam"]["skipped"] == {"badDimensions": 1, "pixelLimitExceeded": 1, "badStep": 1,
                                           "truncatedData": 1, "unsupportedEncoding": 1, "messageUnreadable": 1}
    assert by_topic["/png"]["skipped"] == {"pixelLimitExceeded": 1, "formatMismatch": 1, "decodeFailed": 1}


HOSTILE_TOPICS = ["/../../etc/passwd", "/a/b/../c", "//", "/" + "x" * 400, "/caméra/ü/日本", "/with space/and\ttab",
                  "/nul\x00byte", "/CON", "/.", "/..", "/a/b", "/a_b", "/a b"]


def test_hostile_topic_names_never_leave_the_output_folder_or_collide(tmp_path):
    topics = [(name, IMAGE, [(1, mono_frame())]) for name in HOSTILE_TOPICS if "\x00" not in name]
    report, sink = run(tmp_path, "mcap", topics)
    assert report["framesWritten"] == len(topics)
    for key in sink.objects:
        assert key.startswith(ROOT + "/")
        parts = key.split("/")
        assert ".." not in parts and "." not in parts and "" not in parts
        assert all(len(part) <= 80 for part in parts[len(ROOT.split("/")):])
        assert all(c.isalnum() or c in "_-./" for c in key), key
    directories = {t["directory"] for t in report["topics"]}
    assert len(directories) == len(topics)


def test_topic_directory_and_output_root_are_safe_and_stable():
    assert camera.topic_directory("/a/b") != camera.topic_directory("/a_b") != camera.topic_directory("/a b")
    assert camera.topic_directory("/a/b") == camera.topic_directory("/a/b")
    assert camera.topic_directory("").startswith("topic-")
    assert camera.topic_directory("\ud800bad").startswith("bad-")
    assert camera.output_root_for("/rec/a_0.db3") == "ros2-camera/rec/a_0"
    assert camera.output_root_for("/rec/a_0.db3.zstd") == "ros2-camera/rec/a_0"
    assert camera.output_root_for("/../x/../y.mcap") == "ros2-camera/x/y"
    assert camera.output_root_for("/") == "ros2-camera/bag"
    assert len(camera.output_root_for("/" + "/".join(["d" * 200] * 20) + ".mcap")) <= camera.OUTPUT_ROOT_LIMIT


def test_more_camera_topics_than_the_bound_are_counted_not_written(tmp_path):
    topics = [("/c%02d" % i, IMAGE, [(1, mono_frame())]) for i in range(6)]
    report, _ = run(tmp_path, "mcap", topics, limits=camera.CameraLimits(max_topics=4))
    assert len(report["topics"]) == 4 and report["skipped"] == {"topicLimit": 2} and report["framesWritten"] == 4


def test_a_huge_frame_count_is_stopped_by_the_cap_with_bounded_work(tmp_path):
    messages = [(i + 1, mono_frame(2, 2)) for i in range(3000)]
    report, sink = run(tmp_path, "mcap", [("/cam", IMAGE, messages)], limits=camera.CameraLimits(max_frames=50))
    assert (report["status"], report["stopReason"], report["framesWritten"]) == ("partial", "frameLimit", 50)
    assert len(sink.objects) == 50 + 1 + 1


def test_a_corrupt_or_truncated_bag_fails_with_a_catalog_reason_and_still_reports(tmp_path, kind):
    data = bag(kind, three_topics())
    for name, content in (("trunc", data[:len(data) // 2]), ("noise", os.urandom(2000)), ("empty", b"")):
        path = tmp_path / (name + "." + kind)
        path.write_bytes(content)
        sink = camera.MemorySink()
        report = camera.extract_camera_images(str(path), len(content), kind, sink, ROOT, camera.CameraLimits())
        assert report["status"] == "failed", name
        assert report["failureReason"] in ("truncatedContainer", "unreadableFile", "unsupportedVariant",
                                           "emptyFile"), (name, report["failureReason"])
        assert ROOT + "/" + camera.REPORT_NAME in sink.objects


def test_a_bag_without_camera_topics_completes_with_nothing_written(tmp_path, kind):
    report, sink = run(tmp_path, kind, [("/chatter", "std_msgs/msg/String", [(1, string_cdr("x"))])])
    assert report["status"] == "complete" and report["framesWritten"] == 0 and report["topics"] == []
    assert list(sink.objects) == [ROOT + "/" + camera.REPORT_NAME]


def test_the_report_carries_counts_and_reason_codes_only(tmp_path):
    marker = b"PIXELMARKER" * 3
    frame = image_message(len(marker), 1, "mono8", marker, step=len(marker), frame_id="FRAMEIDMARKER")
    report, sink = run(tmp_path, "mcap", [("/cam", IMAGE, [(1, frame)])])
    text = sink.objects[ROOT + "/" + camera.REPORT_NAME]
    assert marker not in text and b"FRAMEIDMARKER" not in text
    assert set(report) == {"version", "status", "stopReason", "failureReason", "framesWritten", "decodedBytes",
                           "skipped", "limits", "topics"}


def test_a_message_with_a_negative_timestamp_is_skipped(tmp_path):
    topics = [("/cam", IMAGE, [(-5, mono_frame()), (5, mono_frame())])]
    report, _ = run(tmp_path, "db3", topics)
    assert report["framesWritten"] == 1 and report["topics"][0]["skipped"] == {"badTimestamp": 1}


def test_the_sha256_check_skips_only_an_identical_object():
    sink = camera.MemorySink()
    sink.put("k", b"one")
    assert sink.already_present("k", hashlib.sha256(b"one").hexdigest())
    assert not sink.already_present("k", hashlib.sha256(b"two").hexdigest())
    assert not sink.already_present("missing", "0" * 64)
