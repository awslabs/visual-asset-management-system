#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The reason and run id of a run, from its launch context or its rendered template."""

import json

import boto3
import pytest
from moto import mock_aws

from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

BUCKET = "aux-bucket"
KEY = "pipelines/x/e1/config.json"
LOCATION = f"s3://{BUCKET}/{KEY}"


@pytest.fixture()
def module():
    return load_local("catalogTemplate")


@pytest.fixture()
def s3(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


def put(s3, body):
    s3.put_object(Bucket=BUCKET, Key=KEY, Body=body if isinstance(body, bytes) else json.dumps(body).encode())


def values(result):
    return (result.reason, result.run_id)


def test_a_run_without_a_launch_context_is_the_fixed_manual_run(module, s3):
    """M1: the template tags are user-editable, so a hand-started run does not read them."""
    for body in ({"schemaVersion": 1, "reason": "reprocess", "runId": "run-123"},
                 {"schemaVersion": 1, "reason": "bogus", "runId": "bad id!"}, b"not json", b"[1]", b"{}"):
        put(s3, body)
        assert values(module.read_template_values(s3, LOCATION)) == ("direct", "direct")
    assert values(module.read_template_values(s3, "")) == ("direct", "direct")
    assert values(module.read_template_values(None, LOCATION, None)) == ("direct", "direct")  # nothing is read
    assert module.MANUAL_REASON == "direct"


MISSING = "s3://aux-bucket/never-written.json"


def test_a_launch_context_is_used_and_no_object_is_read(module, s3):
    assert values(module.read_template_values(s3, MISSING, {"v": 1, "reason": "reconcile", "runId": "r-9",
                                                             "chunk": 0})) == ("reconcile", "r-9")
    assert values(module.read_template_values(s3, MISSING, {"v": 1, "reason": "upload", "runId": "",
                                                             "chunk": 2})) == ("upload", "direct")
    assert values(module.read_template_values(s3, MISSING, {"v": 1, "reason": "upload",
                                                             "runId": "r-2"})) == ("upload", "r-2")


@pytest.mark.parametrize("context", [
    {"v": 1, "reason": "direct", "runId": "r"},
    {"v": 1, "reason": "bogus", "runId": "r"},
    {"v": 1, "runId": "r"},
    {"v": 2, "reason": "upload", "runId": "r"},
    {"reason": "upload", "runId": "r"},
    {"v": True, "reason": "upload", "runId": "r"},
    {"v": 1, "reason": "upload", "runId": "bad id!"},
    {"v": 1, "reason": "upload", "runId": 5},
    {"v": 1, "reason": "upload"},
    {"v": 1, "reason": "upload", "runId": "r", "chunk": -1},
    {"v": 1, "reason": "upload", "runId": "r", "chunk": "0"},
    {"v": 1, "reason": "upload", "runId": "r", "chunk": True},
    {"v": 1, "reason": "upload", "runId": "r", "chunk": None},
    [],
    "upload",
])
def test_a_bad_launch_context_is_refused(module, s3, context):
    with pytest.raises(module.TemplateValueInvalid):
        module.read_template_values(s3, MISSING, context)
