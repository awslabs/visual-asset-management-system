/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as path from "path";
import { Construct } from "constructs";
import { Aws, Duration } from "aws-cdk-lib";
import * as sqs from "aws-cdk-lib/aws-sqs";
import * as sns from "aws-cdk-lib/aws-sns";
import * as kms from "aws-cdk-lib/aws-kms";
import * as iam from "aws-cdk-lib/aws-iam";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as apigateway from "aws-cdk-lib/aws-apigatewayv2";
import * as eventsources from "aws-cdk-lib/aws-lambda-event-sources";
import { SqsSubscription } from "aws-cdk-lib/aws-sns-subscriptions";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { NagSuppressions } from "cdk-nag";
import { storageResources } from "../nestedStacks/storage/storageBuilder-nestedStack";
import { LAMBDA_PYTHON_RUNTIME } from "../../config/config";
import * as Config from "../../config/config";
import { grantUsageMetricsProducer, grantUsageMetricsTable } from "./usageMetricsFunctions";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    setupSecurityAndLoggingEnvironmentAndPermissions,
    suppressCdkNagLambda,
    suppressCdkNagErrorsByGrantReadWrite,
    grantPagingTokenSecretRead,
    addIamNagSuppressions,
} from "../helper/security";

/**
 * Favorites (#3103, slice 3).
 *
 * `FavoritesCleanupQueue` (with `FavoritesCleanupDLQ`) is subscribed to the asset indexer topic with a
 * filter that admits only a DynamoDB stream REMOVE of the asset table (the relay the compliance trigger
 * reads), so no existing handler is changed to learn of a permanent delete. It is built beside its only
 * consumer (ApiBuilder3), so the storage stack exports none of its attributes (the storage template is the
 * one near CloudFormation's 200-Output limit, `test/api/apiStackCeilings.test.ts`). Construct ids are part
 * of the deployed template. The queue, its subscription, the
 * alarm and the consumer are built whatever `app.usageMetrics.enabled` says (owner ruling 2026-12-27): they act
 * only on a permanent delete, so favorites of an asset deleted while the switch was off do not pile up and count
 * against the per-user cap. The service and its routes are always built; the routes answer 404 with the switch off.
 */
export const FAVORITES_CLEANUP_QUEUE_ID = "FavoritesCleanupQueue";
export const FAVORITES_CLEANUP_DLQ_ID = "FavoritesCleanupDLQ";
export const FAVORITES_CLEANUP_DLQ_ALARM_ID = "FavoritesCleanupDLQAlarm";
export const FAVORITES_CLEANUP_FUNCTION_NAME = "favoritesCleanup";
export const FAVORITES_CLEANUP_EVENT_SOURCE_ID = "FavoritesCleanupSqsEventSource";
export const FAVORITES_CLEANUP_TIMEOUT = Duration.minutes(5);
// A little over the consumer's timeout. A run that runs out of time shortens its own message's visibility
// to seconds, so this is only the wait after a crash.
export const FAVORITES_CLEANUP_VISIBILITY_TIMEOUT = Duration.minutes(6);
export const FAVORITES_CLEANUP_DLQ_RETENTION = Duration.days(14);
// Each run of an asset with tens of thousands of favoriting users ends at the timeout and counts one receive.
export const FAVORITES_CLEANUP_MAX_RECEIVE_COUNT = 25;
export const FAVORITES_CLEANUP_BATCH_SIZE = 10;
export const FAVORITES_CLEANUP_MAX_CONCURRENCY = 2;
export const FAVORITES_SERVICE_NAME = "favoritesService";
export const FAVORITES_MAX_ENV = "USAGE_METRICS_MAX_FAVORITES_PER_USER";

export const FAVORITES_ROUTES: { routePath: string; method: apigateway.HttpMethod }[] = [
    { routePath: "/favorites", method: apigateway.HttpMethod.GET },
    {
        routePath: "/database/{databaseId}/assets/{assetId}/favorite",
        method: apigateway.HttpMethod.PUT,
    },
    {
        routePath: "/database/{databaseId}/assets/{assetId}/favorite",
        method: apigateway.HttpMethod.DELETE,
    },
];

/**
 * An asset-table stream record that removes a row: `eventName` REMOVE with `dynamodb.Keys.assetId.S`
 * present and no `metadataKey` (the frequent metadata-table removals). SNS limits a filter policy to 150
 * value combinations, so the link and file-attribute tables' removals are admitted too; the handler
 * drops them by their keys and reads the asset table before it acts on any record.
 */
export function favoritesCleanupTopicFilter(): { [key: string]: sns.FilterOrPolicy } {
    const absent = (): sns.FilterOrPolicy =>
        sns.FilterOrPolicy.policy({
            S: sns.FilterOrPolicy.filter(sns.SubscriptionFilter.notExistsFilter()),
        });
    return {
        eventName: sns.FilterOrPolicy.filter(
            sns.SubscriptionFilter.stringFilter({ allowlist: ["REMOVE"] })
        ),
        eventSource: sns.FilterOrPolicy.filter(
            sns.SubscriptionFilter.stringFilter({ allowlist: ["aws:dynamodb"] })
        ),
        dynamodb: sns.FilterOrPolicy.policy({
            Keys: sns.FilterOrPolicy.policy({
                assetId: sns.FilterOrPolicy.policy({
                    S: sns.FilterOrPolicy.filter(sns.SubscriptionFilter.existsFilter()),
                }),
                metadataKey: absent(),
            }),
        }),
    };
}

export function buildFavoritesCleanupQueue(
    scope: Construct,
    config: Config.Config,
    assetIndexerSnsTopic: sns.ITopic,
    kmsKey?: kms.IKey
): { queue: sqs.Queue; deadLetterQueue: sqs.Queue } {
    const encryption = kmsKey ? sqs.QueueEncryption.KMS : sqs.QueueEncryption.SQS_MANAGED;
    const deadLetterQueue = new sqs.Queue(scope, FAVORITES_CLEANUP_DLQ_ID, {
        retentionPeriod: FAVORITES_CLEANUP_DLQ_RETENTION,
        encryption: encryption,
        encryptionMasterKey: kmsKey,
        enforceSSL: true,
    });
    NagSuppressions.addResourceSuppressions(deadLetterQueue, [
        {
            id: "AwsSolutions-SQS3",
            reason:
                "This queue IS the dead-letter queue of the favorites cleanup queue. A DLQ is the " +
                "terminal destination for a permanent-delete cleanup that failed after the receive " +
                "limit; an alarm on its depth signals it and the messages can be redriven.",
        },
    ]);
    const queue = new sqs.Queue(scope, FAVORITES_CLEANUP_QUEUE_ID, {
        visibilityTimeout: FAVORITES_CLEANUP_VISIBILITY_TIMEOUT,
        encryption: encryption,
        encryptionMasterKey: kmsKey,
        enforceSSL: true,
        deadLetterQueue: {
            queue: deadLetterQueue,
            maxReceiveCount: FAVORITES_CLEANUP_MAX_RECEIVE_COUNT,
        },
    });
    // One filtered subscription; it adds a queue-policy statement letting only that topic send.
    assetIndexerSnsTopic.addSubscription(
        new SqsSubscription(queue, { filterPolicyWithMessageBody: favoritesCleanupTopicFilter() })
    );
    // No alarm action: VAMS has no notification topic, like the other dead-letter queue alarms.
    new cloudwatch.Alarm(scope, FAVORITES_CLEANUP_DLQ_ALARM_ID, {
        // Named apart from the alarm the storage stack held before the queue moved here: a named alarm
        // cannot move between two stacks in one deploy (this stack would create it while the storage
        // stack still holds it, and that stack's cleanup would then delete it).
        alarmName: `${config.name}-${config.app.baseStackName}-favoritesCleanupDeadLetterQueue`,
        alarmDescription:
            "A permanently deleted asset's favorites and usage counters could not be removed. The " +
            "messages wait in the favorites cleanup dead-letter queue; redrive them to the favorites " +
            "cleanup queue (SQS redrive) once the cause is fixed.",
        metric: deadLetterQueue.metricApproximateNumberOfMessagesVisible({
            period: Duration.minutes(5),
            statistic: cloudwatch.Stats.MAXIMUM,
        }),
        threshold: 0,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    return { queue, deadLetterQueue };
}

function favoritesLambda(
    scope: Construct,
    name: string,
    handler: string,
    timeout: Duration,
    lambdaCommonBaseLayer: LayerVersion,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    environment: { [key: string]: string }
): lambda.Function {
    const inVpc = config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas;
    return new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: handler,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: timeout,
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? vpc : undefined,
        vpcSubnets: inVpc ? { subnets: subnets } : undefined,
        // Table names resolve from SSM (VAMS_RESOURCE_PARAM_PREFIX).
        environment: environment,
    });
}

/**
 * The favorites service (`GET /favorites`, `PUT` and `DELETE .../favorite`). Least privilege: the
 * favorites table (the transaction and the list), the usage metrics table (UpdateItem for the
 * transaction's counters, GetItem and BatchGetItem for `includeMetrics`) and read of the asset table.
 * No queue and no bucket. The per-user cap is in its environment; with `app.usageMetrics.enabled` off the
 * routes answer 404 (`USAGE_METRICS_ENABLED`) and nothing is sent to the usage metrics queue.
 */
/**
 * Grant `actions` on the favorites table and its indexes. The ARNs are formed in the grantee's stack from the
 * table NAME, which the storage stack already exports for the resource-name parameter; granting through the
 * storage stack's Table object would export the table ARN as one more storage Output, and the storage template
 * is the one near CloudFormation's 200-Output limit (`test/api/apiStackCeilings.test.ts`). The statement is the
 * one `Table.grant(fun, ...actions)` writes: the table ARN and `<table ARN>/index/*`, no key action (with a
 * customer managed key, the functions reach the shared key through the key grants every VAMS Lambda gets).
 */
export function grantFavoritesTable(
    fun: lambda.Function,
    storageResources: storageResources,
    ...actions: string[]
): void {
    const name = storageResources.dynamo.userFavoritesStorageTable.tableName;
    const tableArn = `arn:${Aws.PARTITION}:dynamodb:${Aws.REGION}:${Aws.ACCOUNT_ID}:table/${name}`;
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: actions,
            resources: [tableArn, `${tableArn}/index/*`],
        })
    );
    addIamNagSuppressions(fun, [
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Index ARNs of the favorites table: a table grant covers its global secondary index " +
                "(FavoritesByEntityIndex), and a GSI query is denied without them.",
            appliesTo: [
                {
                    regex: "/^Resource::arn:<AWS::Partition>:dynamodb:<AWS::Region>:<AWS::AccountId>:table/<UserFavoritesStorageTable[A-Za-z0-9]+>/index/\\*$/g",
                },
            ],
        },
    ]);
}

/**
 * Usage data for the asset list routes (`favoritesOnly`, `includeMetrics`): the switch the function reads
 * (`USAGE_METRICS_ENABLED`; `favoritesOnly` answers 404 and `includeMetrics` is ignored when it is false),
 * read access to the usage metrics table (`BatchGetItem` only) and read access to the favorites
 * table (the caller's rows by key prefix, and the star flags by key). No write, and no queue grant: the list
 * routes count nothing.
 */
export function grantAssetListUsage(
    fun: lambda.Function,
    storageResources: storageResources,
    config: Config.Config
): void {
    fun.addEnvironment("USAGE_METRICS_ENABLED", config.app.usageMetrics.enabled ? "true" : "false");
    // Two statements, no index ARN: the asset service role is near the size at which IAM moves its policy into
    // overflow managed policies (test/security/noCustomerManagedPolicies.test.ts). The list reads the counter
    // rows by key (BatchGetItem only: the routes never query or get a single row of the metrics table), and the
    // star flags by key and the caller's favorites rows from the table itself (BatchGetItem, Query; never the
    // index).
    const favoritesArn = `arn:${Aws.PARTITION}:dynamodb:${Aws.REGION}:${Aws.ACCOUNT_ID}:table/${storageResources.dynamo.userFavoritesStorageTable.tableName}`;
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:BatchGetItem"],
            resources: [storageResources.dynamo.usageMetricsStorageTable.tableArn],
        })
    );
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:BatchGetItem", "dynamodb:Query"],
            resources: [favoritesArn],
        })
    );
}

export function buildFavoritesServiceFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const fun = favoritesLambda(
        scope,
        FAVORITES_SERVICE_NAME,
        "handlers.usageMetrics.favoritesService.lambda_handler",
        Duration.minutes(2),
        lambdaCommonBaseLayer,
        config,
        vpc,
        subnets,
        { [FAVORITES_MAX_ENV]: String(config.app.usageMetrics.maxFavoritesPerUser) }
    );
    grantFavoritesTable(
        fun,
        storageResources,
        "dynamodb:GetItem",
        "dynamodb:BatchGetItem",
        "dynamodb:Query",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem"
    );
    grantUsageMetricsTable(
        fun,
        storageResources,
        "dynamodb:UpdateItem",
        "dynamodb:GetItem",
        "dynamodb:BatchGetItem"
    );
    storageResources.dynamo.assetStorageTable.grantReadData(fun);
    // USAGE_METRICS_ENABLED (the routes answer 404 when it is false) and, with the switch on, SendMessage on
    // the usage metrics queue for the database roll-up event.
    grantUsageMetricsProducer(fun, storageResources, config);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    grantPagingTokenSecretRead(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(scope);
    return fun;
}

/**
 * The cleanup consumer of a permanently deleted asset. Reads the asset table (GetItem, to tell a
 * permanent delete from an archive), removes the asset's favorites (index Query; the remove
 * transaction: DeleteItem and UpdateItem on the favorites table, UpdateItem on the metrics table) and
 * deletes its counter rows (Query, DeleteItem, BatchWriteItem on the metrics table). It consumes only
 * the cleanup queue.
 */
export function buildFavoritesCleanupFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    // The queue, its dead-letter queue, the alarm and the asset indexer topic subscription are built here,
    // beside their only consumer, so the storage stack exports none of their attributes. They deploy
    // whatever app.usageMetrics.enabled says (the cleanup acts only on a permanent delete).
    const { queue } = buildFavoritesCleanupQueue(
        scope,
        config,
        storageResources.sns.assetIndexerSnsTopic,
        storageResources.encryption.kmsKey
    );
    const fun = favoritesLambda(
        scope,
        FAVORITES_CLEANUP_FUNCTION_NAME,
        "handlers.usageMetrics.favoritesCleanup.lambda_handler",
        FAVORITES_CLEANUP_TIMEOUT,
        lambdaCommonBaseLayer,
        config,
        vpc,
        subnets,
        {}
    );
    storageResources.dynamo.assetStorageTable.grant(fun, "dynamodb:GetItem");
    grantFavoritesTable(
        fun,
        storageResources,
        "dynamodb:Query",
        "dynamodb:DeleteItem",
        "dynamodb:UpdateItem"
    );
    grantUsageMetricsTable(
        fun,
        storageResources,
        "dynamodb:Query",
        "dynamodb:DeleteItem",
        "dynamodb:UpdateItem",
        "dynamodb:BatchWriteItem"
    );
    queue.grantConsumeMessages(fun);
    // A run that ran out of time shortens its own message's visibility (ChangeMessageVisibility, part of the
    // consume grant) so the next run starts within seconds, and sends the database roll-up event.
    fun.addEnvironment("FAVORITES_CLEANUP_QUEUE_URL", queue.queueUrl);
    grantUsageMetricsProducer(fun, storageResources, config);
    // GovCloud and EU Sovereign Lambda reject Tags on an event source mapping (as for the aggregator).
    if (config.app.govCloud.enabled) {
        const esm = new lambda.EventSourceMapping(scope, FAVORITES_CLEANUP_EVENT_SOURCE_ID, {
            eventSourceArn: queue.queueArn,
            target: fun,
            batchSize: FAVORITES_CLEANUP_BATCH_SIZE,
            reportBatchItemFailures: true,
            maxConcurrency: FAVORITES_CLEANUP_MAX_CONCURRENCY,
        });
        (esm.node.defaultChild as lambda.CfnEventSourceMapping).addPropertyDeletionOverride("Tags");
    } else {
        fun.addEventSource(
            new eventsources.SqsEventSource(queue, {
                batchSize: FAVORITES_CLEANUP_BATCH_SIZE,
                reportBatchItemFailures: true,
                maxConcurrency: FAVORITES_CLEANUP_MAX_CONCURRENCY,
            })
        );
    }
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(scope);
    return fun;
}
