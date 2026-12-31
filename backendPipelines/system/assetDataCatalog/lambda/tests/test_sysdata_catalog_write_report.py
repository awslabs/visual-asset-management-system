#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""WriteReportTask on moto: the report and manifest, the status file of a recorded failure, the failureReason rules
the recorded skip, the listing skips and the Fargate recommendation switch."""

import json
from unittest import mock

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import AUX, AUX_KEY, OUTPUT, ROOT, RunWorld, client_error
from sysdata_catalog_harness import load_handler

pytestmark = pytest.mark.unit

ENV = {"ASSET_AUXILIARY_BUCKET_NAME": AUX, "ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table",
       "DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR": "false"}
RESULTS = "results/exec-2/"


@pytest.fixture()
def make(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield RunWorld


def reporter(world, **env):
    module = load_handler("writeReport", dict(ENV, **env))
    module.s3, module.state_table = world.s3, world.states
    return module


def output_path(world):
    # The results path is in the run-I/O area of the default asset bucket; here the auxiliary bucket stands in.
    return f"s3://{AUX}/pipelines/system-asset-data-catalog/exec-2/results/"


def read(world, name):
    return json.loads(world.raw.get_object(Bucket=AUX, Key=f"pipelines/system-asset-data-catalog/exec-2/results/{name}")
                      ["Body"].read())


def results(world):
    page = world.raw.list_objects_v2(Bucket=AUX, Prefix="pipelines/system-asset-data-catalog/exec-2/results/")
    return sorted(o["Key"].rsplit("/", 1)[-1] for o in page.get("Contents") or [])


def committed(world, **state_overrides):
    world.item("/imu/a.csv")
    state = world.state(outputS3AssetResultsPath=output_path(world), **state_overrides)
    return world.commit(state)


def test_success_writes_the_report_and_the_manifest_and_no_status(make):
    world = make()
    state = committed(world)
    reporter(world).lambda_handler(state)
    assert results(world) == ["data-catalog-catalog-report.json", "execution.outputs.json"]
    report = read(world, "data-catalog-catalog-report.json")
    assert report["outcome"] == "committed" and report["writes"]
    manifest = read(world, "execution.outputs.json")
    assert manifest["schemaVersion"] == 1 and manifest["directWrites"]
    # The write list was read from writesS3Key.
    reads = [c["Key"] for c in world.s3.named("get_object")]
    assert AUX_KEY + "catalog-commit/writes.json" in reads


def test_a_recorded_failure_writes_the_status_and_records_the_code(make):
    world = make()
    world.item("/imu/a.csv")
    world.glue.fail["create_table"] = [client_error("AccessDeniedException")]
    state = world.commit(world.state(outputS3AssetResultsPath=output_path(world)))
    state["outcome"] = {"status": "failed", "error": "DataCatalogCommitFailed", "cause": "c"}
    reporter(world).lambda_handler(state)
    assert "execution.status.json" in results(world)
    assert read(world, "execution.status.json") == {"status": "FAILED", "error": "DataCatalogCommitFailed",
                                                    "cause": "c"}
    assert world.record()["failureReason"] == "DataCatalogCommitFailed"


def test_a_recorded_failure_without_a_record_creates_none(make):
    world = make()
    world.states.delete_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"})
    state = {"databaseId": "db1", "assetId": "a1", "workflowExecutionId": "exec-2",
             "outputS3AssetResultsPath": output_path(world),
             "outcome": {"status": "failed", "error": "AssetNotSetForDataCatalog", "cause": "c"}}
    reporter(world).lambda_handler(state)
    assert world.row("ASSET") is None and "execution.status.json" in results(world)


def test_a_committed_run_keeps_the_commit_s_failure_reason(make):
    from sysdata_catalog_commit_run_world import IMU, LOGS
    world = make(tables=(IMU, LOGS))
    world.item("/imu/a.csv")
    world.item("/logs/l.csv", table="logs")
    world.glue.fail["create_table"] = [client_error("ResourceNumberLimitExceededException"), None]
    state = world.commit(world.state(outputS3AssetResultsPath=output_path(world)))
    reporter(world).lambda_handler(state)
    assert "execution.status.json" not in results(world)
    assert world.record()["failureReason"] == "DataCatalogTableRegistrationFailed"
    report = read(world, "data-catalog-catalog-report.json")
    assert any(t["action"] == "failed" for t in report["tables"])


def test_a_recorded_skip_is_a_success_with_nothing_done(make):
    world = make()
    state = {"databaseId": "db1", "assetId": "a1", "workflowExecutionId": "exec-2", "relativeFileKey": "/",
             "outputS3AssetResultsPath": output_path(world),
             "outcome": {"status": "skipped", "reason": "bucketNotConnected"}}
    module = reporter(world)
    module.state_table = mock.MagicMock(wraps=world.states)
    module.lambda_handler(state)
    report = read(world, "data-catalog-catalog-report.json")
    assert report["outcome"] == "noChange"
    assert report["skipped"] == [{"relativeFileKey": "/", "reason": "bucketNotConnected"}]
    assert "execution.status.json" not in results(world)
    assert read(world, "execution.outputs.json")["directWrites"] == []
    module.state_table.update_item.assert_not_called()


def test_listing_skips_reach_the_report(make):
    world = make()
    state = committed(world)
    world.raw.put_object(Bucket=AUX, Key=AUX_KEY + "catalog-plan/listing-skips.json",
                         Body=json.dumps([{"relativeFileKey": "//x.csv", "reason": "emptySegment"}]))
    state["counts"]["emptySegment"] = 1
    reporter(world).lambda_handler(state)
    report = read(world, "data-catalog-catalog-report.json")
    assert {"relativeFileKey": "//x.csv", "reason": "emptySegment"} in report["skipped"]
    assert report["outcome"] == "committed" and "outcome" not in state


def test_the_manifest_is_validated_before_it_is_written(make):
    world = make()
    state = committed(world)
    module = reporter(world)
    order = []
    real = module.outputsManifest.validate_outputs_manifest
    module.outputsManifest.validate_outputs_manifest = lambda m: (order.append("validate"), real(m))[1]
    real_put = world.s3.put_object

    def put(**kwargs):
        if kwargs["Key"].endswith("execution.outputs.json"):
            order.append("put")
        return real_put(**kwargs)
    module.s3 = mock.MagicMock(wraps=world.s3)
    module.s3.put_object.side_effect = put
    module.lambda_handler(state)
    assert order == ["validate", "put"]


@pytest.mark.parametrize("value, recommended", [("true", False), ("false", True)])
def test_the_fargate_switch_reaches_the_report(make, value, recommended):
    world = make()
    world.item("/imu/a.csv")
    world.item("/imu/big.csv", table=None, status="failed", reason="extractTimeout")
    state = world.commit(world.state(outputS3AssetResultsPath=output_path(world)))
    reporter(world, DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR=value).lambda_handler(state)
    entry = next(e for e in read(world, "data-catalog-catalog-report.json")["skipped"]
                 if e["reason"] == "extractTimeout")
    assert ("recommendation" in entry) is recommended


def test_superseded_run_lists_only_schema_json(make):
    world = make()
    world.item("/imu/a.csv")
    world.asset_record(state="deregistering")
    schema_write = {"key": ROOT + ".vams-catalog/schema.json", "versionId": "s1", "bytes": 3}
    state = world.commit(world.state(outputS3AssetResultsPath=output_path(world),
                                     schema={"schemaWrite": schema_write}))
    reporter(world).lambda_handler(state)
    entries = read(world, "execution.outputs.json")["directWrites"]
    assert [e["relativeFileKey"] for e in entries] == ["/.vams-catalog/schema.json"]


def test_superseded_control_a_commit_lists_its_parts(make):
    world = make()
    world.item("/imu/a.csv")
    schema_write = {"key": ROOT + ".vams-catalog/schema.json", "versionId": "s1", "bytes": 3}
    state = world.commit(world.state(outputS3AssetResultsPath=output_path(world),
                                     schema={"schemaWrite": schema_write}))
    reporter(world).lambda_handler(state)
    keys = [e["relativeFileKey"] for e in read(world, "execution.outputs.json")["directWrites"]]
    assert keys[0] == "/.vams-catalog/schema.json" and any("/.vams-catalog/tables/imu/" in k for k in keys)


def test_an_object_outside_the_run_prefix_is_refused(make):
    world = make()
    state = committed(world)
    state["commit"]["writesS3Key"] = "s3://other-bucket/pipelines/x/writes.json"
    with pytest.raises(Exception):
        reporter(world).lambda_handler(state)
    assert OUTPUT
