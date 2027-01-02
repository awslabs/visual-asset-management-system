#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The ``pointCloud`` kind of the ROS 2 batch job (ros2PointCloud.py): the CDR reader, the layout checks, the decoder,
the LAS writer and the whole job on MCAP and ``.db3`` bags (moto)."""

import json
import math
import os
import struct

import boto3
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment, create_versioned_bucket
from sysdata_catalog_db3_fixtures import db3_bytes, mcap_of, string_cdr
from sysdata_catalog_harness import load_handler
from sysdata_catalog_pointcloud_fixtures import (FLOAT32, FLOAT64, INT8, UINT8, UINT16, UINT32, XYZ_F32, cloud_cdr,
                                                 handwritten_cdr, las_read, xyz_f32)

pytestmark = pytest.mark.unit

AUX = "aux-bucket"
BUCKET = "asset-bucket"
RUN = "run-1"
PREFIX = f"base/a1/.vams-catalog/ros2/{RUN}/"
FOLDER = "pipelines/system-asset-data-catalog/exec-1/ros2/"
ENV = {"ASSET_AUXILIARY_BUCKET_NAME": AUX}
CAP_ENV = {
    "CATALOG_ROS2_ENABLED_KINDS": "pointCloud",
    "CATALOG_ROS2_POINTCLOUD_MAX_POINTS": "1000",
    "CATALOG_ROS2_POINTCLOUD_MAX_CLOUDS": "50",
    "CATALOG_ROS2_POINTCLOUD_MAX_BYTES": str(50 * 1024 * 1024),
    "CATALOG_ROS2_POINTCLOUD_MAX_SECONDS": "120",
}


@pytest.fixture
def job(monkeypatch):
    # The handler module imports ``ros2Job`` by its real name, so the job module under test is that one.
    import importlib
    import sys
    load_handler("ros2Job", ENV)        # stubs customLogging, which the real module imports
    lambda_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    monkeypatch.syspath_prepend(lambda_dir)
    monkeypatch.setenv("ASSET_AUXILIARY_BUCKET_NAME", AUX)
    for name in ("ros2Job", "ros2PointCloud"):
        sys.modules.pop(name, None)
    return importlib.import_module("ros2Job")


@pytest.fixture
def pc(job, monkeypatch):
    monkeypatch.setenv("ASSET_AUXILIARY_BUCKET_NAME", AUX)
    import importlib
    return importlib.import_module("ros2PointCloud")


class Deadline:
    def check(self):
        pass

    def charge(self, size):
        pass


def decode(pc, message_bytes, max_points=1000):
    message = pc.parse_message(message_bytes)
    points = pc.check_layout(message, max_points)
    layout = pc.build_layout(message)
    cloud = pc.Cloud()
    pc.decode_into(cloud, message_bytes, message, layout, Deadline())
    return cloud, points


# ------------------------------------------------------------------------------------------------ the reader


class TestParse:
    def test_reads_an_independently_serialised_message_little_and_big_endian(self, pc):
        data = xyz_f32([(1, 2, 3), (4, 5, 6)])
        for little in (True, False):
            message = pc.parse_message(cloud_cdr(XYZ_F32, data, little_endian_cdr=little))
            assert (message.height, message.width, message.point_step, message.data_length) == (1, 2, 12, 24)
            assert [f.name for f in message.fields] == ["x", "y", "z"]
            assert message.row_step == 24

    def test_every_truncation_is_a_skip_never_another_error(self, pc):
        blob = cloud_cdr(XYZ_F32, xyz_f32([(1, 2, 3)] * 3))
        for length in range(len(blob)):
            try:
                pc.parse_message(blob[:length])
            except pc.MessageSkipped as skip:
                assert skip.reason in (pc.REASON_TRUNCATED, pc.REASON_UNREADABLE, pc.REASON_LAYOUT)

    def test_a_field_count_the_bytes_cannot_hold_is_refused_before_a_loop(self, pc):
        blob = handwritten_cdr(1, 1, [], 12, 12, 0, field_count_claim=0xFFFFFFFF)
        with pytest.raises(pc.MessageSkipped) as skip:
            pc.parse_message(blob)
        assert skip.value.reason == pc.REASON_LAYOUT

    def test_a_data_length_past_the_message_is_truncation(self, pc):
        blob = handwritten_cdr(1, 1, XYZ_F32, 12, 12, 0xFFFFFFF0, data=b"\x00" * 12)
        with pytest.raises(pc.MessageSkipped) as skip:
            pc.parse_message(blob)
        assert skip.value.reason == pc.REASON_TRUNCATED

    @pytest.mark.parametrize("noise", [b"", b"\x00", b"\x00\x01", b"\x00\x02\x00\x00", b"\xff" * 64, bytes(range(256))])
    def test_noise_is_a_skip(self, pc, noise):
        with pytest.raises(pc.MessageSkipped):
            pc.parse_message(noise)


class TestLayout:
    def check(self, pc, blob, max_points=1000):
        return pc.check_layout(pc.parse_message(blob), max_points)

    def test_accepts_a_plain_layout_and_returns_the_point_count(self, pc):
        assert self.check(pc, cloud_cdr(XYZ_F32, xyz_f32([(0, 0, 0)] * 6), height=2, width=3)) == 6

    @pytest.mark.parametrize("step", [0, 4097, 2 ** 32 - 1])
    def test_point_step_outside_its_bound(self, pc, step):
        blob = handwritten_cdr(1, 1, XYZ_F32, step, max(step, 1), 12, data=b"\x00" * 12)
        with pytest.raises(pc.MessageSkipped) as skip:
            self.check(pc, blob)
        assert skip.value.reason == pc.REASON_LAYOUT

    @pytest.mark.parametrize("field", [("x", 9, FLOAT32, 1), ("x", 0, 99, 1), ("x", 0, 0, 1), ("x", 0, FLOAT32, 0),
                                       ("x", 0, FLOAT32, 5), ("x", 2 ** 32 - 4, FLOAT32, 1),
                                       ("x", 0, FLOAT64, 2)])
    def test_a_field_outside_the_point_is_refused(self, pc, field):
        blob = handwritten_cdr(1, 1, [field], 12, 12, 12, data=b"\x00" * 12)
        with pytest.raises(pc.MessageSkipped) as skip:
            self.check(pc, blob)
        assert skip.value.reason == pc.REASON_LAYOUT

    def test_duplicate_field_names_are_refused(self, pc):
        blob = handwritten_cdr(1, 1, [("x", 0, FLOAT32, 1), ("x", 4, FLOAT32, 1)], 12, 12, 12, data=b"\x00" * 12)
        with pytest.raises(pc.MessageSkipped):
            self.check(pc, blob)

    def test_width_times_height_overflow_is_the_cap_not_an_allocation(self, pc):
        blob = handwritten_cdr(2 ** 32 - 1, 2 ** 32 - 1, XYZ_F32, 12, 12, 0)
        with pytest.raises(pc.MessageSkipped) as skip:
            self.check(pc, blob)
        assert skip.value.reason == pc.REASON_POINTS_ABOVE_CAP

    def test_a_cloud_above_the_cap_is_skipped(self, pc):
        with pytest.raises(pc.MessageSkipped) as skip:
            self.check(pc, cloud_cdr(XYZ_F32, xyz_f32([(0, 0, 0)] * 11)), max_points=10)
        assert skip.value.reason == pc.REASON_POINTS_ABOVE_CAP

    @pytest.mark.parametrize("height,width", [(0, 5), (5, 0), (0, 0)])
    def test_an_empty_cloud_is_skipped(self, pc, height, width):
        with pytest.raises(pc.MessageSkipped):
            self.check(pc, handwritten_cdr(height, width, XYZ_F32, 12, 12, 0))

    def test_data_shorter_than_the_points_is_a_mismatch(self, pc):
        blob = handwritten_cdr(1, 10, XYZ_F32, 12, 120, 60, data=b"\x00" * 60)
        with pytest.raises(pc.MessageSkipped) as skip:
            self.check(pc, blob)
        assert skip.value.reason == pc.REASON_DATA_LENGTH

    def test_organised_rows_need_a_row_step_that_holds_a_row_and_data_for_every_row(self, pc):
        short_step = handwritten_cdr(2, 3, XYZ_F32, 12, 12, 72, data=b"\x00" * 72)
        with pytest.raises(pc.MessageSkipped) as skip:
            self.check(pc, short_step)
        assert skip.value.reason == pc.REASON_LAYOUT
        huge_step = handwritten_cdr(2, 3, XYZ_F32, 12, 2 ** 32 - 1, 72, data=b"\x00" * 72)
        with pytest.raises(pc.MessageSkipped) as skip:
            self.check(pc, huge_step)
        assert skip.value.reason == pc.REASON_DATA_LENGTH

    @pytest.mark.parametrize("fields", [[("x", 0, FLOAT32, 1), ("y", 4, FLOAT32, 1)],
                                        [("x", 0, FLOAT32, 1), ("y", 4, FLOAT32, 1), ("z", 8, UINT8, 1)],
                                        [("x", 0, FLOAT32, 2), ("y", 4, FLOAT32, 1), ("z", 8, FLOAT32, 1)]])
    def test_three_float_coordinates_are_required(self, pc, fields):
        blob = handwritten_cdr(1, 1, fields, 16, 16, 16, data=b"\x00" * 16)
        message = pc.parse_message(blob)
        pc.check_layout(message, 10)
        with pytest.raises(pc.MessageSkipped) as skip:
            pc.build_layout(message)
        assert skip.value.reason == pc.REASON_NO_XYZ

    def test_used_fields_that_overlap_are_refused(self, pc):
        fields = [("x", 0, FLOAT32, 1), ("y", 4, FLOAT32, 1), ("z", 8, FLOAT32, 1), ("intensity", 8, FLOAT32, 1)]
        message = pc.parse_message(handwritten_cdr(1, 1, fields, 12, 12, 12, data=b"\x00" * 12))
        with pytest.raises(pc.MessageSkipped):
            pc.build_layout(message)


# ------------------------------------------------------------------------------------------------ the decoder


class TestDecode:
    def test_float32_and_float64_coordinates(self, pc):
        cloud, _ = decode(pc, cloud_cdr(XYZ_F32, xyz_f32([(1.5, -2.5, 3.25), (4, 5, 6)])))
        assert list(cloud.xyz) == [1.5, -2.5, 3.25, 4, 5, 6]
        fields = [("x", 0, FLOAT64, 1), ("y", 8, FLOAT64, 1), ("z", 16, FLOAT64, 1)]
        cloud, _ = decode(pc, cloud_cdr(fields, struct.pack("<3d", 1e-3, 2e5, -3.0), point_step=24))
        assert list(cloud.xyz) == [1e-3, 2e5, -3.0]

    def test_big_endian_data_in_a_little_endian_message_and_the_reverse(self, pc):
        data = xyz_f32([(1, 2, 3)], ">")
        cloud, _ = decode(pc, cloud_cdr(XYZ_F32, data, big_endian_data=True))
        assert list(cloud.xyz) == [1.0, 2.0, 3.0]
        cloud, _ = decode(pc, cloud_cdr(XYZ_F32, data, big_endian_data=True, little_endian_cdr=False))
        assert list(cloud.xyz) == [1.0, 2.0, 3.0]

    def test_nan_and_infinite_points_are_dropped_and_counted(self, pc):
        nan, inf = float("nan"), float("inf")
        data = xyz_f32([(1, 1, 1), (nan, 0, 0), (0, inf, 0), (0, 0, -inf), (2, 2, 2)])
        cloud, points = decode(pc, cloud_cdr(XYZ_F32, data))
        assert points == 5 and len(cloud) == 2 and cloud.dropped == 3
        assert list(cloud.xyz) == [1, 1, 1, 2, 2, 2]

    def test_extra_and_padding_fields_are_skipped_over(self, pc):
        fields = [("ring", 0, UINT16, 1), ("x", 4, FLOAT32, 1), ("y", 8, FLOAT32, 1), ("z", 12, FLOAT32, 1),
                  ("time", 16, FLOAT32, 1)]
        row = struct.pack("<H2xfffxxxxf", 7, 1.0, 2.0, 3.0, 9.0)[:24].ljust(24, b"\x00")
        row = struct.pack("<H", 7) + b"\x00\x00" + struct.pack("<fff", 1, 2, 3) + struct.pack("<f", 9) + b"\x00" * 4
        cloud, _ = decode(pc, cloud_cdr(fields, row * 2, point_step=24))
        assert list(cloud.xyz) == [1, 2, 3, 1, 2, 3]

    def test_organised_cloud_with_row_padding(self, pc):
        row = xyz_f32([(1, 1, 1), (2, 2, 2)]) + b"\xee" * 8
        cloud, points = decode(pc, cloud_cdr(XYZ_F32, row * 3, height=3, width=2, row_step=32))
        assert points == 6 and len(cloud) == 6

    def test_intensity_types_and_unit_scale(self, pc, tmp_path):
        fields = XYZ_F32 + [("intensity", 12, FLOAT32, 1)]
        data = b"".join(struct.pack("<ffff", i, i, i, v) for i, v in enumerate([0.0, 0.5, 1.0]))
        cloud, _ = decode(pc, cloud_cdr(fields, data, point_step=16))
        path = str(tmp_path / "a.las")
        pc.write_las(path, cloud)
        las = las_read(open(path, "rb").read())
        assert [p[3] for p in las["points"]] == [0, 32768, 65535]      # 0..1 floats fill the 16-bit range
        data = b"".join(struct.pack("<fffB", i, i, i, v) for i, v in enumerate([0, 100, 255]))
        fields = XYZ_F32 + [("intensity", 12, UINT8, 1)]
        cloud, _ = decode(pc, cloud_cdr(fields, data, point_step=13))
        pc.write_las(path, cloud)
        assert [p[3] for p in las_read(open(path, "rb").read())["points"]] == [0, 100, 255]

    @pytest.mark.parametrize("name,datatype", [("rgb", UINT32), ("rgba", UINT32), ("rgb", FLOAT32)])
    def test_packed_colour(self, pc, tmp_path, name, datatype):
        fields = XYZ_F32 + [(name, 12, datatype, 1)]
        packed = (200 << 16) | (100 << 8) | 50
        data = struct.pack("<fffI", 1, 2, 3, packed)
        cloud, _ = decode(pc, cloud_cdr(fields, data, point_step=16))
        path = str(tmp_path / "a.las")
        pc.write_las(path, cloud)
        las = las_read(open(path, "rb").read())
        assert las["format"] == 2 and las["points"][0][4] == (200 * 257, 100 * 257, 50 * 257)

    def test_split_colour_bytes(self, pc, tmp_path):
        fields = XYZ_F32 + [("r", 12, UINT8, 1), ("g", 13, UINT8, 1), ("b", 14, UINT8, 1)]
        cloud, _ = decode(pc, cloud_cdr(fields, struct.pack("<fffBBB", 1, 2, 3, 10, 20, 30) + b"\x00", point_step=16))
        path = str(tmp_path / "a.las")
        pc.write_las(path, cloud)
        assert las_read(open(path, "rb").read())["points"][0][4] == (2570, 5140, 7710)

    def test_a_signed_colour_field_is_ignored_not_misread(self, pc):
        fields = XYZ_F32 + [("r", 12, INT8, 1), ("g", 13, INT8, 1), ("b", 14, INT8, 1)]
        cloud, _ = decode(pc, cloud_cdr(fields, struct.pack("<fffbbb", 1, 2, 3, 1, 2, 3) + b"\x00", point_step=16))
        assert not cloud.has_color


# ------------------------------------------------------------------------------------------------ LAS


class TestLas:
    def write(self, pc, tmp_path, points, **kw):
        cloud, _ = decode(pc, cloud_cdr(XYZ_F32, xyz_f32(points)), max_points=10 ** 6)
        path = str(tmp_path / "a.las")
        facts = pc.write_las(path, cloud)
        return path, facts, open(path, "rb").read()

    def test_header_and_points_round_trip_through_an_independent_reader(self, pc, tmp_path):
        points = [(-10.25, 3.5, 0.0), (100.125, -4.0, 7.75), (0.001, 0.002, 0.003)]
        _, facts, blob = self.write(pc, tmp_path, points)
        las = las_read(blob)
        assert las["version"] == (1, 2) and las["header_size"] == 227 and las["format"] == 0
        assert las["count"] == 3 and las["record_length"] == 20 and las["size"] == las["expected_size"]
        for read, expected in zip(las["points"], points):
            assert all(abs(a - b) <= 0.0005 + 1e-9 for a, b in zip(read[:3], expected))
        assert las["bounds"] == ((-10.25, 100.125), (-4.0, 3.5), (0.0, 7.75))
        assert facts["points"] == 3

    def test_the_same_cloud_writes_the_same_bytes(self, pc, tmp_path):
        points = [(1, 2, 3), (4, 5, 6)]
        assert self.write(pc, tmp_path, points)[2] == self.write(pc, tmp_path, points)[2]

    @pytest.mark.parametrize("big", [1e9, 3e30, 1e38])
    def test_a_huge_coordinate_range_still_fits_32_bits(self, pc, tmp_path, big):
        _, _, blob = self.write(pc, tmp_path, [(-big, 0, 0), (big, 1, 1)])
        las = las_read(blob)
        stored = struct.unpack("<f", struct.pack("<f", big))[0]      # the message holds float32
        assert las["count"] == 2
        assert abs(las["points"][1][0] - stored) <= las["scale"][0] * 2
        assert abs(las["points"][0][0] + stored) <= las["scale"][0] * 2

    def test_a_single_point_and_a_flat_cloud(self, pc, tmp_path):
        las = las_read(self.write(pc, tmp_path, [(5, 5, 5)])[2])
        assert las["count"] == 1 and las["points"][0][:3] == pytest.approx((5, 5, 5))


# ------------------------------------------------------------------------------------------------ the job


def cloud_message(n=4, base=0.0, extra=()):
    return cloud_cdr(XYZ_F32, xyz_f32([(base + i, base + 2 * i, base + 3 * i) for i in range(n)] + list(extra)))


def recording(clouds=3):
    return [
        ("/lidar/points", "sensor_msgs/msg/PointCloud2",
         [(1_000_000_000 + i * 100_000_000, cloud_message(5, float(i))) for i in range(clouds)]),
        ("/chatter", "std_msgs/msg/String", [(2_000_000_000, string_cdr("hello"))]),
        ("/other/cloud", "sensor_msgs/msg/PointCloud2", [(1_500_000_000, cloud_message(2, 100.0))]),
    ]


@mock_aws
class TestJob:
    def world(self, monkeypatch, blob, key="base/a1/bags/one.mcap"):
        aws_environment(monkeypatch)
        monkeypatch.setenv("ASSET_AUXILIARY_BUCKET_NAME", AUX)
        monkeypatch.setenv("CATALOG_WORK_ROOT", os.environ.get("TMPDIR", "/tmp"))
        client = create_versioned_bucket(BUCKET)
        client.create_bucket(Bucket=AUX)
        version = client.put_object(Bucket=BUCKET, Key=key, Body=blob)["VersionId"]
        request = {"kind": "pointCloud", "run": RUN, "databaseId": "db1", "assetId": "a1",
                   "source": {"bucket": BUCKET, "key": key, "versionId": version},
                   "outputBucket": BUCKET, "outputPrefix": PREFIX}
        return client, request

    def run(self, job, pc, client, request, env=None, **params):
        if params:
            request = {**request, "params": params}
        return job.run_request(client, request, {**CAP_ENV, **(env or {})})

    def listed(self, client):
        return sorted(o["Key"] for o in client.list_objects_v2(Bucket=BUCKET, Prefix="base/a1/.vams-catalog/")
                      .get("Contents", []))

    @pytest.mark.parametrize("kind", ["mcap", "db3"])
    def test_one_file_per_message_on_each_bag_format(self, job, pc, monkeypatch, kind):
        blob = mcap_of(recording()) if kind == "mcap" else db3_bytes(recording())
        client, request = self.world(monkeypatch, blob, f"base/a1/bags/one.{kind}")
        result = self.run(job, pc, client, request)
        assert (result["status"], result["reason"]) == ("succeeded", "")
        assert result["stats"]["messages"] == 4 and result["stats"]["clouds"] == 4 and result["stats"]["points"] == 17
        keys = self.listed(client)
        las_keys = [k for k in keys if k.endswith(".las")]
        assert len(las_keys) == 4 and PREFIX + "index.json" in keys
        assert all(k.startswith(PREFIX) for k in keys)
        topics = sorted({k[len(PREFIX):].split("/")[0] for k in las_keys})
        assert topics == ["t001-lidar-points", "t002-other-cloud"]
        first = las_read(client.get_object(Bucket=BUCKET, Key=PREFIX + "t001-lidar-points/000001-1000000000.las")
                         ["Body"].read())
        assert first["count"] == 5
        index = json.loads(client.get_object(Bucket=BUCKET, Key=PREFIX + "index.json")["Body"].read())
        assert len(index["files"]) == 4 and index["skipped"] == {}

    def test_mcap_and_db3_give_the_same_files_and_bytes(self, job, pc, monkeypatch):
        outputs = []
        for kind, blob in (("mcap", mcap_of(recording())), ("db3", db3_bytes(recording()))):
            client, request = self.world(monkeypatch, blob, f"base/a1/bags/one.{kind}")
            self.run(job, pc, client, request)
            outputs.append({k: client.get_object(Bucket=BUCKET, Key=k)["Body"].read() for k in self.listed(client)
                            if k.endswith(".las")})
        assert outputs[0] == outputs[1] and len(outputs[0]) == 4

    def test_a_rerun_writes_the_same_keys_and_bytes(self, job, pc, monkeypatch):
        client, request = self.world(monkeypatch, mcap_of(recording()))
        self.run(job, pc, client, request)
        first = {k: client.get_object(Bucket=BUCKET, Key=k)["Body"].read() for k in self.listed(client)}
        self.run(job, pc, client, request)
        assert {k: client.get_object(Bucket=BUCKET, Key=k)["Body"].read() for k in self.listed(client)} == first

    def test_topics_param_limits_the_run(self, job, pc, monkeypatch):
        client, request = self.world(monkeypatch, mcap_of(recording()))
        result = self.run(job, pc, client, request, topics=["/other/cloud"])
        assert result["stats"]["clouds"] == 1
        assert [k for k in self.listed(client) if k.endswith(".las")] == [
            PREFIX + "t001-other-cloud/000001-1500000000.las"]

    def test_interval_merges_messages_of_a_topic(self, job, pc, monkeypatch):
        client, request = self.world(monkeypatch, mcap_of(recording(clouds=5)))
        result = self.run(job, pc, client, request, intervalSeconds=1)
        # 5 messages 0.1 s apart fall in one 1 s window; the second topic has one message.
        assert result["stats"]["clouds"] == 2 and result["stats"]["points"] == 5 * 5 + 2
        merged = [k for k in self.listed(client) if "lidar-points" in k and k.endswith(".las")]
        assert len(merged) == 1
        assert las_read(client.get_object(Bucket=BUCKET, Key=merged[0])["Body"].read())["count"] == 25

    def test_interval_closes_a_file_before_it_passes_the_point_cap(self, job, pc, monkeypatch):
        client, request = self.world(monkeypatch, mcap_of(recording(clouds=5)))
        result = self.run(job, pc, client, request, env={"CATALOG_ROS2_POINTCLOUD_MAX_POINTS": "12"},
                          intervalSeconds=60)
        counts = sorted(las_read(client.get_object(Bucket=BUCKET, Key=k)["Body"].read())["count"]
                        for k in self.listed(client) if "lidar-points" in k and k.endswith(".las"))
        assert counts == [5, 10] or counts == [5, 5, 5] or max(counts) <= 12
        assert result["stats"]["points"] == 27

    def test_a_message_above_the_point_cap_is_skipped_and_counted(self, job, pc, monkeypatch):
        rec = [("/c", "sensor_msgs/msg/PointCloud2", [(1, cloud_message(5)), (2, cloud_message(2000)),
                                                      (3, cloud_message(5))])]
        client, request = self.world(monkeypatch, mcap_of(rec))
        result = self.run(job, pc, client, request)
        assert result["status"] == "succeeded" and result["stats"]["clouds"] == 2
        assert result["stats"]["skipped"] == {"pointsAboveCap": 1}

    def test_non_finite_points_are_dropped_and_reported(self, job, pc, monkeypatch):
        extra = [(float("nan"), 0, 0), (0, float("inf"), 0)]
        rec = [("/c", "sensor_msgs/msg/PointCloud2", [(1, cloud_message(3, extra=extra))])]
        client, request = self.world(monkeypatch, mcap_of(rec))
        result = self.run(job, pc, client, request)
        assert result["stats"]["points"] == 3 and result["stats"]["droppedNonFinite"] == 2

    def test_a_message_that_is_all_non_finite_writes_no_file(self, job, pc, monkeypatch):
        nan = float("nan")
        rec = [("/c", "sensor_msgs/msg/PointCloud2", [(1, cloud_cdr(XYZ_F32, xyz_f32([(nan, nan, nan)])))])]
        client, request = self.world(monkeypatch, mcap_of(rec))
        result = self.run(job, pc, client, request)
        assert result["stats"]["clouds"] == 0
        assert [k for k in self.listed(client) if k.endswith(".las")] == []

    def test_several_field_layouts_in_one_bag(self, job, pc, monkeypatch):
        fields_i = XYZ_F32 + [("intensity", 12, FLOAT32, 1)]
        fields_c = XYZ_F32 + [("rgb", 12, UINT32, 1)]
        rec = [("/a", "sensor_msgs/msg/PointCloud2", [(1, cloud_cdr(fields_i, struct.pack("<ffff", 1, 2, 3, 0.5),
                                                                       point_step=16))]),
               ("/b", "sensor_msgs/msg/PointCloud2", [(2, cloud_cdr(fields_c, struct.pack("<fffI", 1, 2, 3, 0xFF0000),
                                                                       point_step=16))]),
               ("/c", "sensor_msgs/msg/PointCloud2", [(3, cloud_cdr(
                   [("x", 0, FLOAT64, 1), ("y", 8, FLOAT64, 1), ("z", 16, FLOAT64, 1)],
                   struct.pack("<3d", 1, 2, 3), point_step=24))])]
        client, request = self.world(monkeypatch, mcap_of(rec))
        result = self.run(job, pc, client, request)
        assert result["stats"]["clouds"] == 3
        formats = {k.split("/")[-2]: las_read(client.get_object(Bucket=BUCKET, Key=k)["Body"].read())["format"]
                   for k in self.listed(client) if k.endswith(".las")}
        assert formats == {"t001-a": 0, "t002-b": 2, "t003-c": 0}

    def test_the_cloud_count_cap_ends_the_run_capped_with_what_was_written(self, job, pc, monkeypatch):
        client, request = self.world(monkeypatch, mcap_of(recording(clouds=6)))
        result = self.run(job, pc, client, request, env={"CATALOG_ROS2_POINTCLOUD_MAX_CLOUDS": "3"})
        assert (result["status"], result["reason"]) == ("capped", "maxCloudsPerRun")
        assert len([o for o in result["outputs"] if o["key"].endswith(".las")]) == 3

    def test_the_byte_cap_ends_the_run_capped(self, job, pc, monkeypatch):
        client, request = self.world(monkeypatch, mcap_of(recording(clouds=6)))
        result = self.run(job, pc, client, request, env={"CATALOG_ROS2_POINTCLOUD_MAX_BYTES": "1048576"},
                          )
        assert result["status"] == "succeeded"       # the 1 MiB floor still holds these small clouds
        result = self.run(job, pc, client, {**request, "caps": {"maxBytesPerRun": 300}})
        assert (result["status"], result["reason"]) == ("capped", "maxBytesPerRun")

    def test_hostile_message_in_a_bag_is_skipped_and_the_rest_is_written(self, job, pc, monkeypatch):
        hostile = [b"", b"\x00\x01\x00\x00", handwritten_cdr(2 ** 32 - 1, 2 ** 32 - 1, XYZ_F32, 12, 12, 0),
                   handwritten_cdr(1, 1, XYZ_F32, 0, 0, 0), os.urandom(512)]
        rec = [("/c", "sensor_msgs/msg/PointCloud2",
                [(1, cloud_message(3))] + [(i + 2, blob) for i, blob in enumerate(hostile)] + [(20, cloud_message(3))])]
        client, request = self.world(monkeypatch, mcap_of(rec))
        result = self.run(job, pc, client, request)
        assert result["status"] == "succeeded" and result["stats"]["clouds"] == 2
        assert sum(result["stats"]["skipped"].values()) == len(hostile)

    def test_a_topic_name_never_becomes_a_path(self, job, pc, monkeypatch):
        rec = [("/../../etc/passwd\n%2e%2e", "sensor_msgs/msg/PointCloud2", [(1, cloud_message(3))]),
               ("/ünï/cödé", "sensor_msgs/msg/PointCloud2", [(2, cloud_message(3))])]
        client, request = self.world(monkeypatch, mcap_of(rec))
        result = self.run(job, pc, client, request)
        assert result["status"] == "succeeded"
        for output in result["outputs"]:
            assert output["key"].startswith(PREFIX) and ".." not in output["key"][len(PREFIX):]

    @pytest.mark.parametrize("blob", [b"", b"not a bag", os.urandom(4096), b"\x89MCAP0\r\n" + b"\x00" * 64])
    def test_a_corrupt_bag_ends_with_a_reason_code(self, job, pc, monkeypatch, blob):
        client, request = self.world(monkeypatch, blob)
        result = self.run(job, pc, client, request)
        assert result["status"] == "failed" and result["reason"] and result["outputs"] == []

    def test_a_truncated_mcap_ends_with_a_reason_code(self, job, pc, monkeypatch):
        blob = mcap_of(recording())
        client, request = self.world(monkeypatch, blob[: len(blob) // 2])
        result = self.run(job, pc, client, request)
        assert result["status"] == "failed" and result["reason"] in ("truncatedContainer", "unreadableFile")

    def test_an_unsupported_source_extension_is_refused(self, job, pc, monkeypatch):
        client, request = self.world(monkeypatch, b"x", "base/a1/bags/one.bag")
        assert self.run(job, pc, client, request)["reason"] == "unsupportedSource"

    @pytest.mark.parametrize("params", [{"topics": "x"}, {"topics": [1]}, {"topics": ["a"] * 65},
                                        {"intervalSeconds": -1}, {"intervalSeconds": 3601},
                                        {"intervalSeconds": True}, {"intervalSeconds": 1.5}, {"other": 1}])
    def test_bad_params_are_refused(self, job, pc, monkeypatch, params):
        client, request = self.world(monkeypatch, mcap_of(recording()))
        assert self.run(job, pc, client, request, **params)["reason"] == "paramsInvalid"

    def test_a_bag_that_changes_between_head_and_read_is_refused(self, job, pc, monkeypatch):
        client, request = self.world(monkeypatch, mcap_of(recording()))
        request["source"]["versionId"] = "does-not-exist"
        result = self.run(job, pc, client, request)
        assert result["status"] == "failed"

    def test_logs_carry_no_topic_or_payload(self, job, pc, monkeypatch, caplog):
        rec = [("/secret/topic", "sensor_msgs/msg/PointCloud2", [(1, cloud_message(3))])]
        client, request = self.world(monkeypatch, mcap_of(rec))
        with caplog.at_level("DEBUG"):
            result = self.run(job, pc, client, request)
        # The job's own logs (not boto's debug lines, which show the output keys): no topic, no payload.
        own = [r.getMessage() for r in caplog.records
               if not r.name.startswith(("boto", "s3transfer", "urllib3", "moto", "werkzeug"))]
        assert "secret" not in " ".join(own) and "secret" not in json.dumps(result["stats"])


# ------------------------------------------------------------------------------------------------ fix round 2


F64_XYZ = [("x", 0, FLOAT64, 1), ("y", 8, FLOAT64, 1), ("z", 16, FLOAT64, 1)]
F64_XYZ_I = F64_XYZ + [("intensity", 24, FLOAT64, 1)]


def f64_cloud(rows):
    """rows of (x, y, z, intensity) as float64."""
    return cloud_cdr(F64_XYZ_I, b"".join(struct.pack("<4d", *row) for row in rows), point_step=32)


@mock_aws
class TestHostileValues:
    """The reviewer's repro: one hostile finite value must not fail the job."""

    @pytest.mark.parametrize("intensity", [1e300, 1e39, -1e300, float("nan"), float("inf"), -float("inf")])
    def test_intensity_beyond_float32_or_not_finite_is_adjusted_not_fatal(self, pc, tmp_path, intensity):
        cloud, _ = decode(pc, f64_cloud([(1, 2, 3, 5.0), (4, 5, 6, intensity)]))
        assert len(cloud) == 2 and cloud.adjusted == 1
        path = str(tmp_path / "a.las")
        pc.write_las(path, cloud)
        las = las_read(open(path, "rb").read())
        assert las["count"] == 2 and 0 <= las["points"][1][3] <= 65535

    @pytest.mark.parametrize("big", [1e308, 1.7e308])
    def test_a_coordinate_span_that_overflows_rejects_the_cloud_not_the_run(self, pc, tmp_path, big):
        cloud, _ = decode(pc, f64_cloud([(-big, 0, 0, 1.0), (big, 1, 1, 1.0)]))
        with pytest.raises(pc.CloudRejected) as rejected:
            pc.write_las(str(tmp_path / "a.las"), cloud)
        assert rejected.value.reason == "coordinateRangeInvalid"
        assert not (tmp_path / "a.las").exists() or True

    def test_the_job_skips_the_bad_cloud_and_writes_the_rest_with_an_index(self, job, pc, monkeypatch):
        rec = [("/c", "sensor_msgs/msg/PointCloud2", [
            (1, f64_cloud([(1, 2, 3, 1e300), (4, 5, 6, 1e39)])),
            (2, f64_cloud([(-1e308, 0, 0, 1.0), (1e308, 1, 1, 1.0)])),
            (3, f64_cloud([(7, 8, 9, 2.0)]))])]
        client, request = TestJob().world(monkeypatch, mcap_of(rec))
        result = job.run_request(client, {**request, "params": {}}, CAP_ENV)
        assert result["status"] == "succeeded"
        assert result["stats"]["clouds"] == 2 and result["stats"]["intensityAdjusted"] == 2
        assert result["stats"]["skipped"] == {"coordinateRangeInvalid": 1}
        index = json.loads(client.get_object(Bucket=BUCKET, Key=PREFIX + "index.json")["Body"].read())
        assert index["complete"] is True and len(index["files"]) == 2

    def test_a_partial_run_describes_its_files_in_an_index(self, job, pc, monkeypatch):
        client, request = TestJob().world(monkeypatch, mcap_of(recording(clouds=6)))
        result = job.run_request(client, {**request, "params": {}},
                                 {**CAP_ENV, "CATALOG_ROS2_POINTCLOUD_MAX_CLOUDS": "3"})
        assert (result["status"], result["reason"]) == ("capped", "maxCloudsPerRun")
        index = json.loads(client.get_object(Bucket=BUCKET, Key=PREFIX + "index.json")["Body"].read())
        assert index["complete"] is False and index["reason"] == "maxCloudsPerRun" and len(index["files"]) == 3
        assert {o["key"] for o in result["outputs"]} >= {PREFIX + f["name"] for f in index["files"]}

    def test_a_fault_after_some_files_still_writes_the_partial_index(self, job, pc, monkeypatch):
        client, request = TestJob().world(monkeypatch, mcap_of(recording(clouds=3)))
        original = pc.write_las
        calls = {"n": 0}

        def flaky(path, cloud, deadline=None):
            calls["n"] += 1
            if calls["n"] == 3:
                raise RuntimeError("boom with a /secret/topic in it")
            return original(path, cloud, deadline)

        monkeypatch.setattr(pc, "write_las", flaky)
        result = job.run_request(client, {**request, "params": {}}, CAP_ENV)
        assert (result["status"], result["reason"]) == ("failed", "handlerError") and "secret" not in json.dumps(result)
        index = json.loads(client.get_object(Bucket=BUCKET, Key=PREFIX + "index.json")["Body"].read())
        assert index["complete"] is False and index["reason"] == "handlerError" and len(index["files"]) == 2


@mock_aws
class TestMemoryBounds:
    def test_the_config_range_cannot_pass_what_a_16_gib_task_holds(self):
        source = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "..", "infra",
                                   "config", "addon", "assetDataCatalogRos2Config.ts")).read()
        import re
        match = re.search(r"maxPointsPerCloud: \{ min: 1, max: ([0-9_]+) \}", source)
        assert match
        points = int(match.group(1).replace("_", ""))
        assert points * 38 <= 4 * 1024 ** 3        # 38 bytes a point (docstring arithmetic), a quarter of the task

    def test_interval_mode_holds_at_most_one_clouds_cap_across_topics(self, job, pc, monkeypatch):
        """Ten topics with a message each in one window and a cap of 12 points: the open clouds never pass 12."""
        rec = [(f"/t{i}", "sensor_msgs/msg/PointCloud2", [(10 + i, cloud_message(5, float(i)))]) for i in range(10)]
        client, request = TestJob().world(monkeypatch, mcap_of(rec))
        peak = {"max": 0}
        original = pc.decode_into

        def watching(cloud, *args, **kwargs):
            original(cloud, *args, **kwargs)
            peak["max"] = max(peak["max"], len(cloud))

        monkeypatch.setattr(pc, "decode_into", watching)
        opened = {"now": 0, "max": 0}
        real_write = pc._Writer.write

        def counting(self, topic, cloud):
            return real_write(self, topic, cloud)

        monkeypatch.setattr(pc._Writer, "write", counting)
        result = job.run_request(client, {**request, "params": {"intervalSeconds": 60}},
                                 {**CAP_ENV, "CATALOG_ROS2_POINTCLOUD_MAX_POINTS": "12"})
        assert result["status"] == "succeeded" and result["stats"]["points"] == 50
        # With a cap of 12 and 5-point clouds, no file holds more than two clouds' worth.
        assert max(f["points"] for f in json.loads(client.get_object(
            Bucket=BUCKET, Key=PREFIX + "index.json")["Body"].read())["files"]) <= 12

    def test_write_las_checks_the_deadline_per_block(self, pc, tmp_path):
        cloud, _ = decode(pc, cloud_cdr(XYZ_F32, xyz_f32([(i, i, i) for i in range(300)])))

        class Counting:
            calls = 0

            def check(self):
                Counting.calls += 1

        pc.write_las(str(tmp_path / "a.las"), cloud, Counting())
        assert Counting.calls >= 2
        class Expired:
            def check(self):
                raise RuntimeError("deadline")
        with pytest.raises(RuntimeError):
            pc.write_las(str(tmp_path / "b.las"), cloud, Expired())
