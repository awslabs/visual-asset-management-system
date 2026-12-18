/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset Data Catalog add-on: the launch backlog and catalog lag alarms (throughput item 6).
 *
 * The load test showed the launch queue at 0 visible and an oldest-message age near 0 while hundreds of delayed
 * launches waited (a wait is a new send, so its age restarts), and no alarm fired. These alarms read the delayed
 * and the visible launches together, the age of the oldest visible launch, and the catalog lag the commit step
 * writes (catalogLag.py). Like the other operational alarms they carry no action: VAMS has no notification topic,
 * and operators attach their own.
 */

import { Duration } from "aws-cdk-lib";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as sqs from "aws-cdk-lib/aws-sqs";
import { Construct } from "constructs";
import * as Config from "../../../../config/config";

/** Launches waiting (delayed plus visible) above which, for 15 minutes, the backlog alarm fires. */
export const CATALOG_LAUNCH_BACKLOG_THRESHOLD = 500;
/** Age of the oldest visible launch, in seconds, above which, for 15 minutes, the age alarm fires. */
export const CATALOG_LAUNCH_OLDEST_AGE_THRESHOLD_SECONDS = 900;
/** Largest catalog lag, in seconds, above which, for 15 minutes, the lag alarm fires. */
export const CATALOG_LAG_THRESHOLD_SECONDS = 3600;
/** The lag metric the commit step writes (catalogLag.py NAMESPACE, METRIC, DIMENSION). */
export const CATALOG_LAG_NAMESPACE = "VAMS/AssetDataCatalog";
export const CATALOG_LAG_METRIC = "CatalogLagSeconds";

const PERIOD = Duration.minutes(5);
const EVALUATION_PERIODS = 3;

function alarm(
    scope: Construct,
    config: Config.Config,
    id: string,
    nameSuffix: string,
    description: string,
    metric: cloudwatch.IMetric,
    threshold: number
): cloudwatch.Alarm {
    return new cloudwatch.Alarm(scope, id, {
        alarmName: `${config.name}-${config.app.baseStackName}-${nameSuffix}`,
        alarmDescription: description,
        metric,
        threshold,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: EVALUATION_PERIODS,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
}

/**
 * The three alarms: launches waiting (delayed plus visible), the oldest visible launch, and the catalog lag. The lag
 * alarm is built only when the commit function is known (the catalog pipeline is built).
 */
export function catalogBacklogAlarms(
    scope: Construct,
    config: Config.Config,
    launchQueue: sqs.IQueue,
    commitFunction?: lambda.IFunction
): cloudwatch.Alarm[] {
    const stat = { period: PERIOD, statistic: cloudwatch.Stats.MAXIMUM };
    const waiting = new cloudwatch.MathExpression({
        expression: "delayed + visible",
        usingMetrics: {
            delayed: launchQueue.metricApproximateNumberOfMessagesDelayed(stat),
            visible: launchQueue.metricApproximateNumberOfMessagesVisible(stat),
        },
        period: PERIOD,
        label: "Catalog launches waiting (delayed + visible)",
    });
    const alarms = [
        alarm(
            scope,
            config,
            "AssetDataCatalogLaunchBacklogAlarm",
            "assetDataCatalogLaunchBacklog",
            `More than ${CATALOG_LAUNCH_BACKLOG_THRESHOLD} catalog launches have waited (delayed or visible) for 15 minutes: the launch slots cannot keep up. See the add-on's Throughput and Capacity page.`,
            waiting,
            CATALOG_LAUNCH_BACKLOG_THRESHOLD
        ),
        alarm(
            scope,
            config,
            "AssetDataCatalogLaunchAgeAlarm",
            "assetDataCatalogLaunchAge",
            `The oldest visible catalog launch has been older than ${CATALOG_LAUNCH_OLDEST_AGE_THRESHOLD_SECONDS} s for 15 minutes: the launcher is not consuming its queue. Inspect the catalogLauncher function's logs.`,
            launchQueue.metricApproximateAgeOfOldestMessage(stat),
            CATALOG_LAUNCH_OLDEST_AGE_THRESHOLD_SECONDS
        ),
    ];
    if (commitFunction) {
        alarms.push(
            alarm(
                scope,
                config,
                "AssetDataCatalogLagAlarm",
                "assetDataCatalogLag",
                `A committed catalog run covered a change older than ${CATALOG_LAG_THRESHOLD_SECONDS} s, for 15 minutes. Find the assets with Logs Insights on the commit function's log group: filter CatalogLagSeconds > ${CATALOG_LAG_THRESHOLD_SECONDS} | stats max(CatalogLagSeconds) by assetKey.`,
                new cloudwatch.Metric({
                    namespace: CATALOG_LAG_NAMESPACE,
                    metricName: CATALOG_LAG_METRIC,
                    dimensionsMap: { FunctionName: commitFunction.functionName },
                    ...stat,
                }),
                CATALOG_LAG_THRESHOLD_SECONDS
            )
        );
    }
    return alarms;
}
