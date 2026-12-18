#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Every client of this pipeline comes from catalogClients (adaptive retry); no Parameter Store, no Region literal."""

import os
import re

import pytest

from sysdata_catalog_harness import LAMBDA_DIR, load_local

pytestmark = pytest.mark.unit

CLIENT_CALL = re.compile(r"\bboto3\.(client|resource)\(")
PARAMETER_STORE = re.compile(r"[\"']ssm[\"']|\bget_parameters?(_by_path)?\(")


def scan(path):
    """The line numbers of the boto3 client or resource calls in one file."""
    with open(path, encoding="utf-8") as handle:
        return [number for number, line in enumerate(handle, 1) if CLIENT_CALL.search(line)]


def _lambda_sources():
    found = []
    for root, dirs, files in os.walk(LAMBDA_DIR):
        dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__")]
        found.extend(os.path.join(root, f) for f in files if f.endswith(".py"))
    return sorted(found)


def test_client_carries_the_adaptive_retry_configuration(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    clients = load_local("catalogClients")
    expected = {"mode": "adaptive", "total_max_attempts": 6}
    assert clients.client("s3").meta.config.retries == expected
    assert clients.client("glue").meta.config.retries == expected
    assert clients.table("t").meta.client.meta.config.retries == expected


def test_no_other_module_builds_a_boto3_client():
    files = [p for p in _lambda_sources()
             # The vendored CodeBuild wait handler is a deploy-time custom resource, not a pipeline step (its
             # adaptive client is the CAD STEP agent's, byte for byte).
             if os.path.basename(p) not in ("catalogClients.py", "manifestHelper.py", "catalogImageBuildWait.py")]
    names = {os.path.basename(p) for p in files}
    assert {"vamsExecuteAssetDataCatalogPipeline.py", "openPipeline.py", "pipelineEnd.py"} <= names
    for path in files:
        assert scan(path) == [], path


def test_the_scan_finds_a_client_call():
    """Positive control."""
    assert len(scan(os.path.join(LAMBDA_DIR, "catalogClients.py"))) == 3
    assert scan(os.path.join(LAMBDA_DIR, "manifestHelper.py"))


def test_no_module_reads_parameter_store():
    for path in _lambda_sources():
        with open(path, encoding="utf-8") as handle:
            assert not PARAMETER_STORE.search(handle.read()), path
    assert len(PARAMETER_STORE.findall('boto3.client("ssm").get_parameter(Name=n)')) == 2  # control


def test_no_module_names_a_region_literal():
    pattern = re.compile(r"[\"'](us|eu|ap|ca|sa|me|af|il|us-gov)-[a-z]+-\d[\"']")
    for path in _lambda_sources():
        with open(path, encoding="utf-8") as handle:
            assert not pattern.search(handle.read()), path


def test_open_pipeline_invoke_client_makes_one_attempt(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    clients = load_local("catalogClients")
    config = clients.open_pipeline_invoke_client().meta.config
    assert config.retries["total_max_attempts"] == 1
    assert config.read_timeout == 910 and config.connect_timeout == 10
    assert clients.OPEN_PIPELINE_READ_TIMEOUT_SECONDS > 900
