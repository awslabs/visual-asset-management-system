# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A fileUpload trigger launch refused because the workflow's state machine could not be brought up to
date (the lazy redeploy of a pre-2.7 workflow, or a pipeline refresh, failed) is recorded as a SKIPPED
execution with the reason, instead of only a dispatcher log line. The caller still gets the retryable
409, a manual launch records nothing, and records for one workflow, input asset and reason aggregate.
A launch that fails one of its other checks first answers that check and records nothing."""

import json
from unittest.mock import patch

import pytest

from tests.handlers.workflows.test_skipped_trigger_launch_records import (  # noqa: E402
    EXEC_MOD, ONE_FILE, _ConfigTable, _InputsTable, _MainTable, _cross_call_event, er, ewv2,
)
from tests.handlers.workflows.test_execute_per_input_file_version_lock import (  # noqa: E402
    _LockTable, _run,
)
from backend.backend.models.common import general_error  # noqa: E402

EXEC_MOD_RESOLVE = f"{EXEC_MOD}._resolve_and_authorize_assets"

REASON = "Unsupported pipeline execution type: Bogus"


def _refusal(event=None):
    return general_error(status_code=409, body={"message": f"{ewv2.STALE_DEPLOYMENT_MESSAGE} {REASON}"},
                         event=event or {})


def _launch(main, inputs, config, event=None, tokens=("SYSTEM_USER",)):
    with patch(f"{EXEC_MOD}._ensure_current_deployment", side_effect=lambda *a, **k: _refusal()):
        return _run(_LockTable(), restriction="perAsset", tokens=tokens,
                    event=event if event is not None else _cross_call_event(), main_table=main,
                    inputs_table=inputs, config_table=config)


@pytest.mark.unit
class TestTriggerLaunchRefusedForItsDeployment:
    def test_the_refusal_is_recorded_with_its_reason_and_still_answers_409(self):
        journal = []
        main, inputs, config = (_MainTable(journal=journal), _InputsTable(journal=journal),
                                _ConfigTable(journal=journal))
        response, sfn, _log, _stop = _launch(main, inputs, config)
        assert response["statusCode"] == 409
        sfn.start_execution.assert_not_called()
        assert journal == ["config", "inputs", "main"]
        update = main.updates[0]
        values, names = update["ExpressionAttributeValues"], update["ExpressionAttributeNames"]
        by_attribute = {v: values[":" + k[1:]] for k, v in names.items() if k.startswith("#a")}
        assert by_attribute["executionStatus"] == er.EXECUTION_STATUS_SKIPPED
        assert by_attribute["skipScope"] == "deployment"
        assert REASON in by_attribute["skipReason"]
        assert by_attribute["blockingExecutionId"] == ""
        assert inputs.puts[0]["assetId"] == "a1"

    def test_one_workflow_and_reason_land_on_one_record(self):
        ids = []
        for _ in range(2):
            main, inputs, config = _MainTable(), _InputsTable(), _ConfigTable()
            _launch(main, inputs, config)
            ids.append(main.updates[0]["Key"]["workflowExecutionId"])
        assert ids[0] == ids[1]

    def test_uploads_into_two_assets_land_on_two_records(self):
        # Each record's read check and re-run cover only the assets of its own uploads, as for a
        # perAsset lock conflict, so an upload in another asset or database never joins it.
        ids, assets = [], []
        for database_id, asset_id in (("db1", "a1"), ("db2", "b9")):
            main, inputs, config = _MainTable(), _InputsTable(), _ConfigTable()
            body = dict(ONE_FILE, inputFiles=[
                {"databaseId": database_id, "assetId": asset_id, "relativeFileKey": "/f.glb"}])
            _launch(main, inputs, config, event=_cross_call_event(body))
            ids.append(main.updates[0]["Key"]["workflowExecutionId"])
            assets.append({(row["databaseId"], row["assetId"]) for row in inputs.puts})
        assert ids[0] != ids[1]
        assert assets == [{("db1", "a1")}, {("db2", "b9")}]

    @pytest.mark.parametrize("status", [400, 403, 404])
    def test_a_launch_failing_its_input_checks_answers_that_check_and_records_nothing(self, status):
        # The refusal waits until the inputs are resolved and authorized (step 5); a deleted, denied or
        # invalid input answers that check, as the same launch would on an up-to-date workflow.
        main, inputs, config = _MainTable(), _InputsTable(), _ConfigTable()
        failed = general_error(status_code=status, body={"message": "input check"}, event={})
        with patch(EXEC_MOD_RESOLVE, return_value=(failed, {}, None, None)):
            response, sfn, _log, _stop = _launch(main, inputs, config)
        assert response["statusCode"] == status
        sfn.start_execution.assert_not_called()
        assert main.updates == [] and inputs.puts == [] and config.puts == []

    def test_a_manual_launch_is_refused_and_records_nothing(self):
        main, inputs, config = _MainTable(), _InputsTable(), _ConfigTable()
        event = _cross_call_event(dict(ONE_FILE, triggerType="manual"))
        response, _sfn, _log, _stop = _launch(main, inputs, config, event=event)
        assert response["statusCode"] == 409
        assert main.updates == [] and inputs.puts == [] and config.puts == []

    def test_a_failed_record_write_still_answers_409(self):
        main, inputs, config = _MainTable(fail=True), _InputsTable(), _ConfigTable()
        response, _sfn, _log, _stop = _launch(main, inputs, config)
        assert response["statusCode"] == 409
        assert json.loads(response["body"])["message"].startswith(ewv2.STALE_DEPLOYMENT_MESSAGE)
