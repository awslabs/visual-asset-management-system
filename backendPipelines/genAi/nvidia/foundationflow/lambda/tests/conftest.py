#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Pytest configuration for the NVIDIA FoundationFlow pipeline lambda tests.

The handlers create boto3 clients at import, so each test module loads them under a patched
``boto3.client`` and the environment they read (``load_handler``). Bundles are generated in the tests
with ``zipfile``; nothing binary is committed.
"""

import importlib.util
import io
import json
import os
import sys
import zipfile
from unittest.mock import MagicMock, patch

import pytest

LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LAMBDA_DIR not in sys.path:
    sys.path.insert(0, LAMBDA_DIR)

ENV = {
    "AWS_REGION": "us-east-1",
    "AWS_DEFAULT_REGION": "us-east-1",
    "STATE_MACHINE_ARN": "arn:aws:states:us-east-1:123456789012:stateMachine:FoundationFlow",
    "OPEN_PIPELINE_FUNCTION_NAME": "openPipeline-test",
    "ORCHESTRATION_BUS_NAME": "vams-orchestration",
    "STATE_MACHINE_LOG_GROUP_NAME": "/aws/vendedlogs/VAMSstateMachine-FoundationFlow-foundationFlowV1abc",
    "STATE_MACHINE_LOG_GROUP_ARN": "arn:aws:logs:us-east-1:123456789012:log-group:/aws/vendedlogs/x:*",
    "BATCH_JOB_LOG_GROUP_NAME": "/aws/batch/job",
    "BATCH_JOB_LOG_GROUP_ARN": "arn:aws:logs:us-east-1:123456789012:log-group:/aws/batch/job:*",
    "BATCH_JOB_DEFINITION_NAME": "BatchJobDeffoundationFlowV1-abc",
    "FOUNDATIONFLOW_BATCH_STATE_NAME": "FoundationFlowBatchJob-foundationFlowV1",
}


def pytest_configure(config):
    config.addinivalue_line("markers", "unit: standalone unit test (no AWS calls)")


def load_handler(file_name, clients=None, env=None):
    """Loads one handler module with ``boto3.client`` answering from ``clients`` (service -> stub)."""
    clients = clients if clients is not None else {}

    def client(service, *_args, **_kwargs):
        if service not in clients:
            clients[service] = MagicMock(name=f"{service}-client")
        return clients[service]

    alias = f"foundationflow_test_{file_name[:-3]}"
    with patch.dict(os.environ, dict(ENV, **(env or {}))), patch("boto3.client", side_effect=client):
        spec = importlib.util.spec_from_file_location(alias, os.path.join(LAMBDA_DIR, file_name))
        module = importlib.util.module_from_spec(spec)
        sys.modules[alias] = module
        spec.loader.exec_module(module)
    return module, clients


def make_zip(members, compression=zipfile.ZIP_DEFLATED):
    """A ZIP archive's bytes from {name: bytes}."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


PAIR_MEMBERS = {
    "rgb1.png": b"png-1",
    "rgb2.png": b"png-2",
    "depth1.png": b"depth-1",
    "depth2.png": b"depth-2",
    "K.txt": b"600 0 320\n0 600 240\n0 0 1\n",
}


class FakeS3:
    """HeadObject and ranged GetObject over in-memory objects, counting the requests."""

    def __init__(self, objects):
        self.objects = objects
        self.gets = []

    def head_object(self, Bucket, Key, VersionId=None):
        return {"ContentLength": len(self.objects[Key])}

    def get_object(self, Bucket, Key, Range=None, VersionId=None):
        data = self.objects[Key]
        self.gets.append((Key, Range, VersionId))
        if Range:
            start, end = Range[len("bytes="):].split("-")
            data = data[int(start):int(end) + 1]
        return {"Body": io.BytesIO(data)}


@pytest.fixture
def pair_zip():
    return make_zip(PAIR_MEMBERS)


def config_object(**values):
    return json.dumps(values).encode("utf-8")
