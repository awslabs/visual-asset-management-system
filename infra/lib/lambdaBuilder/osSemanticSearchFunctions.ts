/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as path from "path";
import { Construct } from "constructs";
import { Duration } from "aws-cdk-lib";
import { storageResources } from "../nestedStacks/storage/storageBuilder-nestedStack";
import * as cdk from "aws-cdk-lib";
import * as sqs from "aws-cdk-lib/aws-sqs";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import { SqsDlq } from "aws-cdk-lib/aws-lambda-event-sources";
import { NagSuppressions } from "cdk-nag";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { LAMBDA_PYTHON_RUNTIME } from "../../config/config";
import * as Service from "../helper/service-helper";
import * as Config from "../../config/config";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import {
    suppressCdkNagErrorsByGrantReadWrite,
    grantReadPermissionsToAllAssetBuckets,
} from "../helper/security";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    suppressCdkNagLambda,
    suppressCdkNagDynamoStreamListWildcard,
    setupSecurityAndLoggingEnvironmentAndPermissions,
    addIamNagSuppressions,
} from "../helper/security";
import { searchLambdasInVpc } from "../helper/searchPlacement";
import { usageMetricsTableArn } from "./usageMetricsFunctions";

export function buildSearchFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "search";
    const inVpc = searchLambdasInVpc(config);
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.osSemanticSearch.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? vpc : undefined, //Provisioned OpenSearch, a private Serverless collection, or useForAllLambdas
        vpcSubnets: inVpc ? { subnets: subnets } : undefined,

        environment: {
            OPENSEARCH_ENDPOINT_SSM_PARAM: config.openSearchDomainEndpointSSMParam,
            OPENSEARCH_ASSET_INDEX_SSM_PARAM: config.openSearchAssetIndexNameSSMParam,
            OPENSEARCH_FILE_INDEX_SSM_PARAM: config.openSearchFileIndexNameSSMParam,
            OPENSEARCH_TYPE: config.app.openSearch.useProvisioned.enabled
                ? "provisioned"
                : "serverless",
            OPENSEARCH_DISABLED:
                !config.app.openSearch.useProvisioned.enabled &&
                !config.app.openSearch.useServerless.enabled
                    ? "true"
                    : "false",
        },
    });

    // add access to read the parameter store param for OpenSearch endpoint
    fun.role?.addToPrincipalPolicy(
        new cdk.aws_iam.PolicyStatement({
            actions: ["ssm:GetParameter"],
            resources: [Service.IAMArn("*" + config.name + "*").ssm],
        })
    );

    storageResources.dynamo.databaseStorageTable.grantReadData(fun);
    storageResources.dynamo.assetStorageTable.grantReadData(fun);

    // favoritesOnly and isFavorite (#3103): the switch, the per-user cap that bounds the favorites read, and
    // read of the caller's favorites rows (Query on the table itself, BatchGetItem for the stars). The table
    // ARN is formed from its exported name, so the storage stack exports no favorites table ARN.
    fun.addEnvironment("USAGE_METRICS_ENABLED", config.app.usageMetrics.enabled ? "true" : "false");
    fun.addEnvironment(
        "USAGE_METRICS_MAX_FAVORITES_PER_USER",
        String(config.app.usageMetrics.maxFavoritesPerUser)
    );
    fun.addToRolePolicy(
        new cdk.aws_iam.PolicyStatement({
            actions: ["dynamodb:Query", "dynamodb:BatchGetItem"],
            resources: [
                `arn:${cdk.Aws.PARTITION}:dynamodb:${cdk.Aws.REGION}:${cdk.Aws.ACCOUNT_ID}:table/${storageResources.dynamo.userFavoritesStorageTable.tableName}`,
            ],
        })
    );

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);

    return fun;
}

export function buildFileIndexingFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "fileIndexer";
    const inVpc = searchLambdasInVpc(config);
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.osSemanticSearch.osFileIndexer.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? vpc : undefined, //Provisioned OpenSearch, a private Serverless collection, or useForAllLambdas
        vpcSubnets: inVpc ? { subnets: subnets } : undefined,

        environment: {
            OPENSEARCH_FILE_INDEX_SSM_PARAM: config.openSearchFileIndexNameSSMParam,
            OPENSEARCH_ENDPOINT_SSM_PARAM: config.openSearchDomainEndpointSSMParam,
            OPENSEARCH_TYPE: config.app.openSearch.useProvisioned.enabled
                ? "provisioned"
                : "serverless",
        },
    });

    // Add access to read SSM parameters
    fun.role?.addToPrincipalPolicy(
        new cdk.aws_iam.PolicyStatement({
            actions: ["ssm:GetParameter"],
            resources: [Service.IAMArn("*" + config.name + "*").ssm],
        })
    );

    // Grant permissions
    storageResources.dynamo.assetStorageTable.grantReadData(fun);
    storageResources.dynamo.assetFileMetadataStorageTable.grantReadData(fun);
    storageResources.dynamo.fileAttributeStorageTable.grantReadData(fun);
    storageResources.dynamo.s3AssetBucketsStorageTable.grantReadData(fun);
    // Sets indexedAt on the sync-ledger row of each version it indexes (one conditional UpdateItem);
    // the table's customer managed key permissions come from kmsKeyLambdaPermissionAddToResourcePolicy.
    storageResources.dynamo.assetFileVersionHistoryStorageTable.grant(fun, "dynamodb:UpdateItem");

    // Grant S3 read permissions
    grantReadPermissionsToAllAssetBuckets(fun);

    // Usage counters in the documents (#3103): the switch and one batched read of the counter row.
    grantIndexerUsageMetricsRead(fun, storageResources, config);

    // Apply security helpers
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(fun);

    return fun;
}

export function buildAssetIndexingFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "assetIndexer";
    const inVpc = searchLambdasInVpc(config);
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.osSemanticSearch.osAssetIndexer.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? vpc : undefined, //Provisioned OpenSearch, a private Serverless collection, or useForAllLambdas
        vpcSubnets: inVpc ? { subnets: subnets } : undefined,

        environment: {
            OPENSEARCH_ASSET_INDEX_SSM_PARAM: config.openSearchAssetIndexNameSSMParam,
            OPENSEARCH_ENDPOINT_SSM_PARAM: config.openSearchDomainEndpointSSMParam,
            OPENSEARCH_TYPE: config.app.openSearch.useProvisioned.enabled
                ? "provisioned"
                : "serverless",
        },
    });

    // Add access to read SSM parameters
    fun.role?.addToPrincipalPolicy(
        new cdk.aws_iam.PolicyStatement({
            actions: ["ssm:GetParameter"],
            resources: [Service.IAMArn("*" + config.name + "*").ssm],
        })
    );

    // Grant permissions
    storageResources.dynamo.assetStorageTable.grantReadData(fun);
    storageResources.dynamo.assetFileMetadataStorageTable.grantReadData(fun);
    storageResources.dynamo.s3AssetBucketsStorageTable.grantReadData(fun);
    storageResources.dynamo.assetLinksStorageTableV2.grantReadData(fun);
    storageResources.dynamo.assetVersionsStorageTable.grantReadData(fun);

    // Grant stream read permissions
    storageResources.dynamo.assetStorageTable.grantStreamRead(fun);
    storageResources.dynamo.assetFileMetadataStorageTable.grantStreamRead(fun);
    storageResources.dynamo.assetLinksStorageTableV2.grantStreamRead(fun);
    storageResources.dynamo.assetLinksMetadataStorageTable.grantStreamRead(fun);

    // Usage counters in the documents (#3103): the switch and one batched read of the counter row.
    grantIndexerUsageMetricsRead(fun, storageResources, config);

    // Apply security helpers
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagDynamoStreamListWildcard(fun);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(fun);

    return fun;
}

/**
 * Usage counters in the search documents (#3103, slice 4): `USAGE_METRICS_ENABLED` and `BatchGetItem` on the usage
 * metrics table, for the asset and file indexers (one read of the counter row per document they write) and the
 * index sync. Read only.
 */
export function grantIndexerUsageMetricsRead(
    fun: lambda.Function,
    storageResources: storageResources,
    config: Config.Config
): void {
    fun.addEnvironment("USAGE_METRICS_ENABLED", config.app.usageMetrics.enabled ? "true" : "false");
    fun.addToRolePolicy(
        new cdk.aws_iam.PolicyStatement({
            actions: ["dynamodb:BatchGetItem"],
            resources: [usageMetricsTableArn(storageResources)],
        })
    );
}

export const USAGE_METRICS_INDEX_SYNC_NAME = "usageMetricsIndexSync";
export const USAGE_METRICS_INDEX_SYNC_EVENT_SOURCE_ID = "UsageMetricsIndexSyncStream";
/** The batching window: how long counter changes collect before one bulk update (the freshness bound). */
export const USAGE_METRICS_INDEX_SYNC_WINDOW = Duration.seconds(60);
export const USAGE_METRICS_INDEX_SYNC_BATCH_SIZE = 500;
export const USAGE_METRICS_INDEX_SYNC_DLQ_ID = "UsageMetricsIndexSyncDLQ";
export const USAGE_METRICS_INDEX_SYNC_DLQ_ALARM_ID = "UsageMetricsIndexSyncDLQAlarm";
export const USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_ALARM_ID =
    "UsageMetricsIndexSyncIteratorAgeAlarm";
/**
 * The stream backlog that alarms: the oldest record the sync read was this old (Maximum over 15 minutes). One
 * batch per shard handles a few hundred changed rows a second; a sustained spread-out burst above that grows
 * the backlog, and records older than USAGE_METRICS_INDEX_SYNC_MAX_RECORD_AGE (6 hours) are dropped.
 */
export const USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_THRESHOLD_MS = 600_000;
export const USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_PERIOD = Duration.minutes(15);
export const USAGE_METRICS_INDEX_SYNC_RETRY_ATTEMPTS = 5;
export const USAGE_METRICS_INDEX_SYNC_MAX_RECORD_AGE = Duration.hours(6);
export const USAGE_METRICS_INDEX_SYNC_DLQ_RETENTION = Duration.days(14);

/**
 * The usage metrics index sync (#3103, slice 4): reads the usage metrics table's NEW_IMAGE stream and sends
 * partial `update` actions (the `num_um_*` and `date_um_*` fields) to the asset and file indexes. It reads the
 * stream and the deploy-time parameters and writes OpenSearch only (the caller adds the collection or domain
 * access). One concurrent batch per shard (parallelization factor 1), a 60-second batching window and batches of
 * 500 records, so a burst is a bounded number of bulk requests; failed records are retried (bisect on error,
 * 5 attempts, at most 6 hours old) and then sent to a dead-letter queue (KMS-encrypted with the deployment key
 * when there is one) with an alarm. The queue holds the failed batch's stream position, not the counters:
 * recovery is a reindex (the indexers write the current counters) and then purging the queue. A lost update
 * costs only freshness.
 * Built only with OpenSearch and `app.usageMetrics.enabled` (the caller checks both); the table's stream stays
 * on in every configuration so the table does not change with the switch.
 */
export function buildUsageMetricsIndexSyncFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const inVpc = searchLambdasInVpc(config);
    const fun = new lambda.Function(scope, USAGE_METRICS_INDEX_SYNC_NAME, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.usageMetrics.usageMetricsIndexSync.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(5),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? vpc : undefined,
        vpcSubnets: inVpc ? { subnets: subnets } : undefined,
        environment: {
            OPENSEARCH_ASSET_INDEX_SSM_PARAM: config.openSearchAssetIndexNameSSMParam,
            OPENSEARCH_FILE_INDEX_SSM_PARAM: config.openSearchFileIndexNameSSMParam,
            OPENSEARCH_ENDPOINT_SSM_PARAM: config.openSearchDomainEndpointSSMParam,
            OPENSEARCH_TYPE: config.app.openSearch.useProvisioned.enabled
                ? "provisioned"
                : "serverless",
            USAGE_METRICS_ENABLED: config.app.usageMetrics.enabled ? "true" : "false",
        },
    });
    fun.role?.addToPrincipalPolicy(
        new cdk.aws_iam.PolicyStatement({
            actions: ["ssm:GetParameter"],
            resources: [Service.IAMArn("*" + config.name + "*").ssm],
        })
    );
    // The mapping takes the stream ARN by reference to the table (one storage Output). It is never read from
    // SSM: CloudFormation resolves an SSM parameter value when it creates the change set, before the storage
    // stack of the same deployment has written it, so a fresh deploy and every upgrade from a release without
    // this table stream would fail (L9-D1). The storage stack's Output count is kept at the threshold by
    // granting the usage metrics table by name everywhere (usageMetricsTableArn), which removes its Arn Output.
    // The role's grant names the table's streams (`<table ARN>/stream/*`, formed from the table name) rather
    // than the stream ARN, so the IAM role bundle (tools/VamsIamRoles) can plan it before the stream exists.
    const streamArn = storageResources.dynamo.usageMetricsStorageTable.tableStreamArn!;
    fun.addToRolePolicy(
        new cdk.aws_iam.PolicyStatement({
            actions: [
                "dynamodb:DescribeStream",
                "dynamodb:GetRecords",
                "dynamodb:GetShardIterator",
            ],
            resources: [`${usageMetricsTableArn(storageResources)}/stream/*`],
        })
    );
    addIamNagSuppressions(fun, [
        {
            id: "AwsSolutions-IAM5",
            reason:
                "The streams of the usage metrics table only: a stream ARN ends in a creation timestamp " +
                "known only after the stream is enabled, and the role must be plannable before that.",
            appliesTo: [
                {
                    regex: "/^Resource::arn:<AWS::Partition>:dynamodb:<AWS::Region>:<AWS::AccountId>:table/<[A-Za-z0-9]+>/stream/\\*$/g",
                },
            ],
        },
    ]);
    fun.addToRolePolicy(
        new cdk.aws_iam.PolicyStatement({ actions: ["dynamodb:ListStreams"], resources: ["*"] })
    );

    const kmsKey = storageResources.encryption.kmsKey;
    const deadLetterQueue = new sqs.Queue(scope, USAGE_METRICS_INDEX_SYNC_DLQ_ID, {
        retentionPeriod: USAGE_METRICS_INDEX_SYNC_DLQ_RETENTION,
        encryption: kmsKey ? sqs.QueueEncryption.KMS : sqs.QueueEncryption.SQS_MANAGED,
        encryptionMasterKey: kmsKey,
        enforceSSL: true,
    });
    NagSuppressions.addResourceSuppressions(deadLetterQueue, [
        {
            id: "AwsSolutions-SQS3",
            reason:
                "This queue IS the on-failure destination of the usage metrics index sync. It is the terminal " +
                "place for stream batches that failed their retries; an alarm on its depth signals them, and a " +
                "reindex restores the counters in the search indexes.",
        },
    ]);
    new cloudwatch.Alarm(scope, USAGE_METRICS_INDEX_SYNC_DLQ_ALARM_ID, {
        alarmName: `${config.name}-${config.app.baseStackName}-usageMetricsIndexSyncDLQ`,
        alarmDescription:
            "The usage metrics index sync gave up on stream batches: the usage counters in search are stale " +
            "for those assets or files. Run a reindex (the indexers write the current counters), then purge " +
            "the queue.",
        metric: deadLetterQueue.metricApproximateNumberOfMessagesVisible({
            period: Duration.minutes(5),
            statistic: cloudwatch.Stats.MAXIMUM,
        }),
        threshold: 0,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });

    // The stream backlog (#3103): the sync falls behind the counter changes. Lambda reports the age of the last
    // record of each batch it read (IteratorAge, by function); a backlog that reaches the 6-hour record age
    // loses updates, which a reindex repairs. Built with the sync, so only where the sync is deployed.
    new cloudwatch.Alarm(scope, USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_ALARM_ID, {
        alarmName: `${config.name}-${config.app.baseStackName}-usageMetricsIndexSyncIteratorAge`,
        alarmDescription:
            "The usage metrics index sync is more than 10 minutes behind the usage metrics table's stream: " +
            "usage counters in search are stale. Records older than 6 hours are dropped; if the backlog " +
            "keeps growing, raise the sync's parallelization factor or batch size, and run a reindex for " +
            "any updates that were dropped.",
        metric: fun.metric("IteratorAge", {
            period: USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_PERIOD,
            statistic: cloudwatch.Stats.MAXIMUM,
        }),
        threshold: USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_THRESHOLD_MS,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });

    const mapping = new lambda.EventSourceMapping(scope, USAGE_METRICS_INDEX_SYNC_EVENT_SOURCE_ID, {
        target: fun,
        eventSourceArn: streamArn,
        startingPosition: lambda.StartingPosition.LATEST,
        batchSize: USAGE_METRICS_INDEX_SYNC_BATCH_SIZE,
        maxBatchingWindow: USAGE_METRICS_INDEX_SYNC_WINDOW,
        parallelizationFactor: 1,
        reportBatchItemFailures: true,
        bisectBatchOnError: true,
        retryAttempts: USAGE_METRICS_INDEX_SYNC_RETRY_ATTEMPTS,
        maxRecordAge: USAGE_METRICS_INDEX_SYNC_MAX_RECORD_AGE,
        onFailure: new SqsDlq(deadLetterQueue),
    });
    if (config.app.govCloud.enabled) {
        (mapping.node.defaultChild as lambda.CfnEventSourceMapping).addPropertyDeletionOverride(
            "Tags"
        );
    }

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagDynamoStreamListWildcard(fun);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(fun);
    return fun;
}
