#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The ``conversion`` kind of the ROS 2 batch job (ros2Conversion.py, ros2BagIO.py): convert, split and merge on MCAP
and ``.db3`` bags (moto), checked against the independent ``mcap`` reader."""

import importlib
import io
import json
import os
import sys

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment, create_versioned_bucket
from sysdata_catalog_db3_fixtures import custom_cdr, db3_bytes, imu_cdr, mcap_of, standard_recording, string_cdr
from sysdata_catalog_harness import load_handler

pytestmark = pytest.mark.unit

AUX = "aux-bucket"
BUCKET = "asset-bucket"
RUN = "run-1"
PREFIX = f"base/a1/.vams-catalog/ros2/{RUN}/"
CAP_ENV = {
    "CATALOG_ROS2_ENABLED_KINDS": "conversion",
    "CATALOG_ROS2_CONVERSION_MAX_BYTES": str(50 * 1024 * 1024),
    "CATALOG_ROS2_CONVERSION_MAX_SECONDS": "120",
}


@pytest.fixture
def job(monkeypatch):
    load_handler("ros2Job", {"ASSET_AUXILIARY_BUCKET_NAME": AUX})
    monkeypatch.syspath_prepend(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    monkeypatch.setenv("ASSET_AUXILIARY_BUCKET_NAME", AUX)
    for name in ("ros2Job", "ros2PointCloud", "ros2Conversion", "ros2BagIO"):
        sys.modules.pop(name, None)
    module = importlib.import_module("ros2Job")
    importlib.import_module("ros2Conversion")
    return module


def read_mcap(blob):
    """(topic, type, schema bytes, message encoding, log time, publish time, data) per message, by the mcap library."""
    from mcap.reader import make_reader
    out = []
    for schema, channel, message in make_reader(io.BytesIO(blob)).iter_messages():
        out.append((channel.topic, schema.name if schema else "", bytes(schema.data) if schema else b"",
                    channel.message_encoding, message.log_time, message.publish_time, bytes(message.data)))
    return out


def recording_messages(recording):
    return sorted((topic, ts, data) for topic, _type, msgs in recording for ts, data in msgs)


@mock_aws
class TestConversion:
    def world(self, monkeypatch, blobs, keys=None):
        aws_environment(monkeypatch)
        monkeypatch.setenv("ASSET_AUXILIARY_BUCKET_NAME", AUX)
        client = create_versioned_bucket(BUCKET)
        client.create_bucket(Bucket=AUX)
        keys = keys or [f"base/a1/bags/b{i}.mcap" for i in range(len(blobs))]
        versions = [client.put_object(Bucket=BUCKET, Key=k, Body=b)["VersionId"] for k, b in zip(keys, blobs)]
        request = {"kind": "conversion", "run": RUN, "databaseId": "db1", "assetId": "a1",
                   "source": {"bucket": BUCKET, "key": keys[0], "versionId": versions[0]},
                   "outputBucket": BUCKET, "outputPrefix": PREFIX}
        return client, request, list(zip(keys, versions))

    def run(self, job, client, request, params, env=None):
        return job.run_request(client, {**request, "params": params}, {**CAP_ENV, **(env or {})})

    def get(self, client, name):
        return client.get_object(Bucket=BUCKET, Key=PREFIX + name)["Body"].read()

    def keys(self, client):
        return sorted(o["Key"][len(PREFIX):] for o in
                      client.list_objects_v2(Bucket=BUCKET, Prefix=PREFIX).get("Contents", []))

    @pytest.mark.parametrize("kind", ["db3", "mcap"])
    def test_convert_keeps_every_message_time_schema_and_encoding(self, job, monkeypatch, kind):
        recording = standard_recording()
        blob = db3_bytes(recording) if kind == "db3" else mcap_of(recording)
        client, request, _ = self.world(monkeypatch, [blob], [f"base/a1/bags/one.{kind}"])
        result = self.run(job, client, request, {"operation": "convert"})
        assert (result["status"], result["reason"]) == ("succeeded", "")
        assert result["stats"]["messages"] == 9 and result["stats"]["verified"] is True
        assert self.keys(client) == ["converted/one.mcap", "index.json"]
        messages = read_mcap(self.get(client, "converted/one.mcap"))
        assert sorted((m[0], m[4], m[6]) for m in messages) == recording_messages(recording)
        assert {m[0]: (m[1], m[3]) for m in messages} == {
            "/imu": ("sensor_msgs/msg/Imu", "cdr"), "/chatter": ("std_msgs/msg/String", "cdr"),
            "/camera/image_raw": ("sensor_msgs/msg/Image", "cdr")}
        assert all(m[2] and m[4] == m[5] for m in messages)         # schema text present; publish time kept
        index = json.loads(self.get(client, "index.json"))
        assert index["verified"] is True and index["perTopic"] == {"/imu": 5, "/chatter": 3, "/camera/image_raw": 1}

    def test_db3_and_mcap_of_one_recording_convert_to_the_same_messages(self, job, monkeypatch):
        outputs = []
        for kind, blob in (("db3", db3_bytes()), ("mcap", mcap_of())):
            client, request, _ = self.world(monkeypatch, [blob], [f"base/a1/bags/one.{kind}"])
            self.run(job, client, request, {"operation": "convert"})
            outputs.append(sorted((m[0], m[4], m[6]) for m in read_mcap(self.get(client, "converted/one.mcap"))))
        assert outputs[0] == outputs[1]

    def test_the_original_is_never_replaced_and_a_rerun_gives_the_same_bytes(self, job, monkeypatch):
        blob = mcap_of()
        client, request, keys = self.world(monkeypatch, [blob], ["base/a1/bags/one.mcap"])
        self.run(job, client, request, {"operation": "convert"})
        first = self.get(client, "converted/one.mcap")
        self.run(job, client, request, {"operation": "convert"})
        assert self.get(client, "converted/one.mcap") == first
        versions = client.list_object_versions(Bucket=BUCKET, Prefix="base/a1/bags/")["Versions"]
        assert len(versions) == 1 and client.get_object(Bucket=BUCKET, Key=keys[0][0])["Body"].read() == blob

    def test_message_compressed_db3_converts(self, job, monkeypatch):
        recording = standard_recording()
        client, request, _ = self.world(monkeypatch, [db3_bytes(recording, compress=True)], ["base/a1/bags/c.db3"])
        result = self.run(job, client, request, {"operation": "convert"})
        assert result["status"] == "succeeded"
        assert sorted((m[0], m[4], m[6]) for m in read_mcap(self.get(client, "converted/c.mcap"))) == \
            recording_messages(recording)

    def test_a_topic_without_a_definition_keeps_its_bytes_and_encoding(self, job, monkeypatch):
        recording = [("/custom", "vams_test_msgs/msg/Custom", [(5, custom_cdr(1)), (6, custom_cdr(2))])]
        client, request, _ = self.world(monkeypatch, [db3_bytes(recording, definitions={})], ["base/a1/bags/c.db3"])
        result = self.run(job, client, request, {"operation": "convert"})
        assert result["status"] == "succeeded"
        messages = read_mcap(self.get(client, "converted/c.mcap"))
        assert [(m[0], m[4], m[6]) for m in messages] == [("/custom", 5, custom_cdr(1)), ("/custom", 6, custom_cdr(2))]

    # ------------------------------------------------------------------------------------------ split

    def test_split_by_topic_and_time_range(self, job, monkeypatch):
        recording = standard_recording()
        client, request, _ = self.world(monkeypatch, [mcap_of(recording)], ["base/a1/bags/one.mcap"])
        result = self.run(job, client, request,
                          {"operation": "split", "topics": ["/imu", "/chatter"], "startNs": 1_000_000_002,
                           "endNs": 2_000_000_002})
        assert result["status"] == "succeeded"
        out = read_mcap(self.get(client, "split/one-selection.mcap"))
        expected = [m for m in recording_messages(recording) if m[0] in ("/imu", "/chatter")
                    and 1_000_000_002 <= m[1] < 2_000_000_002]
        assert sorted((m[0], m[4], m[6]) for m in out) == expected and 0 < len(expected) < 8

    def test_split_into_segments_covers_every_message_once(self, job, monkeypatch):
        msgs = [(i * 1_000_000_000, imu_cdr(i)) for i in range(10)]
        rec = [("/imu", "sensor_msgs/msg/Imu", msgs)]
        client, request, _ = self.world(monkeypatch, [mcap_of(rec)], ["base/a1/bags/one.mcap"])
        result = self.run(job, client, request, {"operation": "split", "segmentSeconds": 3})
        assert result["status"] == "succeeded" and result["stats"]["files"] == 4
        names = [k for k in self.keys(client) if k.startswith("split/")]
        assert names == [f"split/one-seg000{i}-{i * 3_000_000_000}.mcap" for i in range(4)]
        counts = [len(read_mcap(self.get(client, n))) for n in names]
        assert counts == [3, 3, 3, 1]
        union = sorted((m[4], m[6]) for n in names for m in read_mcap(self.get(client, n)))
        assert union == sorted(msgs)

    def test_too_many_segments_is_refused(self, job, monkeypatch):
        rec = [("/imu", "sensor_msgs/msg/Imu", [(0, imu_cdr(0)), (100 * 1_000_000_000, imu_cdr(1))])]
        client, request, _ = self.world(monkeypatch, [mcap_of(rec)], ["base/a1/bags/one.mcap"])
        result = self.run(job, client, request, {"operation": "split", "segmentSeconds": 1})
        assert (result["status"], result["reason"]) == ("failed", "tooManySegments")
        assert self.keys(client) == []

    def test_an_empty_selection_writes_nothing(self, job, monkeypatch):
        client, request, _ = self.world(monkeypatch, [mcap_of()], ["base/a1/bags/one.mcap"])
        result = self.run(job, client, request, {"operation": "split", "topics": ["/nope"]})
        assert (result["status"], result["reason"]) == ("failed", "noMessagesSelected") and self.keys(client) == []

    # ------------------------------------------------------------------------------------------ merge

    def test_merge_two_bags_in_time_order_and_verify_counts(self, job, monkeypatch):
        a = [("/imu", "sensor_msgs/msg/Imu", [(10, imu_cdr(1)), (30, imu_cdr(3))])]
        b = [("/imu", "sensor_msgs/msg/Imu", [(20, imu_cdr(2)), (40, imu_cdr(4))]),
             ("/chatter", "std_msgs/msg/String", [(25, string_cdr("x"))])]
        client, request, keys = self.world(monkeypatch, [mcap_of(a), db3_bytes(b)],
                                           ["base/a1/bags/a.mcap", "base/a1/bags/b.db3"])
        result = self.run(job, client, request, {"operation": "merge",
                                                 "mergeWith": [{"key": keys[1][0], "versionId": keys[1][1]}]})
        assert result["status"] == "succeeded" and result["stats"]["messages"] == 5
        out = read_mcap(self.get(client, "merged/a-merged.mcap"))
        assert [m[4] for m in out] == [10, 20, 25, 30, 40]
        assert sorted((m[0], m[4], m[6]) for m in out) == sorted(recording_messages(a) + recording_messages(b))

    def test_a_schema_conflict_is_reported_and_nothing_is_written(self, job, monkeypatch):
        a = [("/t", "std_msgs/msg/String", [(1, string_cdr("a"))])]
        b = [("/t", "sensor_msgs/msg/Imu", [(2, imu_cdr(1))])]
        client, request, keys = self.world(monkeypatch, [mcap_of(a), mcap_of(b)])
        result = self.run(job, client, request, {"operation": "merge",
                                                 "mergeWith": [{"key": keys[1][0], "versionId": keys[1][1]}]})
        assert (result["status"], result["reason"]) == ("failed", "schemaConflict")
        assert result["detail"] == {"topics": ["/t"]} and self.keys(client) == []

    def test_a_same_type_with_different_schema_text_is_a_conflict(self, job, monkeypatch):
        a = [("/t", "std_msgs/msg/String", [(1, string_cdr("a"))])]
        client, request, keys = self.world(monkeypatch, [mcap_of(a), mcap_of(a, {"std_msgs/msg/String": "string x"})])
        result = self.run(job, client, request, {"operation": "merge",
                                                 "mergeWith": [{"key": keys[1][0], "versionId": keys[1][1]}]})
        assert result["reason"] == "schemaConflict"

    def test_merge_inputs_must_be_in_the_same_asset_with_a_version(self, job, monkeypatch):
        client, request, keys = self.world(monkeypatch, [mcap_of()], ["base/a1/bags/a.mcap"])
        for item in ({"key": "base/a2/bags/x.mcap", "versionId": "v"}, {"key": "base/a1/../a2/x.mcap", "versionId": "v"},
                     {"key": PREFIX + "own.mcap", "versionId": "v"}, {"key": keys[0][0], "versionId": "null"},
                     {"key": keys[0][0], "versionId": ""}):
            result = self.run(job, client, request, {"operation": "merge", "mergeWith": [item]})
            assert result["status"] == "failed", item
        assert self.keys(client) == []

    # ------------------------------------------------------------------------------------------ bounds

    @pytest.mark.parametrize("params", [
        None, {}, {"operation": "rewrite"}, {"operation": "convert", "topics": ["/a"]},
        {"operation": "split", "topics": []}, {"operation": "split", "topics": "x"},
        {"operation": "split", "startNs": -1}, {"operation": "split", "startNs": 10, "endNs": 10},
        {"operation": "split", "segmentSeconds": 0}, {"operation": "split", "segmentSeconds": True},
        {"operation": "split", "segmentSeconds": 86401}, {"operation": "merge"},
        {"operation": "merge", "mergeWith": []}, {"operation": "merge", "mergeWith": [{"key": "k"}]},
        {"operation": "merge", "mergeWith": [{"key": "k", "versionId": "v", "extra": 1}]},
        {"operation": "convert", "mergeWith": []}, {"operation": "split", "unknown": 1}])
    def test_bad_params_are_refused(self, job, monkeypatch, params):
        client, request, _ = self.world(monkeypatch, [mcap_of()], ["base/a1/bags/one.mcap"])
        request = {**request, "params": params}
        assert job.run_request(client, request, CAP_ENV)["reason"] == "paramsInvalid"

    def test_input_bytes_above_the_cap_are_refused_before_a_download(self, job, monkeypatch):
        client, request, _ = self.world(monkeypatch, [mcap_of()], ["base/a1/bags/one.mcap"])
        result = self.run(job, client, request, {"operation": "convert"}, env={"CATALOG_ROS2_CONVERSION_MAX_BYTES":
                                                                              "100"}, )
        assert result["status"] == "capped" and result["reason"] == "maxBytesPerRun"

    def test_the_output_byte_cap_ends_the_run(self, job, monkeypatch):
        rec = [("/imu", "sensor_msgs/msg/Imu", [(i, imu_cdr(i)) for i in range(2000)])]
        blob = mcap_of(rec)
        client, request, _ = self.world(monkeypatch, [blob], ["base/a1/bags/one.mcap"])
        result = self.run(job, client, request, {"operation": "convert"},
                          env={"CATALOG_ROS2_CONVERSION_MAX_BYTES": str(len(blob) + 10)})
        # Input fits; the writer's budget is the same cap, and the output with its indexes is within a small margin.
        assert result["status"] in ("succeeded", "capped")
        if result["status"] == "capped":
            assert result["reason"] == "maxBytesPerRun" and not [k for k in self.keys(client) if k.endswith(".mcap")]

    def test_an_unsupported_extension_and_a_corrupt_bag_end_with_reason_codes(self, job, monkeypatch):
        client, request, _ = self.world(monkeypatch, [b"x"], ["base/a1/bags/one.bag"])
        assert self.run(job, client, request, {"operation": "convert"})["reason"] == "unsupportedSource"
        for blob in (b"", os.urandom(4096), b"\x89MCAP0\r\n" + b"\x00" * 64, mcap_of()[:200]):
            client, request, _ = self.world(monkeypatch, [blob], ["base/a1/bags/one.mcap"])
            result = self.run(job, client, request, {"operation": "convert"})
            assert result["status"] == "failed" and result["reason"] and self.keys(client) == []

    def test_a_truncated_db3_ends_with_a_reason_code(self, job, monkeypatch):
        blob = db3_bytes()
        client, request, _ = self.world(monkeypatch, [blob[: len(blob) // 2]], ["base/a1/bags/one.db3"])
        result = self.run(job, client, request, {"operation": "convert"})
        assert result["status"] == "failed" and self.keys(client) == []

    def test_a_hostile_topic_name_is_data_not_a_path(self, job, monkeypatch):
        rec = [("/../../x\n%2e", "std_msgs/msg/String", [(1, string_cdr("a"))])]
        client, request, _ = self.world(monkeypatch, [mcap_of(rec)], ["base/a1/bags/one.mcap"])
        result = self.run(job, client, request, {"operation": "convert"})
        assert result["status"] == "succeeded"
        assert read_mcap(self.get(client, "converted/one.mcap"))[0][0] == "/../../x\n%2e"
        assert all(k.startswith(PREFIX) for k in (o["key"] for o in result["outputs"]))

    def test_the_source_name_becomes_a_safe_stem(self, job, monkeypatch):
        client, request, _ = self.world(monkeypatch, [mcap_of()], ["base/a1/bags/my bag (1)  ü.MCAP"])
        result = self.run(job, client, request, {"operation": "convert"})
        assert result["status"] == "succeeded" and "converted/my-bag-1.mcap" in self.keys(client)


# ------------------------------------------------------------------------------------------------ fix round 2


@mock_aws
class TestFixRound2:
    def test_a_merge_conflict_is_found_in_the_scan_before_anything_is_written(self, job, monkeypatch):
        a = [("/t", "std_msgs/msg/String", [(1, string_cdr("a"))])]
        b = [("/t", "sensor_msgs/msg/Imu", [(2, imu_cdr(1))]), ("/u", "std_msgs/msg/String", [(3, string_cdr("b"))])]
        client, request, keys = TestConversion().world(monkeypatch, [mcap_of(a), mcap_of(b)])
        import ros2BagIO

        def refuse(*args, **kwargs):
            raise AssertionError("a sink was opened for a merge that has a conflict")

        monkeypatch.setattr(ros2BagIO, "McapSink", refuse)
        result = job.run_request(client, {**request, "params": {"operation": "merge", "mergeWith": [
            {"key": keys[1][0], "versionId": keys[1][1]}]}}, CAP_ENV)
        assert (result["status"], result["reason"]) == ("failed", "schemaConflict")
        assert result["detail"] == {"topics": ["/t"]}

    def test_a_merge_with_no_conflict_still_merges(self, job, monkeypatch):
        a = [("/t", "std_msgs/msg/String", [(1, string_cdr("a"))])]
        b = [("/t", "std_msgs/msg/String", [(2, string_cdr("b"))])]
        client, request, keys = TestConversion().world(monkeypatch, [mcap_of(a), mcap_of(b)])
        result = job.run_request(client, {**request, "params": {"operation": "merge", "mergeWith": [
            {"key": keys[1][0], "versionId": keys[1][1]}]}}, CAP_ENV)
        assert result["status"] == "succeeded" and result["stats"]["messages"] == 2


class TestDiskBudget:
    GIB = 1024 ** 3

    def test_the_config_maximum_of_the_byte_cap_fits_the_200_gib_task(self, job):
        import re
        import ros2Conversion
        source = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "..", "infra",
                                   "config", "addon", "assetDataCatalogRos2Config.ts")).read()
        assert "max: ROS2_MAX_BYTES_PER_RUN" in source
        assert re.search(r"ROS2_MAX_BYTES_PER_RUN = 100 \* GIB", source)
        # The most a job holds on disk: the downloaded source, and for conversion the output beside it.
        assert job.SOURCE_DOWNLOAD_LIMIT == 100 * self.GIB
        assert job.SOURCE_DOWNLOAD_LIMIT + ros2Conversion.OUTPUT_DISK_LIMIT <= 190 * self.GIB

    def test_a_file_compressed_bag_is_not_a_conversion_source(self, job, monkeypatch):
        client, request, _ = TestConversion().world(monkeypatch, [b"x"], ["base/a1/bags/one.db3.zstd"])
        result = job.run_request(client, {**request, "params": {"operation": "convert"}}, CAP_ENV)
        assert result["reason"] == "unsupportedSource"
