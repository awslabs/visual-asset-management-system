#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The catalog lag metric (throughput item 6): one embedded metric format line per committed whole-asset run that was
the asset's pending run, from its ``pendingSince`` to the commit, with the asset as a property, not a dimension."""

import json

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import RunWorld
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

catalogLag = load_local("catalogLag")


def test_lag_seconds():
    assert catalogLag.lag_seconds("2026-12-17T10:00:00Z", 1797501720.0) == 120
    assert catalogLag.lag_seconds("2026-12-17T10:00:00.500+00:00", 1797501720.0) == 119
    assert catalogLag.lag_seconds("2026-12-17T10:05:00Z", 1797501720.0) == 0       # clock skew
    assert catalogLag.lag_seconds("not a time", 1797501720.0) is None
    assert catalogLag.lag_seconds(None, 1797501720.0) is None


def test_the_line_is_embedded_metric_format_with_the_function_as_the_only_dimension(monkeypatch, capsys):
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "vams-commit-fn")
    assert catalogLag.emit_lag("2026-12-17T10:00:00Z", "ak", "coalesced", "committed", now_epoch=1797501720.0)
    line = json.loads(capsys.readouterr().out.strip())
    [directive] = line["_aws"]["CloudWatchMetrics"]
    assert directive == {"Namespace": "VAMS/AssetDataCatalog", "Dimensions": [["FunctionName"]],
                         "Metrics": [{"Name": "CatalogLagSeconds", "Unit": "Seconds"}]}
    assert (line["FunctionName"], line["CatalogLagSeconds"], line["assetKey"]) == ("vams-commit-fn", 120, "ak")
    assert "databaseId" not in line and "assetId" not in line


def test_an_unreadable_time_writes_no_line(capsys):
    assert catalogLag.emit_lag("", "ak", "coalesced", "committed", now_epoch=1.0) is False
    assert capsys.readouterr().out == ""


@pytest.fixture()
def make(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield RunWorld


def _metric_lines(text):
    return [json.loads(line) for line in text.splitlines() if line.startswith("{") and '"_aws"' in line]


def test_a_committed_pending_run_writes_its_lag(make, capsys):
    world = make()
    world.item("/imu/a.csv")
    world.states.update_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                             UpdateExpression="SET pendingWholeAssetRunId = :r, pendingSince = :s",
                             ExpressionAttributeValues={":r": "direct", ":s": "2026-01-01T00:00:00Z"})
    result = world.module.lambda_handler({"state": world.state(), "retryCount": 0}, None)
    assert result["commit"]["outcome"] in ("committed", "noChange")
    [line] = _metric_lines(capsys.readouterr().out)
    assert line["CatalogLagSeconds"] > 0 and line["outcome"] == result["commit"]["outcome"]


def test_a_run_that_was_not_the_pending_run_writes_none(make, capsys):
    world = make()
    world.item("/imu/a.csv")
    world.module.lambda_handler({"state": world.state(), "retryCount": 0}, None)
    assert _metric_lines(capsys.readouterr().out) == []
