# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pytest configuration for the point cloud labeling container tests.

torch, mmengine, mmdet3d and the upstream detector are replaced by the stand-ins in ``stubs.py``, so the
suite needs only the standard library, boto3 and pytest.
"""

import copy
import importlib
import json
import os
import sys
import types

import pytest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_CONTAINER_DIR = os.path.dirname(_TESTS_DIR)
_SRC_DIR = os.path.join(_CONTAINER_DIR, "src")
for _path in (_TESTS_DIR, _SRC_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")  # nosec B105 - test-only placeholder

import stubs  # noqa: E402

PACKAGE = "vams_pointcloud_labeling"
TOKEN = "TASK-TOKEN-do-not-log-0123456789"


def pytest_configure(config):
    config.addinivalue_line("markers", "unit: standalone unit test (no AWS calls)")
    config.addinivalue_line("markers", "plumbing: runs the whole entry point against stand-ins")


def _purge():
    for name in [n for n in sys.modules if n == PACKAGE or n.startswith(PACKAGE + ".")]:
        del sys.modules[name]


@pytest.fixture(scope="session")
def container_dir():
    return _CONTAINER_DIR


@pytest.fixture(scope="session")
def package_dir():
    return os.path.join(_SRC_DIR, PACKAGE)


@pytest.fixture
def up(monkeypatch, tmp_path):
    """The upstream stand-ins, installed for one test, with the package re-imported against them."""
    for name in ("TORCH_FORCE_WEIGHTS_ONLY_LOAD", "TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD",
                 "ALLOW_NONCOMMERCIAL_WEIGHTS", "HOME", "XDG_CACHE_HOME", "TORCH_HOME",
                 "PCL_WEIGHTS_JSON", "PCL_ALLOW_NONCOMMERCIAL", "PCL_MAX_INPUT_BYTES"):
        monkeypatch.delenv(name, raising=False)
    _purge()
    state = stubs.install(monkeypatch, tmp_path)
    state.tmp_path = tmp_path
    yield state
    _purge()


def pcl(name):
    return importlib.import_module(f"{PACKAGE}.{name}")


class Job:
    """One end-to-end launch against the stand-ins and a fake S3."""

    INPUT_KEY = "assets/asset1/survey/north/scan.laz"
    OUTPUT_DIR = "pipelines/p/out/files/"
    METADATA_DIR = "pipelines/p/out/metadata/"
    RESULTS_DIR = "pipelines/p/out/results/"

    def __init__(self, up, tmp_path):
        self.up = up
        self.tmp_path = tmp_path
        self.store = {}
        self.s3_log = []
        self.sfn = stubs.FakeSfn()
        self.weights_file = tmp_path / "weights_fixture.pth"
        self.weights_sha = stubs.write_checkpoint(self.weights_file)
        self.store[("asset-bucket", self.INPUT_KEY)] = b"LASF" + b"\0" * 2000
        self.store[("weights-bucket", "models/model.pth")] = self.weights_file.read_bytes()
        self.environ = {}
        self.params = self.base_params()

    def base_params(self):
        stage = {
            "type": "POINTCLOUD_LABELING",
            "inputFile": {"bucketName": "asset-bucket", "objectKey": self.INPUT_KEY, "fileExtension": ".laz",
                          "versionId": "in-v1"},
            "outputFiles": {"bucketName": "out-bucket", "objectDir": self.OUTPUT_DIR},
            "outputMetadata": {"bucketName": "out-bucket", "objectDir": self.METADATA_DIR},
            "outputResults": {"bucketName": "out-bucket", "objectDir": self.RESULTS_DIR},
        }
        return {
            "jobName": "pcl-job-1",
            "stages": [stage],
            "externalSfnTaskToken": TOKEN,
            "executionId": "exec-1",
            "assetId": "asset1",
            "bucketRegions": {"asset-bucket": "eu-west-1", "out-bucket": "eu-west-1"},
            "inputAsset": {"relativePath": "/survey/north/scan.laz", "assetRootS3Key": "assets/asset1/",
                           "assetRootBucket": "asset-bucket"},
            "inputParameters": json.dumps({"definitionVersion": 1}),
            "weightsJson": {"fcaf3d_scannet": {"bucket": "weights-bucket", "key": "models/model.pth",
                                               "sha256": self.weights_sha, "versionId": "w-v1"}},
            "allowNonCommercial": False,
            "maxInputFileBytes": 10 * 1024 ** 3,
        }

    @property
    def stage(self):
        return self.params["stages"][0]

    def run(self):
        s3io = pcl("s3io")
        report = pcl("report")
        main = pcl("__main__")
        s3 = s3io.S3Access(self.params.get("bucketRegions"), client_factory=lambda region: stubs.FakeS3Client(
            region, self.store, self.s3_log))
        stage = self.stage
        reporter = report.Reporter(
            self.params.get("externalSfnTaskToken", ""), s3, stage["outputResults"]["bucketName"],
            stage["outputResults"]["objectDir"], sfn_factory=lambda: self.sfn)
        self.reporter = reporter
        self.code = main.run(copy.deepcopy(self.params), work_root=str(self.tmp_path), environ=self.environ, s3=s3,
                             reporter=reporter)
        return self.code

    def output(self, bucket, key):
        return json.loads(self.store[(bucket, key)])


@pytest.fixture
def job(up, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    j = Job(up, work)
    j.tmp_path = work
    up.detections = [
        up.models.Detection("chair", 0.87321, [1, 2, 3], [0.5, 0.5, 1.0], 0.25, [0, 1, 2], [2, 3, 4]),
        up.models.Detection("door", 0.61, [4, 5, 6], [1, 0.1, 2], 1.5, [3, 5, 5], [5, 5, 7]),
    ]
    return j
