# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""No test sends a real AWS request (tests/awsRequestGuard.py, installed by backend/conftest.py).

The guard refuses a request at the transport, so it never leaves the host, and the conftest fails the test
that sent it, or the run when no test did. These tests show it refusing requests to several services and
naming them, show that loopback requests pass, show the session-end report, and show the module-client
defaults (tests/moduleClientStubs.py) answering only what they list, after botocore's validation. The
tests that send a request on purpose delete their own entries; no other test may.
"""

import importlib
import concurrent.futures
import os
import types
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import boto3
import botocore.exceptions
import pytest
from moto import mock_aws

from tests import awsRequestGuard, moduleClientStubs

BACKEND_DIR = Path(__file__).resolve().parents[1]
# Outside us-east-1, so every service, S3 included, answers on its regional endpoint.
REGION = "us-west-2"


@pytest.fixture
def own_refused_requests():
    """The entries this test adds; deleted at the end, so the conftest does not fail the test for them."""
    first = len(awsRequestGuard.refused_requests)
    yield lambda: awsRequestGuard.refused_requests[first:]
    del awsRequestGuard.refused_requests[first:]


@pytest.mark.parametrize("service, call, named, host", [
    ("dynamodb", lambda c: c.describe_table(TableName="t"), "DynamoDB DescribeTable",
     "dynamodb.us-west-2.amazonaws.com"),
    ("s3", lambda c: c.head_bucket(Bucket="logs"), "S3 HeadBucket", "logs.s3.us-west-2.amazonaws.com"),
    ("lambda", lambda c: c.get_function(FunctionName="f"), "Lambda GetFunction", "lambda.us-west-2.amazonaws.com"),
    ("logs", lambda c: c.describe_log_groups(), "CloudWatch Logs DescribeLogGroups", "logs.us-west-2.amazonaws.com"),
], ids=["dynamodb", "s3-bucket-named-logs", "lambda", "logs"])
def test_an_unstubbed_request_is_refused_and_names_its_service(own_refused_requests, service, call, named, host):
    client = boto3.client(service, region_name=REGION)
    with pytest.raises(awsRequestGuard.RealRequestRefused, match=f"a real {named} request"):
        call(client)
    refused = own_refused_requests()
    assert [entry.description.rsplit(" ", 1)[0] for entry in refused] == [named]
    assert urlsplit(refused[0].description.rsplit(" ", 1)[1]).hostname == host
    assert refused[0].test.startswith("tests/test_awsRequestGuard.py::")
    assert refused[0].claimed is False


@pytest.mark.parametrize("url, loopback", [
    ("http://127.0.0.1:8080/2015-03-31/functions/f/invocations", True),
    ("http://127.10.0.3:4566/", True),
    ("http://localhost:4566/", True),
    ("http://[::1]:4566/", True),
    ("https://dynamodb.us-east-1.amazonaws.com/", False),
    ("https://127.0.0.1.example.com/", False),
    ("https://localhost.example.com/", False),
])
def test_only_loopback_requests_pass(url, loopback):
    assert awsRequestGuard.is_loopback_request(SimpleNamespace(url=url)) is loopback


def test_a_claimed_entry_is_not_reported_at_session_end(own_refused_requests):
    first = len(awsRequestGuard.refused_requests)
    awsRequestGuard.refused_requests.append(awsRequestGuard.RefusedRequest("S3 HeadObject https://x/", "t"))
    assert "S3 HeadObject https://x/ (during t)" in awsRequestGuard.unclaimed_descriptions()
    assert [str(entry) for entry in awsRequestGuard.claim(first)] == ["S3 HeadObject https://x/"]
    assert "S3 HeadObject https://x/ (during t)" not in awsRequestGuard.unclaimed_descriptions()


def test_an_unclaimed_entry_fails_a_passing_run_and_a_worker_hands_it_on(own_refused_requests, monkeypatch):
    awsRequestGuard.refused_requests.append(
        awsRequestGuard.RefusedRequest("DynamoDB GetItem https://x/", "a module fixture"))
    expected = "DynamoDB GetItem https://x/ (during a module fixture)"

    worker = SimpleNamespace(config=SimpleNamespace(workeroutput={}), exitstatus=pytest.ExitCode.OK)
    awsRequestGuard.finish_session(worker)
    assert expected in worker.config.workeroutput[awsRequestGuard.WORKEROUTPUT_KEY]

    # The controller fails the run with what the workers reported.
    monkeypatch.setattr(awsRequestGuard, "worker_unclaimed", [])
    monkeypatch.setattr(awsRequestGuard, "refused_requests", [])
    awsRequestGuard.collect_worker_entries(SimpleNamespace(workeroutput=worker.config.workeroutput))
    controller = SimpleNamespace(config=SimpleNamespace(), exitstatus=pytest.ExitCode.OK)
    awsRequestGuard.finish_session(controller)
    assert controller.exitstatus == pytest.ExitCode.TESTS_FAILED
    assert awsRequestGuard.unclaimed_descriptions() == [expected]

    interrupted = SimpleNamespace(config=SimpleNamespace(), exitstatus=pytest.ExitCode.INTERRUPTED)
    awsRequestGuard.finish_session(interrupted)
    assert interrupted.exitstatus == pytest.ExitCode.INTERRUPTED


STUBBED_LOGS_MODULE_SOURCE = """
import boto3

def build():
    global logs_client
    logs_client = boto3.client("logs", region_name=REGION)

def read(**kwargs):
    return logs_client.filter_log_events(**kwargs)

def describe():
    return logs_client.describe_log_groups()

build()
"""


@pytest.fixture
def stubbed_logs_module():
    """A module loaded from handleExecutionError.py's source path (not entered in sys.modules) that builds
    its own Logs client, as the handler does at import."""
    module = types.ModuleType("vams_test_stubbed_logs_module")
    module.__file__ = str(BACKEND_DIR / "backend" / "handlers" / "workflows" / "sfn" / "handleExecutionError.py")
    module.REGION = REGION
    exec(STUBBED_LOGS_MODULE_SOURCE, module.__dict__)
    return module


def test_a_listed_operation_answers_not_found_after_validation(
        stubbed_logs_module, own_refused_requests, monkeypatch):
    module = stubbed_logs_module
    with pytest.raises(module.logs_client.exceptions.ResourceNotFoundException):
        module.read(logGroupName="g")
    # The same answer from a call the test makes, and from another thread.
    with pytest.raises(module.logs_client.exceptions.ResourceNotFoundException):
        module.logs_client.filter_log_events(logGroupName="g")
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises(module.logs_client.exceptions.ResourceNotFoundException):
            pool.submit(module.read, logGroupName="g").result()
    with pytest.raises(botocore.exceptions.ParamValidationError):
        module.read(logGroupName="g", limit=0)
    # An operation the entry does not list still reaches the guard.
    with pytest.raises(awsRequestGuard.RealRequestRefused):
        module.describe()
    # A module that rebuilds its client (a reload) is matched by the client it holds at call time.
    module.build()
    with pytest.raises(module.logs_client.exceptions.ResourceNotFoundException):
        module.read(logGroupName="g")
    # A client a test creates and puts in the attribute gets no answer.
    module.logs_client = boto3.client("logs", region_name=REGION)
    with pytest.raises(awsRequestGuard.RealRequestRefused):
        module.read(logGroupName="g")
    # Outside a test (the conftest enters the defaults around each one) nothing is answered.
    module.build()
    monkeypatch.setattr(moduleClientStubs, "_active", 0)
    with pytest.raises(awsRequestGuard.RealRequestRefused):
        module.read(logGroupName="g")
    assert [entry.description.rsplit(" ", 1)[0] for entry in own_refused_requests()] == [
        "CloudWatch Logs DescribeLogGroups", "CloudWatch Logs FilterLogEvents", "CloudWatch Logs FilterLogEvents"]


def test_a_listed_operation_is_left_to_moto_while_it_serves(stubbed_logs_module):
    with mock_aws():
        stubbed_logs_module.build()
        stubbed_logs_module.logs_client.create_log_group(logGroupName="g")
        assert stubbed_logs_module.read(logGroupName="g")["events"] == []


def test_a_test_stubber_answers_before_the_default(stubbed_logs_module):
    from botocore.stub import Stubber
    with Stubber(stubbed_logs_module.logs_client) as stubber:
        stubber.add_response("filter_log_events", {"events": []}, {"logGroupName": "g"})
        assert stubbed_logs_module.read(logGroupName="g")["events"] == []


def test_every_listed_module_attribute_exists():
    for stub in moduleClientStubs.STUBS:
        source = (BACKEND_DIR / "backend" / stub.source).read_text(encoding="utf-8")
        assert f"\n{stub.attribute} = " in source, f"{stub.source} assigns no module-level {stub.attribute}"


GUARD_INTERNALS = ("refused_requests", "Endpoint._send", "Endpoint.make_request", "_unguarded_send",
                   "_unguarded_make_request")
GUARD_FILES = {"conftest.py", os.path.join("tests", "awsRequestGuard.py"),
               os.path.join("tests", "test_awsRequestGuard.py")}


def test_only_the_guard_and_its_own_tests_reach_its_internals():
    offenders = []
    for path in BACKEND_DIR.rglob("*.py"):
        relative = str(path.relative_to(BACKEND_DIR))
        if relative in GUARD_FILES or "node_modules" in path.parts or ".venv" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        offenders += [f"{relative}: {name}" for name in GUARD_INTERNALS if name in text]
    assert offenders == []


def test_models_common_writes_error_records_through_the_mock_audit_module():
    log_errors = importlib.import_module("models.common").log_errors
    assert log_errors.__code__.co_filename.endswith("tests/mocks/customLogging/auditLogging.py")
