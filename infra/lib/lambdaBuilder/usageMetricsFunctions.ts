/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as path from "path";
import { Construct } from "constructs";
import { Aws, Duration } from "aws-cdk-lib";
import * as sqs from "aws-cdk-lib/aws-sqs";
import * as kms from "aws-cdk-lib/aws-kms";
import * as iam from "aws-cdk-lib/aws-iam";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { NagSuppressions } from "cdk-nag";
import { storageResources } from "../nestedStacks/storage/storageBuilder-nestedStack";
// Called at build time only, so the import cycle with favoritesFunctions (which imports the producer grant) is safe.
import { grantFavoritesTable } from "./favoritesFunctions";
import { LAMBDA_PYTHON_RUNTIME } from "../../config/config";
import * as Config from "../../config/config";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    setupSecurityAndLoggingEnvironmentAndPermissions,
    suppressCdkNagLambda,
    suppressCdkNagErrorsByGrantReadWrite,
    grantPagingTokenSecretRead,
} from "../helper/security";

/**
 * Usage metrics (#3103). The producers (download, upload and workflow launch handlers) send one
 * message per action to `UsageMetricsQueue`; the aggregator Lambda sums a batch and writes the
 * counters of `UsageMetricsStorageTable` (one ADD per key per batch). The queue and its dead-letter
 * queue are built in the storage stack with the two tables; the aggregator is built in ApiBuilder2.
 *
 * Construct ids below are part of the deployed template: a changed id replaces the resource. The
 * event source mapping in particular has a fixed id (`UsageMetricsSqsEventSource`) in every branch
 * so its logical id never depends on how the mapping is built (test/platform/usageMetricsInfra.test.ts).
 */
export const USAGE_METRICS_QUEUE_ID = "UsageMetricsQueue";
export const USAGE_METRICS_DLQ_ID = "UsageMetricsDLQ";
export const USAGE_METRICS_DLQ_ALARM_ID = "UsageMetricsDLQAlarm";
export const USAGE_METRICS_AGE_ALARM_ID = "UsageMetricsQueueAgeAlarm";
/** Seconds the oldest queued usage event may wait before the age alarm fires (15 minutes). */
export const USAGE_METRICS_QUEUE_AGE_ALARM_SECONDS = 900;
export const USAGE_METRICS_AGGREGATOR_NAME = "usageMetricsAggregator";
export const USAGE_METRICS_EVENT_SOURCE_ID = "UsageMetricsSqsEventSource";

/** The aggregator's timeout, and the queue's visibility timeout of six times that. */
export const USAGE_METRICS_AGGREGATOR_TIMEOUT = Duration.minutes(2);
export const USAGE_METRICS_QUEUE_VISIBILITY_TIMEOUT = Duration.minutes(12);
/** Receives before a message moves to the dead-letter queue. */
export const USAGE_METRICS_QUEUE_MAX_RECEIVE_COUNT = 5;
/** Four days, the SQS default, for the queue; the dead-letter queue keeps a message for 14 days. */
export const USAGE_METRICS_QUEUE_RETENTION = Duration.days(4);
export const USAGE_METRICS_DLQ_RETENTION = Duration.days(14);
/**
 * Event source mapping: a batch of up to 1,000 messages or the batching window, whichever comes
 * first, and at most 10 concurrent aggregator invocations, so a burst becomes about one write per key
 * per batch and a bounded number of writers on a hot database row. The mapping's maximum concurrency
 * counts against the account's Lambda concurrency (default 1,000 per Region, shared by every
 * function without reserved concurrency): 10 is 1% of that default, and at most 10 writers share a
 * hot row (each writes it once per batch), far below the 1,000 writes per second a partition takes.
 */
export const USAGE_METRICS_BATCH_SIZE = 1000;
export const USAGE_METRICS_BATCH_WINDOW = Duration.seconds(10);
export const USAGE_METRICS_MAX_CONCURRENCY = 10;

/**
 * The usage metrics queue and its dead-letter queue. Encrypted with the deployment key when there
 * is one. The queue has no resource policy that lets a principal in: access is the identity-based
 * grants given to named roles (`grantSendMessages` to a producer, `grantConsumeMessages` to the
 * aggregator), so a principal without such a grant is refused, and the deployment's SSL-only
 * statement refuses plain HTTP.
 */
export function buildUsageMetricsQueue(
    scope: Construct,
    config: Config.Config,
    kmsKey?: kms.IKey
): { queue: sqs.Queue; deadLetterQueue: sqs.Queue } {
    // Encryption mirrors the source queue: a message moved into a DLQ the operator cannot decrypt is
    // unreadable dead letter.
    const deadLetterQueue = new sqs.Queue(scope, USAGE_METRICS_DLQ_ID, {
        retentionPeriod: USAGE_METRICS_DLQ_RETENTION,
        encryption: kmsKey ? sqs.QueueEncryption.KMS : sqs.QueueEncryption.SQS_MANAGED,
        encryptionMasterKey: kmsKey,
        enforceSSL: true,
    });
    NagSuppressions.addResourceSuppressions(deadLetterQueue, [
        {
            id: "AwsSolutions-SQS3",
            reason:
                "This queue IS the dead-letter queue of the usage metrics queue. A DLQ is the " +
                "terminal destination for usage events that failed after the receive limit; an " +
                "alarm on its depth signals them, and a further queue would only defer the same " +
                "failure. A lost usage event costs one count, never a user action.",
        },
    ]);
    const queue = new sqs.Queue(scope, USAGE_METRICS_QUEUE_ID, {
        visibilityTimeout: USAGE_METRICS_QUEUE_VISIBILITY_TIMEOUT,
        retentionPeriod: USAGE_METRICS_QUEUE_RETENTION,
        encryption: kmsKey ? sqs.QueueEncryption.KMS : sqs.QueueEncryption.SQS_MANAGED,
        encryptionMasterKey: kmsKey,
        enforceSSL: true,
        deadLetterQueue: {
            queue: deadLetterQueue,
            maxReceiveCount: USAGE_METRICS_QUEUE_MAX_RECEIVE_COUNT,
        },
    });
    // No alarm action: VAMS has no notification topic, like the other dead-letter queue alarms.
    new cloudwatch.Alarm(scope, USAGE_METRICS_DLQ_ALARM_ID, {
        alarmName: `${config.name}-${config.app.baseStackName}-usageMetricsDLQ`,
        alarmDescription:
            "Usage events the aggregator could not apply are in the usage metrics dead-letter queue. " +
            "Each message holds one action's usage event (download, upload or workflow run); the " +
            "affected counts are low until the cause is fixed and the messages are redriven to the " +
            "usage metrics queue (SQS redrive) or deleted.",
        metric: deadLetterQueue.metricApproximateNumberOfMessagesVisible({
            period: Duration.minutes(5),
            statistic: cloudwatch.Stats.MAXIMUM,
        }),
        threshold: 0,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    new cloudwatch.Alarm(scope, USAGE_METRICS_AGE_ALARM_ID, {
        alarmName: `${config.name}-${config.app.baseStackName}-usageMetricsQueueAge`,
        alarmDescription:
            "The oldest usage event has waited in the usage metrics queue longer than " +
            `${
                USAGE_METRICS_QUEUE_AGE_ALARM_SECONDS / 60
            } minutes: the aggregator is not keeping up ` +
            "(or is failing), so counters and last-activity times lag. Check the aggregator's " +
            "errors and throttles and the dead-letter queue alarm.",
        metric: queue.metricApproximateAgeOfOldestMessage({
            period: Duration.minutes(5),
            statistic: cloudwatch.Stats.MAXIMUM,
        }),
        threshold: USAGE_METRICS_QUEUE_AGE_ALARM_SECONDS,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 2,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    return { queue, deadLetterQueue };
}

/**
 * The usage metrics aggregator. Reads the usage metrics queue and writes the usage metrics table
 * only: UpdateItem on that table (the counter ADD and the conditional last-actor write) and the
 * queue's consume actions. It writes no other table, no bucket and no queue; like every function it
 * also holds the shared helper statements (auth-table reads, audit log writes, the SSM
 * resource-name read). The function is always built; its
 * event source mapping exists only when `app.usageMetrics.enabled` is true, so with the switch off
 * nothing reads the queue.
 */
export function buildUsageMetricsAggregatorFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = USAGE_METRICS_AGGREGATOR_NAME;
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: "handlers.usageMetrics.usageMetricsAggregator.lambda_handler",
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: USAGE_METRICS_AGGREGATOR_TIMEOUT,
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        // The table name resolves from SSM (VAMS_RESOURCE_PARAM_PREFIX).
        environment: {
            USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION: String(
                config.app.usageMetrics.maxFileRowsPerAction
            ),
        },
    });
    // Counters (UpdateItem) and, for the folder-wide file operations a file handler hands over
    // (flag or remove the file rows under a folder, page by page): Query and BatchWriteItem on the same
    // table, and SendMessage to queue the next page.
    grantUsageMetricsTable(
        fun,
        storageResources,
        "dynamodb:UpdateItem",
        "dynamodb:Query",
        "dynamodb:BatchWriteItem"
    );

    const queue = storageResources.sqs.usageMetricsQueue;
    queue.grantConsumeMessages(fun);
    queue.grantSendMessages(fun);

    if (config.app.usageMetrics.enabled) {
        // Built directly in every branch, with a fixed construct id, so the mapping's logical id does
        // not depend on the queue's id or on the helper that would build it. GovCloud and EU
        // Sovereign Lambda reject Tags on an event source mapping, which the high-level
        // addEventSource() stamps from the stack tags; there the Tags are removed
        // (test/partition/eventSourceMappingGovCloudTags.test.ts).
        const esm = new lambda.EventSourceMapping(scope, USAGE_METRICS_EVENT_SOURCE_ID, {
            eventSourceArn: queue.queueArn,
            target: fun,
            batchSize: USAGE_METRICS_BATCH_SIZE,
            maxBatchingWindow: USAGE_METRICS_BATCH_WINDOW,
            reportBatchItemFailures: true,
            maxConcurrency: USAGE_METRICS_MAX_CONCURRENCY,
        });
        if (config.app.govCloud.enabled) {
            (esm.node.defaultChild as lambda.CfnEventSourceMapping).addPropertyDeletionOverride(
                "Tags"
            );
        }
    }

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(scope);

    return fun;
}

/**
 * The ARN of the usage metrics table, formed in the grantee's stack from the table NAME, which the storage
 * stack already exports for the resource-name parameter. Reading `usageMetricsStorageTable.tableArn` from
 * another stack would export the table ARN as one more storage Output, and the storage template is the one
 * near CloudFormation's 200-Output limit (`test/api/apiStackCeilings.test.ts`). The table has no index, so the
 * ARN is the whole resource.
 */
export function usageMetricsTableArn(storageResources: storageResources): string {
    return `arn:${Aws.PARTITION}:dynamodb:${Aws.REGION}:${Aws.ACCOUNT_ID}:table/${storageResources.dynamo.usageMetricsStorageTable.tableName}`;
}

/**
 * Grant `actions` on the usage metrics table by name (see `usageMetricsTableArn`). The statement is the one
 * `Table.grant(fun, ...actions)` writes for a table without an index: the table ARN, no key action (with a
 * customer managed key, the functions reach the shared key through the key grants every VAMS Lambda gets).
 */
export function grantUsageMetricsTable(
    fun: lambda.Function,
    storageResources: storageResources,
    ...actions: string[]
): void {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions,
            resources: [usageMetricsTableArn(storageResources)],
        })
    );
}

/**
 * Makes one function a usage metrics producer (#3103): the switch and bounds it reads
 * (`USAGE_METRICS_ENABLED`, `USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION`, the viewer dedupe window and
 * row cap, from `app.usageMetrics`) and, with the switch on, `sqs:SendMessage` on the usage metrics
 * queue (CDK adds the key grant when the queue uses the deployment key). Called only for the functions
 * that record an event: the file download, the stream, the zip download and the asset export
 * functions. With the switch off the function gets `USAGE_METRICS_ENABLED=false` and no queue grant,
 * so it cannot send. The queue URL itself resolves from SSM like every resource name
 * (`ResourceKeys.USAGE_METRICS_QUEUE`).
 */
export function grantUsageMetricsProducer(
    fun: lambda.Function,
    storageResources: storageResources,
    config: Config.Config
): void {
    const settings = config.app.usageMetrics;
    fun.addEnvironment("USAGE_METRICS_ENABLED", settings.enabled ? "true" : "false");
    fun.addEnvironment(
        "USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION",
        String(settings.maxFileRowsPerAction)
    );
    fun.addEnvironment(
        "USAGE_METRICS_VIEWER_DEDUPE_WINDOW_SECONDS",
        String(settings.viewerDedupeWindowSeconds)
    );
    fun.addEnvironment(
        "USAGE_METRICS_MAX_VIEWER_FILE_ROWS_PER_WINDOW",
        String(settings.maxViewerFileRowsPerWindow)
    );
    if (settings.enabled) {
        storageResources.sqs.usageMetricsQueue.grantSendMessages(fun);
    }
}

/**
 * Read access to the usage metrics table for a function that serves `includeMetrics` or the metrics
 * routes: `dynamodb:GetItem`, `BatchGetItem` and `Query` on that one table (no write).
 */
export function grantUsageMetricsRead(
    fun: lambda.Function,
    storageResources: storageResources
): void {
    grantUsageMetricsTable(
        fun,
        storageResources,
        "dynamodb:GetItem",
        "dynamodb:BatchGetItem",
        "dynamodb:Query"
    );
}

/**
 * Write access for the file operations that keep a file's usage row with the file (#3103): a move
 * re-keys the row (`dynamodb:PutItem`, `DeleteItem`), a delete removes rows (`BatchWriteItem`), an
 * archive or unarchive flags the row (`UpdateItem`). Only the asset files function gets it; it writes
 * no counters.
 */
export function grantUsageMetricsFileRowWrite(
    fun: lambda.Function,
    storageResources: storageResources
): void {
    // File rows only: the partition key of a file row is `A#<databaseId>#<assetId>`. The function never
    // writes a database row (`D#`), a favorites row or any other key, and the LeadingKeys condition keeps
    // it so. TransactWriteItems (a move) is authorized by the Put and Delete it contains.
    grantUsageMetricsTableWriteScoped(
        fun,
        storageResources,
        [
            "dynamodb:PutItem",
            "dynamodb:DeleteItem",
            "dynamodb:UpdateItem",
            "dynamodb:BatchWriteItem",
        ],
        "A#*"
    );
}

/**
 * Write actions on the usage metrics table limited to items whose partition key matches
 * `leadingKeyPattern` (a `dynamodb:LeadingKeys` condition). Used where the function's access pattern
 * touches one kind of row only. The aggregator is not scoped this way: it writes asset (`A#`), file
 * (`A#`) and database (`D#`) rows in one batch and also reads across them.
 */
export function grantUsageMetricsTableWriteScoped(
    fun: lambda.Function,
    storageResources: storageResources,
    actions: string[],
    leadingKeyPattern: string
): void {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions,
            resources: [usageMetricsTableArn(storageResources)],
            conditions: {
                "ForAllValues:StringLike": { "dynamodb:LeadingKeys": [leadingKeyPattern] },
            },
        })
    );
}

/**
 * The usage metrics read service (`GET .../metrics` and `.../metrics/files`): reads the asset row
 * for Tier 2 and the usage metrics table, reads the caller's own favorites row (GetItem only, for the
 * `isFavorite` flag) and reads the paging token secret. It never writes.
 */
export function buildUsageMetricsServiceFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "usageMetricsService";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.usageMetrics.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(2),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        // Table names resolve from SSM (VAMS_RESOURCE_PARAM_PREFIX).
        environment: {
            // With the switch off the routes answer 404 (backend `usage_metrics_enabled()`).
            USAGE_METRICS_ENABLED: config.app.usageMetrics.enabled ? "true" : "false",
        },
    });
    storageResources.dynamo.assetStorageTable.grantReadData(fun);
    grantUsageMetricsRead(fun, storageResources);
    // The caller's own favorite flag on the asset metrics response: one GetItem, no write. Granted by table
    // name (grantFavoritesTable), so the storage stack exports no favorites table ARN for it.
    grantFavoritesTable(fun, storageResources, "dynamodb:GetItem");
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    grantPagingTokenSecretRead(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(scope);
    return fun;
}
