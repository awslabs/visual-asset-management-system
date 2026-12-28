#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The ROS 2 batch job frame (ros2Job.py): request validation, deployment caps, the confined writer, the deadline,
the result object and the entry point (moto). No kind's handler exists in this slice; a test registers a fake one."""

import json
import re
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment, create_versioned_bucket
from sysdata_catalog_harness import load_handler

pytestmark = pytest.mark.unit

AUX = "aux-bucket"
BUCKET = "asset-bucket"
RUN = "run-1"
PREFIX = f"base/a1/catalog/ros2/{RUN}/"
SOURCE_KEY = "base/a1/bags/one.mcap"
FOLDER = "pipelines/system-asset-data-catalog/exec-1/ros2/"
ENV = {"ASSET_AUXILIARY_BUCKET_NAME": AUX}
CAMERA_ENV = {
    "CATALOG_ROS2_ENABLED_KINDS": "camera",
    "CATALOG_ROS2_CAMERA_MAX_FRAMES": "100",
    "CATALOG_ROS2_CAMERA_MAX_PIXELS": "1000000",
    "CATALOG_ROS2_CAMERA_MAX_BYTES": "1000",
    "CATALOG_ROS2_CAMERA_MAX_SECONDS": "60",
}


@pytest.fixture
def job():
    return load_handler("ros2Job", ENV)


@pytest.fixture(autouse=True)
def clean_handlers(job):
    job.HANDLERS.clear()
    yield
    job.HANDLERS.clear()


def request(**changes):
    document = {"kind": "camera", "run": RUN, "databaseId": "db1", "assetId": "a1",
                "source": {"bucket": BUCKET, "key": SOURCE_KEY, "versionId": "v1"},
                "outputBucket": BUCKET, "outputPrefix": PREFIX}
    document.update(changes)
    return document


class TestRequestValidation:
    def test_accepts_the_contract_shape(self, job):
        parsed = job.parse_request(request())
        assert parsed.kind == "camera" and parsed.output_prefix == PREFIX and parsed.source_version == "v1"

    @pytest.mark.parametrize("document", [None, [], "x", 1, {}])
    def test_rejects_a_non_object_or_empty_document(self, job, document):
        with pytest.raises(job.JobRefused):
            job.parse_request(document)

    @pytest.mark.parametrize("kind", [None, "", "Camera", "../camera", "shell", 7])
    def test_rejects_an_unknown_kind(self, job, kind):
        with pytest.raises(job.JobRefused) as refused:
            job.parse_request(request(kind=kind))
        assert refused.value.code == "kindUnknown"

    @pytest.mark.parametrize("run", ["", "a/b", "..", "a b", "x" * 65, None, 5, "r\n1"])
    def test_rejects_a_bad_run_id(self, job, run):
        with pytest.raises(job.JobRefused) as refused:
            job.parse_request(request(run=run))
        assert refused.value.code == "runInvalid"

    @pytest.mark.parametrize("prefix", [
        "base/a1/catalog/ros2/run-1",            # no trailing slash
        "base/a1/catalog/tables/run-1/",         # the catalog's own folder
        "base/a1/catalog/ros2/other/",           # another run
        "catalog/ros2/run-1/",                   # no asset folder
        "base/a1/catalog/ros2/run-1/../",        # dot segment
        "/base/a1/catalog/ros2/run-1/",          # leading slash
        "base//a1/catalog/ros2/run-1/",          # empty segment
        "base/a1/catalog/ros2/run-1/x/",         # deeper than the run folder
        "base/a1/catalog/ros2/run-1/\x00",
    ])
    def test_rejects_an_output_prefix_that_is_not_the_runs_folder(self, job, prefix):
        with pytest.raises(job.JobRefused):
            job.parse_request(request(outputPrefix=prefix))

    @pytest.mark.parametrize("key", [
        "base/a2/bags/one.mcap",                 # another asset
        "base/a1x/one.mcap",                     # a sibling that starts like the asset folder
        "other/a1/one.mcap",
        PREFIX + "own-output.mcap",              # reads its own output folder
        "base/a1/../a2/one.mcap",
        "",
    ])
    def test_rejects_a_source_outside_the_assets_folder(self, job, key):
        with pytest.raises(job.JobRefused):
            job.parse_request(request(source={"bucket": BUCKET, "key": key, "versionId": "v1"}))

    @pytest.mark.parametrize("version", [None, "", "null", 3])
    def test_requires_the_planned_version(self, job, version):
        with pytest.raises(job.JobRefused):
            job.parse_request(request(source={"bucket": BUCKET, "key": SOURCE_KEY, "versionId": version}))


class TestCaps:
    def test_a_kind_that_is_off_has_no_caps(self, job):
        assert job.deployment_caps("camera", {}) is None
        assert job.deployment_caps("camera", {"CATALOG_ROS2_ENABLED_KINDS": "conversion"}) is None
        assert job.deployment_caps("nope", CAMERA_ENV) is None

    def test_a_half_configured_kind_is_off(self, job):
        for variable in CAMERA_ENV:
            if variable == "CATALOG_ROS2_ENABLED_KINDS":
                continue
            broken = {k: v for k, v in CAMERA_ENV.items() if k != variable}
            assert job.deployment_caps("camera", broken) is None
        assert job.deployment_caps("camera", {**CAMERA_ENV, "CATALOG_ROS2_CAMERA_MAX_FRAMES": "0"}) is None
        assert job.deployment_caps("camera", {**CAMERA_ENV, "CATALOG_ROS2_CAMERA_MAX_FRAMES": "1e9"}) is None
        assert job.deployment_caps("camera", {**CAMERA_ENV, "CATALOG_ROS2_CAMERA_MAX_FRAMES": "-1"}) is None

    def test_a_request_can_only_lower_a_cap(self, job):
        deployment = job.deployment_caps("camera", CAMERA_ENV)
        assert job.effective_caps(deployment, {"maxFramesPerRun": 10})["maxFramesPerRun"] == 10
        assert job.effective_caps(deployment, None) == deployment

    @pytest.mark.parametrize("caps", [
        {"maxFramesPerRun": 101}, {"maxFramesPerRun": 0}, {"maxFramesPerRun": True}, {"maxFramesPerRun": "5"},
        {"maxFramesPerRun": 5.5}, {"unknown": 1}, [], "x",
    ])
    def test_a_request_cannot_raise_or_invent_a_cap(self, job, caps):
        with pytest.raises(job.JobRefused):
            job.effective_caps(job.deployment_caps("camera", CAMERA_ENV), caps)

    def test_variable_names_match_the_deployment_config(self, job):
        """The infra config and the job read the same variables."""
        source = (Path(__file__).resolve().parents[5] / "infra" / "config" / "addon"
                  / "assetDataCatalogRos2Config.ts").read_text()
        block = source[source.index("export const ROS2_JOB_ENVIRONMENT"):source.index("export const ROS2_JOB_KINDS")]
        assert sorted(re.findall(r'"(CATALOG_ROS2_[A-Z_]+)"', block)) == sorted(
            variable for caps in job.CAP_ENVIRONMENT.values() for variable in caps.values())
        kinds = source[source.index("export const ROS2_JOB_KINDS"):]
        assert sorted(re.findall(r'"(\w+)",\n', kinds.split("};")[0] + "\n")) == sorted(job.KINDS) or all(
            f'"{kind}"' in kinds for kind in job.KINDS)


class TestRunRequest:
    def run(self, job, document, environ=None, handler=None):
        if handler is not None:
            job.register("camera")(handler)
        return job.run_request(object(), document, CAMERA_ENV if environ is None else environ)

    def test_a_kind_that_is_off_is_refused_before_a_handler_runs(self, job):
        called = []
        result = self.run(job, request(), {}, lambda ctx: called.append(1) or {})
        assert (result["status"], result["reason"]) == ("failed", "kindNotEnabled") and not called

    def test_a_kind_with_no_handler_is_refused(self, job):
        result = self.run(job, request())
        assert (result["status"], result["reason"]) == ("failed", "handlerNotAvailable")

    def test_a_handler_result_is_recorded(self, job):
        result = self.run(job, request(), handler=lambda ctx: {"frames": 3})
        assert result["status"] == "succeeded" and result["stats"] == {"frames": 3} and result["kind"] == "camera"

    def test_a_cap_is_recorded_not_raised(self, job):
        def handler(ctx):
            raise job.CapExceeded("maxFramesPerRun")
        result = self.run(job, request(), handler=handler)
        assert (result["status"], result["reason"]) == ("capped", "maxFramesPerRun")

    def test_a_handler_fault_records_the_type_and_never_the_message(self, job):
        def handler(ctx):
            raise ValueError("secret topic /camera/front")
        result = self.run(job, request(), handler=handler)
        assert result["reason"] == "handlerError" and result["errorType"] == "ValueError"
        assert "secret" not in json.dumps(result)

    def test_the_wall_clock_cap_ends_the_run(self, job):
        def handler(ctx):
            ctx.deadline.seconds = 0
            ctx.deadline.check()
        result = self.run(job, request(), handler=handler)
        assert (result["status"], result["reason"]) == ("capped", "maxSecondsPerRun")

    def test_hostile_documents_never_raise(self, job):
        for document in (None, 7, [], {"kind": {"x": 1}}, {"kind": "camera", "run": []}, request(caps="x"),
                         request(source=[]), request(outputPrefix=None)):
            result = job.run_request(object(), document, CAMERA_ENV)
            assert result["status"] == "failed"


@mock_aws
class TestWriterAndEntry:
    def world(self, monkeypatch):
        aws_environment(monkeypatch)
        monkeypatch.setenv("ASSET_AUXILIARY_BUCKET_NAME", AUX)
        client = create_versioned_bucket(BUCKET)
        client.create_bucket(Bucket=AUX)
        for name, value in CAMERA_ENV.items():
            monkeypatch.setenv(name, value)
        version = client.put_object(Bucket=BUCKET, Key=SOURCE_KEY, Body=b"0123456789")["VersionId"]
        return client, version

    def test_put_output_writes_only_under_the_run_folder_and_counts_bytes(self, job, monkeypatch):
        client, version = self.world(monkeypatch)

        def handler(ctx):
            assert ctx.source_size() == 10
            assert ctx.open_source(2, 4).read() == b"234"
            ctx.put_output("frames/000001.png", b"x" * 400)
            ctx.put_output("index.json", b"{}")
            return {"written": ctx.bytes_written}

        job.register("camera")(handler)
        result = job.run_request(client, request(source={"bucket": BUCKET, "key": SOURCE_KEY, "versionId": version}),
                                 CAMERA_ENV)
        assert result["status"] == "succeeded" and result["stats"] == {"written": 402}
        assert [o["key"] for o in result["outputs"]] == [PREFIX + "frames/000001.png", PREFIX + "index.json"]
        listed = client.list_objects_v2(Bucket=BUCKET, Prefix="base/a1/catalog/")["Contents"]
        assert sorted(o["Key"] for o in listed) == sorted(o["key"] for o in result["outputs"])

    @pytest.mark.parametrize("name", ["../x", "a/../b", "/abs", "", ".", "..", "a//b", "a b", "a\x00b", "a/b/c/d/e",
                                      "x" * 5 + "\n"])
    def test_put_output_refuses_a_name_that_could_leave_the_folder(self, job, monkeypatch, name):
        client, version = self.world(monkeypatch)

        def handler(ctx):
            ctx.put_output(name, b"x")

        job.register("camera")(handler)
        result = job.run_request(client, request(source={"bucket": BUCKET, "key": SOURCE_KEY, "versionId": version}),
                                 CAMERA_ENV)
        assert (result["status"], result["reason"]) == ("failed", "outputNameInvalid")
        assert client.list_objects_v2(Bucket=BUCKET, Prefix="base/a1/catalog/").get("KeyCount", 0) == 0

    def test_the_byte_cap_stops_the_write_that_would_pass_it(self, job, monkeypatch):
        client, version = self.world(monkeypatch)

        def handler(ctx):
            ctx.put_output("a", b"x" * 600)
            ctx.put_output("b", b"x" * 401)

        job.register("camera")(handler)
        result = job.run_request(client, request(source={"bucket": BUCKET, "key": SOURCE_KEY, "versionId": version}),
                                 CAMERA_ENV)
        assert (result["status"], result["reason"]) == ("capped", "maxBytesPerRun")
        assert [o["key"] for o in result["outputs"]] == [PREFIX + "a"]

    def test_the_bag_size_cap_refuses_before_any_read(self, job, monkeypatch):
        client, version = self.world(monkeypatch)
        env = {"CATALOG_ROS2_ENABLED_KINDS": "rangeRead", "CATALOG_ROS2_RANGEREADS_MAX_BAG_BYTES": "5",
               "CATALOG_ROS2_RANGEREADS_MAX_SECONDS": "60"}

        def handler(ctx):
            ctx.source_size()

        job.register("rangeRead")(handler)
        result = job.run_request(client, request(kind="rangeRead",
                                                 source={"bucket": BUCKET, "key": SOURCE_KEY, "versionId": version}),
                                 env)
        assert (result["status"], result["reason"]) == ("capped", "maxBagBytes")

    def test_main_writes_the_result_and_exits_zero_for_a_recorded_failure(self, job, monkeypatch):
        client, version = self.world(monkeypatch)
        monkeypatch.setenv("CATALOG_ROS2_JOB_S3_URI", f"s3://{AUX}/{FOLDER}job.json")
        monkeypatch.setenv("CATALOG_RESULT_S3_URI", f"s3://{AUX}/{FOLDER}result.json")
        client.put_object(Bucket=AUX, Key=FOLDER + "job.json", Body=json.dumps(request(
            source={"bucket": BUCKET, "key": SOURCE_KEY, "versionId": version})).encode())
        monkeypatch.setattr(job.catalogClients, "client", lambda name: client)
        assert job.main() == 0
        result = json.loads(client.get_object(Bucket=AUX, Key=FOLDER + "result.json")["Body"].read())
        assert (result["status"], result["reason"]) == ("failed", "handlerNotAvailable")

    @pytest.mark.parametrize("job_uri,result_uri", [
        ("s3://other-bucket/pipelines/x/job.json", f"s3://{AUX}/{FOLDER}result.json"),
        (f"s3://{AUX}/not-pipelines/job.json", f"s3://{AUX}/{FOLDER}result.json"),
        (f"s3://{AUX}/{FOLDER}job.json", "s3://other-bucket/pipelines/x/result.json"),
        ("", f"s3://{AUX}/{FOLDER}result.json"),
    ])
    def test_main_exits_one_when_the_objects_are_not_under_the_auxiliary_prefix(self, job, monkeypatch, job_uri,
                                                                              result_uri):
        client, _ = self.world(monkeypatch)
        monkeypatch.setenv("CATALOG_ROS2_JOB_S3_URI", job_uri)
        monkeypatch.setenv("CATALOG_RESULT_S3_URI", result_uri)
        monkeypatch.setattr(job.catalogClients, "client", lambda name: client)
        assert job.main() == 1

    def test_main_exits_one_for_an_oversized_request_and_writes_no_result(self, job, monkeypatch):
        client, _ = self.world(monkeypatch)
        monkeypatch.setenv("CATALOG_ROS2_JOB_S3_URI", f"s3://{AUX}/{FOLDER}job.json")
        monkeypatch.setenv("CATALOG_RESULT_S3_URI", f"s3://{AUX}/{FOLDER}result.json")
        client.put_object(Bucket=AUX, Key=FOLDER + "job.json", Body=b"{" + b" " * (job.MAX_REQUEST_BYTES + 5))
        monkeypatch.setattr(job.catalogClients, "client", lambda name: client)
        assert job.main() == 1
        assert client.list_objects_v2(Bucket=AUX, Prefix=FOLDER + "result").get("KeyCount", 0) == 0

    def test_main_records_a_malformed_request_document(self, job, monkeypatch):
        client, _ = self.world(monkeypatch)
        monkeypatch.setenv("CATALOG_ROS2_JOB_S3_URI", f"s3://{AUX}/{FOLDER}job.json")
        monkeypatch.setenv("CATALOG_RESULT_S3_URI", f"s3://{AUX}/{FOLDER}result.json")
        client.put_object(Bucket=AUX, Key=FOLDER + "job.json", Body=b"\xff\xfe not json")
        monkeypatch.setattr(job.catalogClients, "client", lambda name: client)
        assert job.main() == 0
        result = json.loads(client.get_object(Bucket=AUX, Key=FOLDER + "result.json")["Body"].read())
        assert result["status"] == "failed" and result["reason"] == "requestInvalid"
