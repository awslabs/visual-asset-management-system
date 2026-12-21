/*
 * Copyright 2025 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as logs from "aws-cdk-lib/aws-logs";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";

/**
 * The one place that decides how a VAMS Step Functions state machine logs.
 *
 * Every state machine VAMS creates logs every state transition (level ALL) and never the state input
 * and output (`includeExecutionData: false`). Execution data would write values such as the pipeline
 * callback token into CloudWatch Logs. There is deliberately no setting that turns it back on. An
 * operator who needs the data of one run reads the execution history, which needs its own permission.
 *
 * State machines that VAMS builds at runtime (workflow definitions saved through the API) follow the
 * same rule in `backend/backend/common/workflows/stepfunctions_builder.py`.
 *
 * The synth guard test `infra/test/security/stateMachineLogging.test.ts` fails when a state machine
 * logs execution data or when the flag is set to true anywhere under `infra/lib`.
 */
export function stateMachineLogs(logGroup: logs.ILogGroup): sfn.LogOptions {
    return {
        destination: logGroup,
        includeExecutionData: false,
        level: sfn.LogLevel.ALL,
    };
}
