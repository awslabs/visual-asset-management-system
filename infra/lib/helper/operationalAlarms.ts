/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Duration } from "aws-cdk-lib";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as sqs from "aws-cdk-lib/aws-sqs";
import { Construct } from "constructs";
import * as Config from "../../config/config";

/**
 * Operational alarms in the DLQ form the core dead-letter-queue alarms use: the 5-minute `Maximum` of a
 * metric above 0 for one period, missing data not breaching, and a name carrying the deployment
 * (`${config.name}-${config.app.baseStackName}-${nameSuffix}`).
 *
 * No alarm action is set: VAMS has no notification topic, and operators attach their own.
 */
export interface OperationalAlarmProps {
    config: Config.Config;
    id: string;
    nameSuffix: string;
    description: string;
}

function operationalAlarm(
    scope: Construct,
    props: OperationalAlarmProps,
    metric: cloudwatch.IMetric
): cloudwatch.Alarm {
    return new cloudwatch.Alarm(scope, props.id, {
        alarmName: `${props.config.name}-${props.config.app.baseStackName}-${props.nameSuffix}`,
        alarmDescription: props.description,
        metric,
        threshold: 0,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
}

/** An alarm on the visible messages of a queue (typically a dead-letter queue). */
export function queueBacklogAlarm(
    scope: Construct,
    props: OperationalAlarmProps & { queue: sqs.IQueue }
): cloudwatch.Alarm {
    return operationalAlarm(
        scope,
        props,
        props.queue.metricApproximateNumberOfMessagesVisible({
            period: Duration.minutes(5),
            statistic: cloudwatch.Stats.MAXIMUM,
        })
    );
}

/** An alarm on a function's `Errors` or `RecursiveInvocationsDropped` metric. */
export function functionMetricAlarm(
    scope: Construct,
    props: OperationalAlarmProps & {
        fn: lambda.IFunction;
        metricName: "Errors" | "RecursiveInvocationsDropped";
    }
): cloudwatch.Alarm {
    return operationalAlarm(
        scope,
        props,
        props.fn.metric(props.metricName, {
            period: Duration.minutes(5),
            statistic: cloudwatch.Stats.MAXIMUM,
        })
    );
}
