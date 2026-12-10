# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""#345: the v2.6 to v2.7 ``workflowStateMachineLogging`` migration step.

The step (infra/deploymentDataMigration/v2.6_to_v2.7/upgrade/workflow_state_machine_logging.py) is tested
from the backend's side because the migration tree carries no committed tests (infra Development Rule 6).

It turns execution data off on each run-time workflow state machine and on the published version the
workflow record names (a version is an immutable snapshot of the logging configuration), reports first,
changes only the logging configuration, is idempotent, and treats a missing machine as a report line.
"""

import importlib.util
import json
import pathlib
import sys

import pytest
from botocore.exceptions import ClientError

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3].parent
UPGRADE_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "v2.6_to_v2.7" / "upgrade"


def _load():
    spec = importlib.util.spec_from_file_location("wsml_for_tests", UPGRADE_DIR / "workflow_state_machine_logging.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


W = _load()

ACCOUNT = "123456789012"
GROUP = f"arn:aws:logs:us-east-1:{ACCOUNT}:log-group:/aws/vendedlogs/vamsPipelineWorkflows"
ROLE = f"arn:aws:iam::{ACCOUNT}:role/oldprefix-workflowRole"


def _arn(name):
    return f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:{name}"


def _error(code, message=None):
    return ClientError({"Error": {"Code": code, "Message": code if message is None else message}}, "op")


class FakeSfn:
    """Step Functions with revisions and versions; records every mutating call."""

    def __init__(self):
        self.machines = {}  # arn -> logging configuration of the current revision
        self.versions = {}  # version arn -> logging configuration at publish time
        self.calls = []
        self.fail_with = {}  # arn -> error code (or (code, message)) raised by update/publish

    def add(self, name, include_data, version=None, version_has_data=None):
        arn = _arn(name)
        self.machines[arn] = {"level": "ALL", "includeExecutionData": include_data,
                              "destinations": [{"cloudWatchLogsLogGroup": {"logGroupArn": GROUP}}]}
        if version:
            self.versions[f"{arn}:{version}"] = {
                **self.machines[arn],
                "includeExecutionData": include_data if version_has_data is None else version_has_data}
        return arn

    def describe_state_machine(self, stateMachineArn):
        if stateMachineArn in self.versions:
            return {"stateMachineArn": stateMachineArn, "loggingConfiguration": self.versions[stateMachineArn]}
        if stateMachineArn in self.machines:
            return {"stateMachineArn": stateMachineArn, "roleArn": ROLE,
                    "loggingConfiguration": self.machines[stateMachineArn]}
        raise _error("StateMachineDoesNotExist")

    def _publish(self, arn):
        number = 1 + len([v for v in self.versions if v.startswith(arn + ":")])
        version_arn = f"{arn}:{number}"
        self.versions[version_arn] = dict(self.machines[arn])
        return version_arn

    def update_state_machine(self, stateMachineArn, loggingConfiguration=None, publish=False, **kwargs):
        self.calls.append(("update", stateMachineArn, dict(kwargs), loggingConfiguration, publish))
        assert not kwargs, "only the logging configuration and publish may be sent"
        if stateMachineArn in self.fail_with:
            failure = self.fail_with[stateMachineArn]
            raise _error(*failure) if isinstance(failure, tuple) else _error(failure)
        self.machines[stateMachineArn] = loggingConfiguration
        return {"stateMachineVersionArn": self._publish(stateMachineArn)} if publish else {}

    def publish_state_machine_version(self, stateMachineArn):
        self.calls.append(("publish", stateMachineArn))
        return {"stateMachineVersionArn": self._publish(stateMachineArn)}


class FakeDynamo:
    def __init__(self, rows):
        self.rows = {(r["databaseId"], r["workflowId"]): dict(r) for r in rows}
        self.updates = []

    def scan(self, **kwargs):
        items = [{k: {"S": v} for k, v in row.items()} for row in self.rows.values()]
        return {"Items": items}

    def update_item(self, TableName, Key, UpdateExpression, ConditionExpression, ExpressionAttributeValues):
        key = (Key["databaseId"]["S"], Key["workflowId"]["S"])
        row = self.rows[key]
        if row.get("workflowVersionArn") != ExpressionAttributeValues[":old"]["S"]:
            raise _error("ConditionalCheckFailedException")
        row["workflowVersionArn"] = ExpressionAttributeValues[":new"]["S"]
        self.updates.append((key, row["workflowVersionArn"]))


def _row(workflow_id, arn, version=""):
    row = {"databaseId": "db1", "workflowId": workflow_id, "workflow_arn": arn}
    if version:
        row["workflowVersionArn"] = version
    return row


def _run(sfn, dynamo, tmp_path, dry_run, **kwargs):
    return W.run_workflow_state_machine_logging(
        sfn, dynamo, "workflow-table", dry_run, str(tmp_path), sleep=lambda _s: None, **kwargs)


def _report(result):
    return [json.loads(line) for line in pathlib.Path(result["report"]).read_text().splitlines()]


def test_dry_run_lists_machines_with_data_and_changes_nothing(tmp_path):
    sfn = FakeSfn()
    on = sfn.add("on", True, version="1")
    off = sfn.add("off", False, version="1")
    dynamo = FakeDynamo([_row("on", on, on + ":1"), _row("off", off, off + ":1")])

    result = _run(sfn, dynamo, tmp_path, dry_run=True)

    assert result["counts"][W.OUTCOME_WOULD_UPDATE] == 1
    assert result["counts"][W.OUTCOME_ALREADY_OFF] == 1
    assert sfn.calls == [] and dynamo.updates == []
    assert W.exit_status(result) == 0


def test_execute_sends_only_the_logging_configuration_and_publishes(tmp_path):
    sfn = FakeSfn()
    on = sfn.add("on", True, version="1")
    dynamo = FakeDynamo([_row("on", on, on + ":1")])

    result = _run(sfn, dynamo, tmp_path, dry_run=False)

    assert result["counts"][W.OUTCOME_UPDATED] == 1
    (kind, arn, extra, logging, publish), = sfn.calls
    assert (kind, arn, extra, publish) == ("update", on, {}, True)
    # level and destination stay as they were; only the data flag changes
    assert logging == {"level": "ALL", "includeExecutionData": False,
                       "destinations": [{"cloudWatchLogsLogGroup": {"logGroupArn": GROUP}}]}
    # the workflow record now names a version that does not log data
    assert dynamo.rows[("db1", "on")]["workflowVersionArn"] == on + ":2"
    assert sfn.versions[on + ":2"]["includeExecutionData"] is False
    assert _report(result)[0]["recordUpdated"] is True


def test_a_second_run_changes_nothing(tmp_path):
    sfn = FakeSfn()
    on = sfn.add("on", True, version="1")
    dynamo = FakeDynamo([_row("on", on, on + ":1")])
    _run(sfn, dynamo, tmp_path, dry_run=False)
    calls_after_first = len(sfn.calls)

    again = _run(sfn, dynamo, tmp_path, dry_run=False)

    assert len(sfn.calls) == calls_after_first
    assert again["counts"][W.OUTCOME_UPDATED] == 0
    assert again["counts"][W.OUTCOME_ALREADY_OFF] == 1


def test_a_version_that_still_logs_data_gets_a_new_version_even_when_the_revision_is_off(tmp_path):
    sfn = FakeSfn()
    arn = sfn.add("m", False, version="1", version_has_data=True)
    dynamo = FakeDynamo([_row("m", arn, arn + ":1")])

    result = _run(sfn, dynamo, tmp_path, dry_run=False)

    assert [c[0] for c in sfn.calls] == ["publish"]
    assert result["counts"][W.OUTCOME_UPDATED] == 1
    assert dynamo.rows[("db1", "m")]["workflowVersionArn"] == arn + ":2"


def test_a_workflow_saved_meanwhile_keeps_its_own_version(tmp_path):
    sfn = FakeSfn()
    on = sfn.add("on", True, version="1")
    dynamo = FakeDynamo([_row("on", on, on + ":1")])
    original_update = sfn.update_state_machine

    def save_in_between(*args, **kwargs):
        dynamo.rows[("db1", "on")]["workflowVersionArn"] = on + ":9"  # a save published its own version
        return original_update(*args, **kwargs)

    sfn.update_state_machine = save_in_between

    result = _run(sfn, dynamo, tmp_path, dry_run=False)

    assert dynamo.rows[("db1", "on")]["workflowVersionArn"] == on + ":9"
    assert _report(result)[0]["recordUpdated"] is False


def test_a_workflow_with_no_recorded_version_updates_the_revision_only(tmp_path):
    sfn = FakeSfn()
    on = sfn.add("on", True)
    dynamo = FakeDynamo([_row("on", on)])

    _run(sfn, dynamo, tmp_path, dry_run=False)

    (_, _, _, _, publish), = sfn.calls
    assert publish is False and dynamo.updates == []


def test_a_missing_state_machine_is_reported_not_fatal(tmp_path):
    sfn = FakeSfn()
    on = sfn.add("on", True, version="1")
    dynamo = FakeDynamo([_row("gone", _arn("gone"), _arn("gone") + ":1"), _row("on", on, on + ":1")])

    result = _run(sfn, dynamo, tmp_path, dry_run=False)

    assert result["counts"][W.OUTCOME_MISSING] == 1
    assert result["counts"][W.OUTCOME_UPDATED] == 1
    assert W.exit_status(result) == 0


def test_a_failure_is_reported_and_the_run_continues(tmp_path):
    sfn = FakeSfn()
    bad = sfn.add("bad", True, version="1")
    good = sfn.add("good", True, version="1")
    sfn.fail_with[bad] = "AccessDeniedException"
    dynamo = FakeDynamo([_row("bad", bad, bad + ":1"), _row("good", good, good + ":1")])

    result = _run(sfn, dynamo, tmp_path, dry_run=False)

    assert result["counts"][W.OUTCOME_FAILED] == 1
    assert result["counts"][W.OUTCOME_UPDATED] == 1
    assert W.exit_status(result) == 1


ROLE_REFUSAL = ("Neither the global service principal states.amazonaws.com, nor the regional one is "
                "authorized to assume the provided role.")


def test_a_failure_keeps_the_service_message(tmp_path):
    sfn = FakeSfn()
    bad = sfn.add("bad", True, version="1")
    sfn.fail_with[bad] = ("ValidationException", "Invalid Logging Configuration")
    dynamo = FakeDynamo([_row("bad", bad, bad + ":1")])

    [line] = _report(_run(sfn, dynamo, tmp_path, dry_run=False))

    assert line["outcome"] == W.OUTCOME_FAILED
    assert line["error"] == "ValidationException"
    assert line["errorMessage"] == "Invalid Logging Configuration"
    assert "reason" not in line


def test_a_role_step_functions_cannot_assume_is_named_with_its_repair(tmp_path):
    """A workflow whose role an IAM role-name change deleted: report the cause and the save (#2606)."""
    sfn = FakeSfn()
    bad = sfn.add("bad", True, version="1")
    sfn.fail_with[bad] = ("AccessDeniedException", ROLE_REFUSAL)
    dynamo = FakeDynamo([_row("bad", bad, bad + ":1")])
    logged = []

    result = _run(sfn, dynamo, tmp_path, dry_run=False, log=logged.append)
    [line] = _report(result)

    assert line["outcome"] == W.OUTCOME_FAILED
    assert line["error"] == "AccessDeniedException"
    assert line["errorMessage"] == ROLE_REFUSAL
    assert line["reason"] == W.REASON_ROLE_NOT_ASSUMABLE
    assert line["roleArn"] == ROLE
    assert "save the workflow again" in line["remedy"]
    [console] = [entry for entry in logged if "db1:bad" in entry]
    assert ROLE in console and "save the workflow again" in console
    assert ".." not in console
    assert W.exit_status(result) == 1


def test_the_runners_own_access_denial_is_not_called_a_role_problem(tmp_path):
    sfn = FakeSfn()
    bad = sfn.add("bad", True, version="1")
    sfn.fail_with[bad] = ("AccessDeniedException", "User: arn:aws:iam::123456789012:user/op is not "
                          "authorized to perform: states:UpdateStateMachine")
    dynamo = FakeDynamo([_row("bad", bad, bad + ":1")])

    [line] = _report(_run(sfn, dynamo, tmp_path, dry_run=False))

    assert line["error"] == "AccessDeniedException"
    assert "states:UpdateStateMachine" in line["errorMessage"]
    assert "reason" not in line and "remedy" not in line


def test_throttling_is_retried_with_backoff(tmp_path):
    sfn = FakeSfn()
    on = sfn.add("on", True, version="1")
    dynamo = FakeDynamo([_row("on", on, on + ":1")])
    real = sfn.update_state_machine
    attempts = []

    def flaky(*args, **kwargs):
        attempts.append(1)
        if len(attempts) < 3:
            raise _error("ThrottlingException")
        return real(*args, **kwargs)

    sfn.update_state_machine = flaky

    result = _run(sfn, dynamo, tmp_path, dry_run=False)

    assert len(attempts) == 3
    assert result["counts"][W.OUTCOME_UPDATED] == 1


def test_the_per_run_limit_defers_the_rest_and_a_rerun_resumes(tmp_path):
    sfn = FakeSfn()
    rows = []
    for index in range(3):
        arn = sfn.add(f"m{index}", True, version="1")
        rows.append(_row(f"m{index}", arn, arn + ":1"))
    dynamo = FakeDynamo(rows)

    first = _run(sfn, dynamo, tmp_path, dry_run=False, limit=2)
    assert first["counts"][W.OUTCOME_UPDATED] == 2 and first["counts"][W.OUTCOME_DEFERRED] == 1
    assert W.exit_status(first) == 1

    second = _run(sfn, dynamo, tmp_path, dry_run=False, limit=2)
    assert second["counts"][W.OUTCOME_UPDATED] == 1 and second["counts"][W.OUTCOME_DEFERRED] == 0
    assert W.exit_status(second) == 0


def test_rows_without_a_state_machine_are_not_listed(tmp_path):
    sfn = FakeSfn()
    dynamo = FakeDynamo([{"databaseId": "db1", "workflowId": "empty"}])

    result = _run(sfn, dynamo, tmp_path, dry_run=True)

    assert result["counts"]["workflows"] == 0


def test_the_migration_script_registers_the_step():
    source = (UPGRADE_DIR / "v2.6_to_v2.7_migration.py").read_text()
    assert "'workflowStateMachineLogging'" in source
    assert "run_workflow_state_machine_logging_step" in source
    assert "workflowStateMachineLogging" in (UPGRADE_DIR / "run_migration.ps1").read_text()


@pytest.mark.parametrize("description,expected", [
    (None, False),
    ({}, False),
    ({"loggingConfiguration": {}}, False),
    ({"loggingConfiguration": {"includeExecutionData": False}}, False),
    ({"loggingConfiguration": {"includeExecutionData": True}}, True),
])
def test_includes_execution_data(description, expected):
    assert W.includes_execution_data(description) is expected
