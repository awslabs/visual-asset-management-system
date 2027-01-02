# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The launch side of the workflow execution queue: a run under the cap takes a slot, a run over it is stored and
queued, a full queue refuses with 429, the lock lifetime grows by the queue wait only when the queue is on, and
a full queue refuses."""

import os
import sys
import types
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

for _name, _value in {
        "ASSET_STORAGE_TABLE_NAME": "t-assets", "WORKFLOW_STORAGE_TABLE_V2_NAME": "t-wf-v2",
        "PIPELINE_STORAGE_TABLE_V2_NAME": "t-pipe-v2", "PIPELINE_TEMPLATES_STORAGE_TABLE_NAME": "t-templates",
        "PIPELINE_TEMPLATE_TAG_SCHEMA_STORAGE_TABLE_NAME": "t-tagschema",
        "S3_ASSET_BUCKETS_STORAGE_TABLE_NAME": "t-buckets", "S3_ASSETAUXILIARY_STORAGE_BUCKET": "t-aux",
        "METADATA_SERVICE_LAMBDA_FUNCTION_NAME": "t-md-svc", "WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME": "t-exec-v2",
        "PIPELINE_EXECUTIONS_STORAGE_TABLE_NAME": "t-pexec",
        "PIPELINE_EXECUTION_INPUT_METADATA_STORAGE_TABLE_NAME": "t-pin-md",
        "PIPELINE_EXECUTION_INPUT_CONFIGURATION_STORAGE_TABLE_NAME": "t-pin-cfg",
        "WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE_NAME": "t-wf-inputs",
        "WORKFLOW_EXECUTION_CONFIGURATION_STORAGE_TABLE_NAME": "t-wf-cfg",
        "WORKFLOW_EXECUTION_QUEUE_STORAGE_TABLE_NAME": "queue"}.items():
    os.environ.setdefault(_name, _value)

if "common.workflows.stepfunctions_builder" not in sys.modules:
    _stub = types.ModuleType("common.workflows.stepfunctions_builder")
    _stub.get_task_builder = lambda *a, **k: None
    sys.modules["common.workflows.stepfunctions_builder"] = _stub

from backend.backend.handlers.workflows import executeWorkflow as ewv2  # noqa: E402

eq = ewv2.eqm
REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture
def queue(monkeypatch):
    monkeypatch.setenv(eq.ENV_ENABLED, "true")
    monkeypatch.setenv(eq.ENV_MAX_IN_FLIGHT, "2")
    monkeypatch.setenv(eq.ENV_MAX_QUEUED, "3")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        table = ddb.create_table(
            TableName="queue", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "lane", "KeyType": "HASH"}, {"AttributeName": "sortKey", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "lane", "AttributeType": "S"},
                                  {"AttributeName": "sortKey", "AttributeType": "S"}])
        monkeypatch.setattr(ewv2, "_queue_table_cache", {"table": table})
        monkeypatch.setattr(ewv2, "s3c", MagicMock())
        yield table


def _take(execution_id, workflow=None, system_context="", inputs=None):
    return ewv2._take_slot_or_enqueue(
        eq.config_from_env(), execution_id, workflow or {"isSystem": False}, "db", "wf", "arn:sm", {"k": 1},
        inputs if inputs is not None else [{"databaseId": "d", "assetId": "a"}], "bucket", "prefix/",
        system_context, lock_ttl=90000, first_pipeline_execution_id="P0")


@pytest.mark.unit
class TestTakeSlotOrEnqueue:
    def test_under_the_cap_the_run_starts_now(self, queue):
        assert _take("E1")["queueKey"] == "" and _take("E2")["queueKey"] == ""
        assert eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 2
        ewv2.s3c.put_object.assert_not_called()

    def test_over_the_cap_the_input_is_stored_and_the_run_queued(self, queue):
        _take("E1"), _take("E2")
        queued = _take("E3")
        assert queued["queueKey"].startswith("Q#") and queued["attributes"]["queueLane"] == eq.LANE_USER
        # The input travels on the queued row: nothing is written to the run bucket, so a refused enqueue
        # leaves nothing behind and the promoter reads no bucket.
        ewv2.s3c.put_object.assert_not_called()
        row = eq.list_queued(queue, eq.LANE_USER)[0]
        assert row["stateMachineArn"] == "arn:sm" and row["sfnInput"] == '{"k": 1}'
        assert row["firstPipelineExecutionId"] == "P0"

    def test_a_full_queue_refuses(self, queue):
        _take("E1"), _take("E2")
        for i in range(3):
            _take(f"Q{i}")
        with pytest.raises(ewv2.ExecutionQueueFull):
            _take("Q9")

    def test_system_runs_use_their_own_lane(self, queue):
        _take("E1"), _take("E2")
        assert _take("S1", workflow={"isSystem": True})["queueKey"] == ""
        assert _take("S2", system_context='{"a": 1}')["lane"] == eq.LANE_SYSTEM
        assert eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 2

    def test_a_failed_launch_gives_the_slot_back(self, queue):
        _take("E1")
        ewv2._release_slot_best_effort("E1", eq.LANE_USER)
        assert eq.get_counter(queue, eq.LANE_USER)["inFlight"] == 0


@pytest.mark.unit
class TestLockLifetime:
    def test_the_queue_wait_extends_the_lock_only_when_the_queue_is_on(self, monkeypatch):
        records = [{"executionConfig": {"taskTimeout": "60"}}]
        monkeypatch.setenv(eq.ENV_ENABLED, "false")
        off = ewv2._lock_ttl_seconds(records)
        monkeypatch.setenv(eq.ENV_ENABLED, "true")
        monkeypatch.setenv(eq.ENV_MAX_WAIT_HOURS, "24")
        assert ewv2._lock_ttl_seconds(records) == off + 24 * 3600


def _first_pipeline_row(execution_status):
    """Persist a two-step run with the given status and return what its pipeline rows say."""
    written = []
    table = MagicMock()
    table.put_item.side_effect = lambda Item, **_: written.append(Item)
    pipelines = [{"pipelineId": p, "databaseId": "GLOBAL", "_jobName": f"j-{p}",
                  "systemConfig": {"inputFileArity": "one"},
                  "executionConfig": {"executionType": "Lambda", "waitForCallback": "Disabled"}}
                 for p in ("p1", "p2")]
    workflow = {"workflowId": "wf", "databaseId": "db", "systemConfig": {"metadataInputs": {}}}
    with patch.object(ewv2.dynamodb, "Table", return_value=table):
        ewv2._persist_execution_records(
            execution_id="E1", workflow_arn="arn:sm", workflow_execution_arn="",
            workflow=workflow, pipeline_records=pipelines, resolved_configs={}, selected_inputs=[],
            asset_records={}, pipeline_execution_ids=["P0", "P1"], first_job_name="j-p1", run_bucket="b",
            metadata_envelope={}, output_database_id="", output_asset_id="", output_extension="",
            trigger_type_stored="Manual", executing_user="user@x", input_locations={},
            execution_group_id="", execution_status=execution_status)
    return {row["pipelineExecutionId"]: row for row in written if "pipelineExecutionId" in row
            and "executionStatus" in row}


@pytest.mark.unit
class TestFirstPipelineRowOfAQueuedRun:
    """A queued run has not started, so its first step must not claim RUNNING (API, CLI, MCP and web all show
    the stored row): the promoter sets it RUNNING with its start date when the run starts."""

    def test_a_queued_run_writes_its_first_step_new_with_no_start_date(self):
        rows = _first_pipeline_row(eq.EXECUTION_STATUS_QUEUED)
        assert rows["P0"]["executionStatus"] == "NEW"
        assert not rows["P0"].get("executionStartDate")
        assert rows["P1"]["executionStatus"] == "NEW"

    def test_a_started_run_writes_its_first_step_running(self):
        rows = _first_pipeline_row("RUNNING")
        assert rows["P0"]["executionStatus"] == "RUNNING"
        assert rows["P0"]["executionStartDate"]


@pytest.mark.unit
class TestQueueFullAnswer:
    """Lane L D5: the 429 of a full queue carries a stable error code beside the message, so a client tells it
    from throttling (and does not retry it) without matching text."""

    def test_the_code_is_stable(self):
        assert eq.QUEUE_FULL_ERROR_CODE == "WORKFLOW_EXECUTION_QUEUE_FULL"

    def test_the_429_body_carries_the_message_and_the_code(self):
        import inspect
        source = inspect.getsource(ewv2)
        block = source[source.index("except ExecutionQueueFull:"):]
        block = block[:block.index("except ", 10)]
        assert "statusCode=429" in block
        assert '{"message": eqm.QUEUE_FULL_MESSAGE, "code": eqm.QUEUE_FULL_ERROR_CODE}' in block
