#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""CommitTask's handler: the envelope, the lease first and on every exit, the last lease retry, the write list and
the conditional-copy flag (moto)."""

import json
import time
from unittest import mock

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import AUX_KEY, EXECUTION, ROOT, RUN_KEY, RunWorld, client_error
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit


@pytest.fixture()
def make(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield RunWorld


def hold_lease(world, owner="exec-other"):
    world.states.update_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                             UpdateExpression="SET commitLeaseOwner = :o, commitLeaseExpiresAt = :e",
                             ExpressionAttributeValues={":o": owner, ":e": int(time.time()) + 900})


def test_the_handler_reads_the_envelope(make):
    world = make()
    world.item("/imu/a.csv")
    state = world.state()
    result = world.module.lambda_handler({"state": state, "retryCount": 0}, None)
    assert set(state) <= set(result) and "commit" in result
    with pytest.raises(KeyError):
        world.module.lambda_handler(state, None)


@pytest.mark.parametrize("retry", list(range(12)))
def test_a_held_lease_raises_at_once(make, retry):
    world = make()
    world.item("/imu/a.csv")
    hold_lease(world)
    state = world.state()
    world.s3.calls.clear()
    calls = []
    world.module.state_table = mock.MagicMock(wraps=world.states)
    with pytest.raises(world.module.commitLease.CommitLeaseHeld):
        world.module.lambda_handler({"state": state, "retryCount": retry}, None)
    # Nothing ran before the lease: no S3 call, no Glue call, and the first table call is the lease update.
    assert world.s3.calls == [] and world.glue.calls == []
    first = world.module.state_table.method_calls[0]
    assert first[0] == "update_item" and "commitLeaseOwner" in first[2]["UpdateExpression"]
    assert calls == []


def test_the_last_lease_retry_fails_with_the_conflict_code(make):
    world = make()
    world.item("/imu/a.csv")
    hold_lease(world)
    state = world.state()
    world.s3.calls.clear()
    result = world.commit(state, retry=12)
    assert result["outcome"]["error"] == "DataCatalogCommitConflict"
    assert world.record()["coverageCheckDue"] is True
    assert world.s3.named("put_object") == [] and world.glue.calls == []
    # The entry stays for the sweep, which deletes the run's unregistered folders.
    assert [r["executionId"] for r in world.record()["openRuns"]] == ["exec-1", EXECUTION]


def test_last_lease_retry_control_a_lease_free_run_writes_its_list(make):
    other = make()
    other.item("/imu/a.csv")
    other.s3.calls.clear()
    other.commit(retry=12)
    assert any(c["Key"].endswith("catalog-commit/writes.json") for c in other.s3.named("put_object"))


def _glue_error(world):
    world.glue.fail["create_table"] = [client_error("InternalServiceException")]


def _s3_error(world):
    original = world.s3.client.copy_object
    world.glue.fail.clear()

    class Breaker:
        def __getattr__(self, name):
            target = getattr(world.s3, name)
            if name == "list_object_versions":
                def listing(**kwargs):
                    if "/.vams-catalog/tables/" in kwargs.get("Prefix", ""):
                        raise client_error("InternalError")
                    return target(**kwargs)
                return listing
            return target
    world.module.s3 = Breaker()
    return original


@pytest.mark.parametrize("exit_path", ["committed", "superseded", "guardExhausted", "glueError", "s3Error"])
def test_the_lease_is_released_on_every_exit(make, exit_path):
    world = make()
    world.item("/imu/a.csv")
    state = world.state()
    if exit_path == "superseded":
        world.asset_record(state="deregistering")
    elif exit_path == "guardExhausted":
        original = world.states.update_item

        def bump(**kwargs):
            if "openRuns" in kwargs.get("ConditionExpression", ""):
                generation = int(world.record()["generation"])
                original(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                         UpdateExpression="SET generation = :g", ExpressionAttributeValues={":g": generation + 1})
            return original(**kwargs)
        world.module.state_table = mock.MagicMock(wraps=world.states)
        world.module.state_table.update_item.side_effect = bump
    elif exit_path == "glueError":
        _glue_error(world)
    elif exit_path == "s3Error":
        _s3_error(world)
    try:
        world.commit(state)
    except Exception:
        assert exit_path == "s3Error"
    assert world.record().get("commitLeaseOwner") is None


def test_the_write_list_is_under_the_run_prefix(make):
    world = make()
    world.item("/imu/a.csv")
    result = world.commit()
    key = AUX_KEY + "catalog-commit/writes.json"
    assert result["commit"]["writesS3Key"] == f"s3://aux-bucket/{key}"
    writes = world.aux_json(key)
    assert any(w["key"].startswith(f"{ROOT}.vams-catalog/tables/imu/{RUN_KEY}/") for w in writes)
    assert any(w["key"].endswith("file_index/" + RUN_KEY + "/part-all-00000.parquet") for w in writes)


def test_superseded_or_failed_run_lists_no_run_folder(make):
    world = make()
    world.item("/imu/a.csv")
    world.asset_record(state="deregistering")
    state = world.state(schema={"schemaWrite": {"key": ROOT + ".vams-catalog/schema.json", "versionId": "s1", "bytes": 3}})
    result = world.commit(state)
    assert result["commit"]["outcome"] == "superseded"
    writes = world.aux_json(AUX_KEY + "catalog-commit/writes.json")
    assert writes == [] and result["schema"]["schemaWrite"] == state["schema"]["schemaWrite"]


def test_a_failed_run_lists_no_run_folder(make):
    failed = make()
    failed.committed_table("imu", keys=("/o1.csv", "/o2.csv", "/o3.csv"))
    failed.committed_file_index()
    failed.item("/imu/a.csv")

    def errors(**kwargs):
        failed.glue.calls.append(("batch_update_partition", kwargs))
        return {"Errors": [{"PartitionValueList": [], "ErrorDetail": {"ErrorCode": "InternalServiceException"}}]}
    failed.glue.batch_update_partition = errors
    outcome = failed.commit()
    assert outcome["outcome"]["error"] == "DataCatalogCommitFailed"
    assert failed.aux_json(AUX_KEY + "catalog-commit/writes.json") == []


def test_failed_run_control_a_commit_lists_its_run_folders(make):
    control = make()
    control.item("/imu/a.csv")
    control.commit()
    keys = [w["key"] for w in control.aux_json(AUX_KEY + "catalog-commit/writes.json")]
    assert any(f"/imu/{RUN_KEY}/" in k for k in keys) and any(f"/file_index/{RUN_KEY}/" in k for k in keys)


@pytest.mark.parametrize("env_value, expected", [("true", True), ("false", False)])
def test_the_conditional_copy_flag_reaches_prepare_commit(make, env_value, expected):
    world = make(env={"DATA_CATALOG_CONDITIONAL_COPY_SUPPORTED": env_value})
    world.item("/imu/a.csv")
    seen = []
    real = world.module.catalogCommit.prepare_commit

    def spy(*args, **kwargs):
        seen.append(kwargs["conditional_copy_supported"])
        return real(*args, **kwargs)
    world.module.catalogCommit.prepare_commit = spy
    world.commit()
    assert seen == [expected]


def test_a_missing_asset_record_is_superseded(make):
    world = make()
    world.item("/imu/a.csv")
    world.states.delete_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"})
    result = world.commit()
    assert result["commit"]["outcome"] == "superseded"


def test_the_run_claims_are_released_on_a_recorded_failure(make):
    world = make()
    world.item("/imu/a.csv")
    world.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "CLAIM#a#b#c", "executionId": EXECUTION,
                                "expiresAt": 9_999_999_999})
    world.glue.fail["create_table"] = [client_error("AccessDeniedException")]
    result = world.commit()
    assert result["outcome"]["error"] == "DataCatalogGlueCatalogAccessDenied"
    assert world.row("CLAIM#a#b#c") is None
    assert [r["executionId"] for r in world.record()["openRuns"]] == ["exec-1", EXECUTION]


def test_logs_carry_ids_and_counts_only(make):
    world = make()
    world.item("/imu/secret name.csv")
    world.module.logger = mock.MagicMock()
    world.commit()
    logged = json.dumps([str(c) for c in world.module.logger.method_calls])
    assert "secret name" not in logged and "tok" not in logged.replace("stateKeys", "")
    assert load_local("catalogConstants") is not None
