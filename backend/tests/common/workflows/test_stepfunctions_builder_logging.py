# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""#345: workflow state machines built at runtime log every state transition but never execution data.

Execution data (state input and output) would put values such as the pipeline callback token into the
workflow log group. CDK machines follow the same rule through `infra/lib/helper/stateMachineLogging.ts`
(guard: `infra/test/security/stateMachineLogging.test.ts`). There is no setting that turns it back on.
"""

from unittest.mock import Mock

import pytest

from backend.backend.common.workflows import stepfunctions_builder as sfb

ROLE = "arn:aws:iam::123456789012:role/test-role"
LOG_GROUP = "arn:aws:logs:us-east-1:123456789012:log-group:test"
MACHINE = "arn:aws:states:us-east-1:123456789012:stateMachine:test"
DEFINITION = {"StartAt": "S", "States": {"S": {"Type": "Pass", "End": True}}}


def _expected_logging():
    return {
        "level": "ALL",
        "includeExecutionData": False,
        "destinations": [{"cloudWatchLogsLogGroup": {"logGroupArn": LOG_GROUP}}],
    }


def test_create_state_machine_sends_no_execution_data():
    client = Mock()
    client.create_state_machine.return_value = {"stateMachineArn": MACHINE}
    sfb.create_state_machine(client, "test", DEFINITION, ROLE, LOG_GROUP)
    assert client.create_state_machine.call_args.kwargs["loggingConfiguration"] == _expected_logging()


@pytest.mark.parametrize("publish", [False, True])
def test_update_state_machine_sends_no_execution_data(publish):
    client = Mock()
    client.update_state_machine.return_value = {"stateMachineVersionArn": MACHINE + ":1"}
    sfb.update_state_machine(client, MACHINE, DEFINITION, ROLE, LOG_GROUP, publish=publish)
    assert client.update_state_machine.call_args.kwargs["loggingConfiguration"] == _expected_logging()


def test_the_constant_is_false_and_is_the_only_source_of_the_flag():
    assert sfb.STATE_MACHINE_LOGGING_INCLUDE_EXECUTION_DATA is False
    import inspect

    source = inspect.getsource(sfb)
    assert "'includeExecutionData': True" not in source
    assert '"includeExecutionData": True' not in source
