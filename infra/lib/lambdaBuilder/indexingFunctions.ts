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
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { LAMBDA_PYTHON_RUNTIME } from "../../config/config";
import * as Service from "../helper/service-helper";
import * as Config from "../../config/config";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as sqs from "aws-cdk-lib/aws-sqs";
import {
    suppressCdkNagErrorsByGrantReadWrite,
    grantReadWritePermissionsToAllAssetBuckets,
    grantReadPermissionsToAllAssetBuckets,
} from "../helper/security";
import * as iam from "aws-cdk-lib/aws-iam";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    suppressCdkNagLambda,
    suppressCdkNagDynamoStreamListWildcard,
    setupSecurityAndLoggingEnvironmentAndPermissions,
} from "../helper/security";
import { searchLambdasInVpc } from "../helper/searchPlacement";
import { grantUsageMetricsProducer } from "./usageMetricsFunctions";

// The single orchestration-bus event sqsBucketSync publishes (publish_to_orchestration_bus in
// backend/backend/handlers/indexing/sqsBucketSync.py): Source is the deployment's event-source prefix
// followed by this suffix, and DetailType is fixed. The handler builds the same two literals from its
// ORCHESTRATION_EVENT_SOURCE_PREFIX env var, and nothing else couples the two languages.
const FILE_UPLOAD_EVENT_SOURCE_SUFFIX = ".trigger.fileUpload";
const FILE_UPLOAD_EVENT_DETAIL_TYPE = "asset.file.uploaded";

/**
 * A bucket sync function (`handlers/indexing/sqsBucketSync.py`, created or deleted events).
 *
 * With a bucket name it is the static path of one registration of the deployment configuration: it
 * serves that bucket and prefix (`ASSET_BUCKET_NAME`, `ASSET_BUCKET_PREFIX`, `DEFAULT_DATABASE_ID`) and
 * holds the grants on every configured asset bucket. Without one (`bucketName` undefined) it is one of
 * the two shared functions of the buckets registered at run time (#1735): the three variables are left
 * out, so the handler serves any active run-time registration, and no configured-bucket grant is added;
 * the caller tags its role so the run-time buckets' policies admit it. With
 * app.assetBuckets.runtimeRegistration on, every bucket sync function gets
 * `RUNTIME_BUCKET_REGISTRATION_ENABLED=true` (the static path then drops the records of run-time rows
 * and guards the sync ledger against a version the other path wrote); with it off, nothing changes.
 */
export function buildSqsBucketSyncFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    bucketName: string | undefined,
    bucketPrefix: string | undefined,
    defaultDatabaseId: string | undefined,
    handlerType: "created" | "deleted",
    index: number | string,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    rejectedQueue?: sqs.IQueue
): lambda.Function {
    const staticPath = bucketName !== undefined;
    // Lambda's recursive-loop detection stays on (the default) for both directions: bucket sync writes
    // no object back to its bucket. The VAMS object tags it writes raise only s3:ObjectTagging events,
    // which no bucket notification subscribes to.
    const fun = new lambda.Function(scope, "sqsBucketSync-" + handlerType + "-" + index, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.indexing.sqsBucketSync.lambda_handler_` + handlerType,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,

        environment: {
            FILE_INDEXER_SNS_TOPIC_ARN: storageResources.sns.fileIndexerSnsTopic.topicArn,
            ...(staticPath
                ? {
                      ASSET_BUCKET_NAME: bucketName,
                      ASSET_BUCKET_PREFIX: bucketPrefix ?? "",
                      DEFAULT_DATABASE_ID: defaultDatabaseId ?? "",
                  }
                : {}),
            ORCHESTRATION_BUS_NAME: storageResources.eventBridge.orchestrationBus.eventBusName,
            ORCHESTRATION_EVENT_SOURCE_PREFIX: storageResources.eventBridge.eventSourcePrefix,
        },
    });
    if (Config.isRuntimeBucketsEnabled(config)) {
        fun.addEnvironment("RUNTIME_BUCKET_REGISTRATION_ENABLED", "true");
    }

    storageResources.dynamo.assetFileMetadataStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.assetFileVersionHistoryStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.assetHistoryStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.fileAttributeStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.assetStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.databaseStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.s3AssetBucketsStorageTable.grantReadData(fun);
    storageResources.dynamo.assetVersionsStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.tagTypeStorageTable.grantReadData(fun);
    storageResources.dynamo.tagStorageTable.grantReadData(fun);

    // Grant SNS publish permissions
    storageResources.sns.fileIndexerSnsTopic.grantPublish(fun);

    // A record that cannot be attributed by rule goes to the deployment's rejected-record queue.
    if (rejectedQueue) {
        fun.addEnvironment("BUCKET_SYNC_REJECTED_QUEUE_URL", rejectedQueue.queueUrl);
        rejectedQueue.grantSendMessages(fun);
    }

    // Grant EventBridge publish to the orchestration bus (fileUpload trigger delivery), scoped to the
    // one event the handler emits. A PutEvents request carries a set of entries, so its source and
    // detail-type condition keys are multi-valued and take the ForAllValues operator: a batch is
    // allowed only when every entry carries this source and detail type.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["events:PutEvents"],
            resources: [storageResources.eventBridge.orchestrationBus.eventBusArn],
            conditions: {
                "ForAllValues:StringEquals": {
                    "events:source": `${storageResources.eventBridge.eventSourcePrefix}${FILE_UPLOAD_EVENT_SOURCE_SUFFIX}`,
                    "events:detail-type": FILE_UPLOAD_EVENT_DETAIL_TYPE,
                },
            },
        })
    );

    // Usage metrics (#3103): the created-file handler counts a file written straight into the bucket as
    // an upload; the deleted-file handler records nothing.
    if (handlerType === "created") {
        grantUsageMetricsProducer(fun, storageResources, config);
    }

    if (staticPath) {
        grantReadWritePermissionsToAllAssetBuckets(fun, "readWrite");
    }
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    suppressCdkNagErrorsByGrantReadWrite(fun);
    return fun;
}

export function buildReindexerFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "crOsReindexer";
    const inVpc = searchLambdasInVpc(config);
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.indexing.crReindexer.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? vpc : undefined, //Provisioned OpenSearch, a private Serverless collection, or useForAllLambdas
        vpcSubnets: inVpc ? { subnets: subnets } : undefined,

        environment: {
            OPENSEARCH_ASSET_INDEX_SSM_PARAM: config.openSearchAssetIndexNameSSMParam,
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

    // Grant DynamoDB permissions
    storageResources.dynamo.assetStorageTable.grantReadData(fun);
    storageResources.dynamo.s3AssetBucketsStorageTable.grantReadData(fun);
    storageResources.dynamo.assetFileMetadataStorageTable.grantReadWriteData(fun);

    // Grant S3 read permissions
    grantReadPermissionsToAllAssetBuckets(fun);

    // Apply security helpers
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    suppressCdkNagErrorsByGrantReadWrite(fun);

    return fun;
}

export function buildFileIndexerSnsQueuingFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "fileIndexerSnsQueuing";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.indexing.snsQueuing.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(5),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            SNS_TOPIC_ARN: storageResources.sns.fileIndexerSnsTopic.topicArn,
        },
    });

    // Grant SNS publish permissions
    storageResources.sns.fileIndexerSnsTopic.grantPublish(fun);

    // Grant stream read permissions
    storageResources.dynamo.assetFileMetadataStorageTable.grantStreamRead(fun);
    storageResources.dynamo.fileAttributeStorageTable.grantStreamRead(fun);

    // Apply security helpers
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagDynamoStreamListWildcard(fun);
    suppressCdkNagLambda(fun);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);

    return fun;
}

export function buildAssetIndexerSnsQueuingFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "assetIndexerSnsQueuing";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.indexing.snsQueuing.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(5),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            SNS_TOPIC_ARN: storageResources.sns.assetIndexerSnsTopic.topicArn,
        },
    });

    // Grant SNS publish permissions
    storageResources.sns.assetIndexerSnsTopic.grantPublish(fun);

    // Grant stream read permissions
    storageResources.dynamo.assetStorageTable.grantStreamRead(fun);
    storageResources.dynamo.assetFileMetadataStorageTable.grantStreamRead(fun);
    storageResources.dynamo.assetLinksStorageTableV2.grantStreamRead(fun);
    storageResources.dynamo.assetLinksMetadataStorageTable.grantStreamRead(fun);

    // Apply security helpers
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagDynamoStreamListWildcard(fun);
    suppressCdkNagLambda(fun);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);

    return fun;
}

export function buildDatabaseIndexerSnsQueuingFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "databaseIndexerSnsQueuing";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.indexing.snsQueuing.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(5),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            SNS_TOPIC_ARN: storageResources.sns.databaseIndexerSnsTopic.topicArn,
        },
    });

    // Grant SNS publish permissions
    storageResources.sns.databaseIndexerSnsTopic.grantPublish(fun);

    // Grant stream read permissions
    storageResources.dynamo.databaseStorageTable.grantStreamRead(fun);
    storageResources.dynamo.databaseMetadataStorageTable.grantStreamRead(fun);

    // Apply security helpers
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagDynamoStreamListWildcard(fun);
    suppressCdkNagLambda(fun);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);

    return fun;
}

/**
 * The deploy-time custom resource handler that marks the asset location index ready on a new
 * deployment (handlers/indexing/crAssetLocationIndexMarker.py). It reads the asset table's creation
 * time and whether it holds a row, writes one SSM String parameter without overwriting it, and deletes
 * that parameter when the resource is deleted.
 */
export function buildAssetLocationIndexMarkerFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    markerParameterName: string
): lambda.Function {
    const inVpc = config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas;
    const fun = new lambda.Function(scope, "crAssetLocationIndexMarker", {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.indexing.crAssetLocationIndexMarker.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(2),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? vpc : undefined,
        vpcSubnets: inVpc ? { subnets: subnets } : undefined,
    });

    const assetTable = storageResources.dynamo.assetStorageTable;
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:DescribeTable", "dynamodb:Scan"],
            resources: [assetTable.tableArn],
        })
    );
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["ssm:PutParameter", "ssm:DeleteParameter"],
            resources: [Service.IAMArn(markerParameterName.replace(/^\//, "")).ssm],
        })
    );

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    return fun;
}
