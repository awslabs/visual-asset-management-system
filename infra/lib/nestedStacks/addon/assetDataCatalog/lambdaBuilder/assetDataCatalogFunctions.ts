/*
 * Asset Data Catalog add-on: backend Lambda function builders (two API services, two queue consumers
 * and the reconcile sweep).
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { createHash } from "crypto";
import * as path from "path";
import { Duration, Lazy, Names, Size, Stack } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as ecr_assets from "aws-cdk-lib/aws-ecr-assets";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as sqs from "aws-cdk-lib/aws-sqs";
import { Construct } from "constructs";
import * as Config from "../../../../../config/config";
import {
    API_GATEWAY_DEFAULT_TIMEOUT_SECONDS,
    LAMBDA_PYTHON_RUNTIME,
} from "../../../../../config/config";
import {
    addIamNagSuppressions,
    globalLambdaEnvironmentsAndPermissions,
    grantAuditLogWritePermissions,
    grantCatalogAccessToAllAssetBuckets,
    suppressCdkNagErrorsByGrantReadWrite,
    suppressCdkNagLambda,
} from "../../../../helper/security";
import { IAMArn, Service } from "../../../../helper/service-helper";
import { vamsAwsCustomResource } from "../../../../helper/customResourceRole";
import { PhysicalResourceId } from "aws-cdk-lib/custom-resources";
import { assetDataCatalogRangeReadsEnvironment } from "../../../../../config/addon/assetDataCatalogRos2Config";
import {
    ASSET_LOCATION_INDEX,
    storageResources,
} from "../../../storage/storageBuilder-nestedStack";
import {
    CATALOGED_ASSETS_BY_DATABASE_INDEX,
    CATALOGED_ASSETS_INDEX,
    CatalogStorageResources,
    DEREGISTERED_ASSETS_INDEX,
} from "../assetDataCatalogTables";
import { ASSET_DATA_CATALOG_FILE_INDEX_TABLE } from "../assetDataCatalogNames";
import { dataCatalogRecursiveLoop } from "./catalogLauncherFunctions";

/** The AWS services an Asset Data Catalog principal reaches data encrypted with the deployment key through. */
export type CatalogKmsService = "dynamodb" | "s3" | "sqs" | "events" | "athena";

/**
 * The deployment key, only through the services a principal uses it by (`kms:ViaService`). No add-on handler calls
 * AWS KMS directly, so no statement allows a direct call, and none lists keys or aliases (those actions have no
 * resource type).
 *
 * - Amazon S3 (SSE-KMS objects), Amazon SQS (KMS queues), Amazon EventBridge (the CMK bus) and Amazon Athena (its
 *   SSE_KMS results) use `kms:Decrypt`, `kms:GenerateDataKey*` and `kms:DescribeKey`.
 * - Amazon DynamoDB under a customer managed key documents `kms:Encrypt`, `kms:Decrypt`, `kms:ReEncrypt*`,
 *   `kms:GenerateDataKey*`, `kms:DescribeKey` and `kms:CreateGrant` ("Authorizing use of your KMS key"); those come
 *   only through DynamoDB, and `kms:CreateGrant` only with `kms:GrantIsForAWSResource`.
 */
export function grantCatalogKms(
    grantee: iam.IGrantable,
    kmsKey: kms.IKey | undefined,
    services: CatalogKmsService[]
): void {
    if (!kmsKey || services.length === 0) return;
    const principal = grantee.grantPrincipal;
    const via = (list: CatalogKmsService[]) => ({
        StringLike: { "kms:ViaService": list.map((service) => `${service}.*`) },
    });
    const others = services.filter((service) => service !== "dynamodb");
    if (others.length > 0) {
        principal.addToPrincipalPolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"],
                resources: [kmsKey.keyArn],
                conditions: via(others),
            })
        );
    }
    if (services.includes("dynamodb")) {
        principal.addToPrincipalPolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: [
                    "kms:Decrypt",
                    "kms:Encrypt",
                    "kms:ReEncrypt*",
                    "kms:GenerateDataKey*",
                    "kms:DescribeKey",
                ],
                resources: [kmsKey.keyArn],
                conditions: via(["dynamodb"]),
            })
        );
        principal.addToPrincipalPolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["kms:CreateGrant"],
                resources: [kmsKey.keyArn],
                conditions: {
                    Bool: { "kms:GrantIsForAWSResource": "true" },
                    ...via(["dynamodb"]),
                },
            })
        );
    }
}

// ---------------------------------------------------------------------------------------------------------------
// Table and queue grants without the key: CDK's `table.grant*Data`, `queue.grantSendMessages`,
// `queue.grantConsumeMessages` and `SqsEventSource` each add an unconditioned statement on the table's or queue's
// KMS key. Every add-on role takes these instead, and the key only through `grantCatalogKms` (`kms:ViaService`).
// ---------------------------------------------------------------------------------------------------------------

/** CDK's table read actions without the stream ones (no add-on function reads a stream). */
export const CATALOG_TABLE_READ_ACTIONS = [
    "dynamodb:BatchGetItem",
    "dynamodb:ConditionCheckItem",
    "dynamodb:DescribeTable",
    "dynamodb:GetItem",
    "dynamodb:Query",
    "dynamodb:Scan",
];
/** CDK's table write actions. */
export const CATALOG_TABLE_WRITE_ACTIONS = [
    "dynamodb:BatchWriteItem",
    "dynamodb:DeleteItem",
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
];
/** `queue.grantSendMessages`'s actions. */
export const CATALOG_QUEUE_SEND_ACTIONS = [
    "sqs:SendMessage",
    "sqs:GetQueueAttributes",
    "sqs:GetQueueUrl",
];
/** `queue.grantConsumeMessages`'s actions (what a Lambda event source mapping polls with). */
export const CATALOG_QUEUE_CONSUME_ACTIONS = [
    "sqs:ReceiveMessage",
    "sqs:ChangeMessageVisibility",
    "sqs:GetQueueUrl",
    "sqs:DeleteMessage",
    "sqs:GetQueueAttributes",
];

/**
 * A table, read (and written with `write`), with no statement on the table's key. `indexes` adds the table's
 * `index/*` ARN and is true only for a table that has global secondary indexes (asset, constraints, catalog
 * state, bucket registrations), as CDK's own grant does; the other tables get the table ARN alone.
 */
export function grantCatalogTable(
    grantee: iam.IGrantable,
    tableArn: string,
    options: { indexes: boolean; write?: boolean }
): void {
    grantee.grantPrincipal.addToPrincipalPolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: [
                ...CATALOG_TABLE_READ_ACTIONS,
                ...(options.write ? CATALOG_TABLE_WRITE_ACTIONS : []),
            ],
            resources: options.indexes ? [tableArn, `${tableArn}/index/*`] : [tableArn],
        })
    );
}

/** Send to a queue, with no statement on the queue's key. */
export function grantCatalogQueueSend(grantee: iam.IGrantable, queue: sqs.IQueue): void {
    grantee.grantPrincipal.addToPrincipalPolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: CATALOG_QUEUE_SEND_ACTIONS,
            resources: [queue.queueArn],
        })
    );
}

/** Consume a queue (the event source mapping's poll), with no statement on the queue's key. */
export function grantCatalogQueueConsume(grantee: iam.IGrantable, queue: sqs.IQueue): void {
    grantee.grantPrincipal.addToPrincipalPolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: CATALOG_QUEUE_CONSUME_ACTIONS,
            resources: [queue.queueArn],
        })
    );
}

/**
 * The event source mapping `SqsEventSource` would add, under the same construct id (`SqsEventSource:<queue id>`
 * on the function), so the synthesized logical ID is unchanged and an upgrade updates the mapping in place (Lambda
 * refuses a second SQS mapping for the same function and queue, so a replacement would fail), plus the consume
 * grant without the key.
 */
export function addCatalogSqsEventSource(
    fn: lambda.Function,
    queue: sqs.IQueue,
    settings: {
        enabled?: boolean;
        batchSize?: number;
        maxBatchingWindow?: Duration;
        maxConcurrency?: number;
        reportBatchItemFailures?: boolean;
    }
): lambda.EventSourceMapping {
    const esm = fn.addEventSourceMapping(`SqsEventSource:${Names.nodeUniqueId(queue.node)}`, {
        eventSourceArn: queue.queueArn,
        ...settings,
    });
    grantCatalogQueueConsume(fn, queue);
    return esm;
}

/**
 * Caps a queue consumer's concurrent invocations where the event source mapping carries no `ScalingConfig`: the
 * restricted partitions (`govCloud.enabled`, which includes the EU Sovereign templates), where the mapping's
 * `ScalingConfig.MaximumConcurrency` is not confirmed. The cap is the function's own reserved concurrency, so the
 * same number bounds the consumer. Whether those partitions accept `ScalingConfig` is decided by the restricted
 * partition validation; until then neither catalog queue mapping sets it there.
 */
export function capConcurrencyWithReservation(fn: lambda.Function, maxConcurrency: number): void {
    (fn.node.defaultChild as lambda.CfnFunction).reservedConcurrentExecutions = maxConcurrency;
}

/**
 * The add-on's form of the core `setupSecurityAndLoggingEnvironmentAndPermissions` (which stays as it is for every
 * other VAMS function): read on the authorization tables (constraints, user roles, roles) without their key, and the
 * audit log write grant.
 */
export function grantCatalogAuthorizationTables(
    fn: lambda.Function,
    storageResources: storageResources
): void {
    const dynamo = storageResources.dynamo;
    // Only the constraints table has indexes (the enforcer queries them); user roles and roles have none.
    grantCatalogTable(fn, dynamo.constraintsStorageTable.tableArn, { indexes: true });
    grantCatalogTable(fn, dynamo.userRolesStorageTable.tableArn, { indexes: false });
    grantCatalogTable(fn, dynamo.rolesStorageTable.tableArn, { indexes: false });
    grantAuditLogWritePermissions(fn, storageResources);
    addIamNagSuppressions(fn, [
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Index ARNs of the constraints table: the authorization check queries its global secondary " +
                "indexes, and a GSI query is denied without the `index/*` resource. One named table, no " +
                "other index wildcard.",
            appliesTo: [{ regex: "/^Resource::<.*Table.*\\.Arn>/index/\\*$/g" }],
        },
    ]);
}

/** What every builder takes. `environment` is merged over the configuration environment. */
export interface AssetDataCatalogFunctionProps {
    config: Config.Config;
    storageResources: CatalogStorageResources;
    lambdaCommonBaseLayer: LayerVersion;
    vpc?: ec2.IVpc;
    subnets?: ec2.ISubnet[];
    /** The four `ASSET_DATA_CATALOG_*` names and any function-specific variable. */
    environment: Record<string, string>;
}

/** `catalog.useFargateExtractor` -> `CATALOG_USE_FARGATE_EXTRACTOR`. */
function upperSnake(keyPath: string): string {
    return keyPath
        .split(".")
        .map((segment) => segment.replace(/([a-z0-9])([A-Z])/g, "$1_$2").toUpperCase())
        .join("_");
}

/**
 * One `DATA_CATALOG_{UPPER_SNAKE(path)}` entry per configuration key of the add-on except `enabled` and `ros2`
 * (14 entries), plus `DATA_CATALOG_ROS2_HEALTH_STATS_ENABLED`, the one ROS 2 value a function reads. The other
 * `ros2` keys (compute caps) are left out: a function's environment is capped at 4 KB and the compute features
 * that read them add their own variables when they exist. Booleans are `"true"` or `"false"`.
 */
export function dataCatalogConfigEnvironment(config: Config.Config): Record<string, string> {
    const block = config.app.addons.useAssetDataCatalog as unknown as Record<string, unknown>;
    const environment: Record<string, string> = {};
    for (const group of Object.keys(block)) {
        const value = block[group];
        if (group === "enabled" || group === "ros2" || typeof value !== "object" || value === null)
            continue;
        for (const [key, leaf] of Object.entries(value as Record<string, unknown>)) {
            // `launcher.launchRate` is an object: only the launcher reads it, through its own variables.
            if (typeof leaf === "object" && leaf !== null) continue;
            environment[`DATA_CATALOG_${upperSnake(`${group}.${key}`)}`] = String(leaf);
        }
    }
    environment.DATA_CATALOG_ROS2_HEALTH_STATS_ENABLED = String(
        config.app.addons.useAssetDataCatalog.ros2.healthStats.enabled
    );
    // Two more values while `ros2.rangeReads` is on, none otherwise.
    Object.assign(environment, assetDataCatalogRangeReadsEnvironment(config));
    return environment;
}

/**
 * The compliance quarantine setting of the query function, which builds and filters query scopes, and of the ROS 2
 * job function, which signs output download links under the core download's quarantine block (the service function
 * counts assets and reads no quarantine state). The scope
 * module fails closed on an unset or invalid value (503), so the variable is always set, to exactly "true" or
 * "false", unlike the core download handlers, which read an unset variable as off. While it is "true" the
 * compliance asset-state table name is passed too, so the guard does not resolve it through the parameter store.
 */
export function quarantineEnvironment(
    config: Config.Config,
    storageResources: CatalogStorageResources
): Record<string, string> {
    const on = config.app.compliance.quarantineBlocksDownload;
    return {
        COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD: on ? "true" : "false",
        ...(on && {
            COMPLIANCE_ASSET_STATE_STORAGE_TABLE_NAME:
                storageResources.dynamo.complianceAssetStateStorageTable.tableName,
        }),
    };
}

type FunctionKind = "api" | "worker";

export interface BackendFunctionSpec {
    name: string;
    kind: FunctionKind;
    recursiveLoop?: lambda.RecursiveLoop;
}

function buildBackendFunction(
    scope: Construct,
    spec: BackendFunctionSpec,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    const { name, kind, recursiveLoop } = spec;
    const { config } = props;
    const inVpc =
        config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas && !!props.vpc;
    const fn = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../../../../backend/backend`)),
        handler: `handlers.addon.assetDataCatalog.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [props.lambdaCommonBaseLayer],
        timeout:
            kind === "api"
                ? Duration.seconds(API_GATEWAY_DEFAULT_TIMEOUT_SECONDS)
                : Duration.seconds(900),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? props.vpc : undefined,
        vpcSubnets: inVpc && props.subnets ? { subnets: props.subnets } : undefined,
        recursiveLoop,
        environment: {
            ...dataCatalogConfigEnvironment(config),
            ...(name === "dataCatalogQueryService" || name === "dataCatalogRos2Jobs"
                ? quarantineEnvironment(config, props.storageResources)
                : {}),
            ...props.environment,
        },
    });
    // The tables and the asset buckets; the query function also reads and writes Athena's SSE_KMS results (Athena
    // reaches S3 with the caller's credentials, so S3 calls the key for it) and sends to no queue; the others send
    // to or consume the add-on queues. No handler calls AWS KMS itself.
    grantCatalogKms(
        fn,
        props.storageResources.encryption.kmsKey,
        name === "dataCatalogQueryService"
            ? ["dynamodb", "s3", "athena"]
            : name === "dataCatalogRos2Jobs"
            ? ["dynamodb", "s3"]
            : ["dynamodb", "s3", "sqs"]
    );
    grantCatalogAuthorizationTables(fn, props.storageResources);
    globalLambdaEnvironmentsAndPermissions(fn, config);
    // Covers the AWSLambdaVPCAccessExecutionRole managed policy the VPC ENI aspect adds.
    suppressCdkNagLambda(fn);
    // Names the table `index/*`, `grantInvoke` and bucket-object `/*` shapes the data plane grants emit.
    suppressCdkNagErrorsByGrantReadWrite(scope);
    return fn;
}

/** One of the add-on's backend functions (the shared builder, for the builders in sibling files). */
export function buildAssetDataCatalogBackendFunction(
    scope: Construct,
    spec: BackendFunctionSpec,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    return buildBackendFunction(scope, spec, props);
}

/** Backs the asset status, schema, reprocess and database schema routes. API default timeout. */
export function buildAssetDataCatalogServiceFunction(
    scope: Construct,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    return buildBackendFunction(scope, { name: "assetDataCatalogService", kind: "api" }, props);
}

/** Backs the query start, status, results and resolve routes and the five-minute query reaper. API default timeout. */
export function buildDataCatalogQueryServiceFunction(
    scope: Construct,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    return buildBackendFunction(scope, { name: "dataCatalogQueryService", kind: "api" }, props);
}

/**
 * Consumes the file topic's queue. Recursive-loop detection stays on: a catalog write that reaches it
 * again carries the catalog stamp and is dropped, so a chain ends within three to four hops.
 */
export function buildAssetDataCatalogFileSyncFunction(
    scope: Construct,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    return buildBackendFunction(scope, { name: "assetDataCatalogFileSync", kind: "worker" }, props);
}

/** Consumes the asset topic's queue. Recursive-loop detection stays on; its alarm reports any drop. */
export function buildAssetDataCatalogAssetSyncFunction(
    scope: Construct,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    return buildBackendFunction(
        scope,
        { name: "assetDataCatalogAssetSync", kind: "worker" },
        props
    );
}

/**
 * The reconcile sweep, started by a schedule or an operator. The sweep invokes itself asynchronously to
 * continue a long pass, as the vector reindexer does (`vectorSelfContinuationRecursiveLoop`), and bounds
 * that chain itself; the detection exists in `aws` and `aws-eusc` only.
 */
export function buildAssetDataCatalogReconcileSweepFunction(
    scope: Construct,
    props: AssetDataCatalogFunctionProps
): lambda.Function {
    return buildBackendFunction(
        scope,
        {
            name: "assetDataCatalogReconcileSweep",
            kind: "worker",
            recursiveLoop: dataCatalogRecursiveLoop(props.config),
        },
        props
    );
}

/**
 * Reason for the asset-bucket object wildcard of the query role.
 *
 * Object paths are chosen by the query compiler from the Glue Locations the catalog pipeline registered,
 * never by callers; the wildcard is the key part Amazon S3 requires to cover the objects of one named bucket.
 */
export const DATA_CATALOG_QUERY_S3_NAG_REASON =
    "Athena reads catalog and in-place dataset objects with the query Lambda's identity through forward access sessions; there is no execution role.";

/**
 * Reason for the object wildcards of the catalog pipeline's write grant (passed for the pipeline and prune
 * roles).
 *
 * IAM `*` spans `/`, so one pattern per registration covers the `.vams-catalog/` folder of every asset without
 * enumerating them; the code confines each write to the executing asset's own folder.
 */
export const DATA_CATALOG_CATALOG_WRITE_NAG_REASON =
    "The catalog pipeline writes only inside each asset's .vams-catalog/ folder.";

/**
 * Reason for the Glue table wildcard. The per-asset tables are created at runtime, so their names are
 * unknown at synthesis; the scope is the add-on's own Glue database (name hash frozen at first deploy).
 */
export const DATA_CATALOG_GLUE_TABLE_NAG_REASON =
    "Per-asset tables are created at runtime; the scope is the add-on's own Glue database.";

/**
 * The `appliesTo` regex of the Glue table wildcard. The account field accepts an account id (a synth with
 * `env.account`) and the `<AWS::AccountId>` pseudo-parameter (a synth without it).
 */
export function DATA_CATALOG_GLUE_TABLE_APPLIES_TO(databaseName: string): string {
    return `/^Resource::arn:<AWS::Partition>:glue:[^:]+:(?:[^:]+|<AWS::AccountId>):table\\/${databaseName}\\/\\*$/g`;
}

/**
 * Grants Glue actions on the add-on's own catalog, database and `table/{databaseName}/*` ARNs. When the
 * grantee is a construct, writes the scoped IAM5 entry for the table wildcard.
 */
export function grantAssetDataCatalogGlue(
    grantee: iam.IGrantable,
    config: Config.Config,
    databaseName: string,
    actions: string[]
): void {
    if (!Construct.isConstruct(grantee)) {
        throw new Error("grantAssetDataCatalogGlue: the grantee must be a construct");
    }
    const stack = Stack.of(grantee as Construct);
    const format = (resource: string, resourceName?: string) =>
        stack.formatArn({ service: "glue", resource, resourceName });
    grantee.grantPrincipal.addToPrincipalPolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: actions.map((action) => `glue:${action}`),
            resources: [
                format("catalog"),
                format("database", databaseName),
                format("table", `${databaseName}/*`),
            ],
        })
    );
    addIamNagSuppressions(grantee as Construct, [
        {
            id: "AwsSolutions-IAM5",
            reason: DATA_CATALOG_GLUE_TABLE_NAG_REASON,
            appliesTo: [{ regex: DATA_CATALOG_GLUE_TABLE_APPLIES_TO(databaseName) }],
        },
    ]);
}

/**
 * Asset sync's Glue actions (the removal half and the enable half, which re-registers tables and the partition). On the
 * per-asset tables `a_*`: read, create and delete. On the shared `file_index` table only: read and the partition calls
 * (`DeletePartition` is the action Glue also checks for the batch delete, `CATALOG_GLUE_DEPENDENT_ACTIONS`). So
 * `DeleteTable` cannot reach `file_index`. `GetTables` lists the database (the second pass finds a table by prefix) and
 * `GetDatabase` reads the instance id. `GetPartitions` is not granted: nothing calls it.
 */
export const ASSET_SYNC_GLUE_A_TABLE_ACTIONS = ["GetTable", "CreateTable", "DeleteTable"];
export const ASSET_SYNC_GLUE_FILE_INDEX_ACTIONS = [
    "GetTable",
    "BatchCreatePartition",
    "BatchDeletePartition",
    "DeletePartition",
];
export const ASSET_SYNC_GLUE_DATABASE_ACTIONS = ["GetDatabase", "GetTables"];

function grantAssetSyncGlue(fn: lambda.Function, databaseName: string): void {
    const stack = Stack.of(fn);
    const arn = (resource: string, resourceName?: string) =>
        stack.formatArn({ service: "glue", resource, resourceName });
    const base = [arn("catalog"), arn("database", databaseName)];
    const statement = (actions: string[], tables: string[]) =>
        fn.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: actions.map((a) => `glue:${a}`),
                resources: [...base, ...tables.map((t) => arn("table", `${databaseName}/${t}`))],
            })
        );
    statement(ASSET_SYNC_GLUE_DATABASE_ACTIONS, ["*"]);
    statement(ASSET_SYNC_GLUE_A_TABLE_ACTIONS, ["a_*"]);
    statement(ASSET_SYNC_GLUE_FILE_INDEX_ACTIONS, [ASSET_DATA_CATALOG_FILE_INDEX_TABLE]);
    addIamNagSuppressions(fn, [
        {
            id: "AwsSolutions-IAM5",
            reason: DATA_CATALOG_GLUE_TABLE_NAG_REASON,
            appliesTo: [
                { regex: DATA_CATALOG_GLUE_TABLE_APPLIES_TO(databaseName) },
                {
                    regex: `/^Resource::arn:<AWS::Partition>:glue:[^:]+:(?:[^:]+|<AWS::AccountId>):table\\/${databaseName}\\/a_\\*$/g`,
                },
            ],
        },
    ]);
}

export const dynamoStatement = (actions: string[], resources: string[]) =>
    new iam.PolicyStatement({ effect: iam.Effect.ALLOW, actions, resources });

/** What `dataCatalogQueryService` calls on the query-state table. */
const QUERY_FUNCTION_QUERY_TABLE_CALLS = [
    "dynamodb:GetItem",
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
    "dynamodb:BatchGetItem",
];

export const DYNAMO_STATE_WRITE_CALLS = [
    "dynamodb:GetItem",
    "dynamodb:Query",
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
    "dynamodb:BatchWriteItem",
];

/**
 * Every DynamoDB call asset sync makes, by table or by the one index it queries (never `index/*`).
 * The backend tests that record each handler's calls compare against this constant.
 */
export const ASSET_SYNC_DYNAMO_CALLS = {
    assetDataCatalogState: DYNAMO_STATE_WRITE_CALLS,
    asset: ["dynamodb:GetItem"],
    assetLocationIndex: ["dynamodb:Query"],
    s3AssetBuckets: ["dynamodb:Query"],
    s3AssetBucketsByName: ["dynamodb:Query"],
    workflowExecutionInputsByAsset: ["dynamodb:Query"],
};

/**
 * Every DynamoDB call the reconcile sweep makes (the sweep's `SWEEP_GRANTS` mirrors it). The state table takes
 * no `PutItem` or `BatchWriteItem`: the sweep and the coverage diff read, update and delete rows, and the burst
 * markers that `launch_single_file` puts are written only for a queue message, which the sweep has none of. The
 * state table's `Scan` is the `backfillDeregistered` request's; the three state indexes are only queried; the
 * buckets table is read by key and by `bucketId`, never scanned.
 */
export const RECONCILE_SWEEP_DYNAMO_CALLS = {
    assetDataCatalogState: [
        "dynamodb:GetItem",
        "dynamodb:Query",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        "dynamodb:Scan",
    ],
    assetDataCatalogStateIndexes: ["dynamodb:Query"],
    asset: ["dynamodb:GetItem", "dynamodb:Scan"],
    assetLocationIndex: ["dynamodb:Query"],
    s3AssetBuckets: ["dynamodb:GetItem", "dynamodb:Query"],
    s3AssetBucketsByName: ["dynamodb:Query"],
};

/** Asset sync's statements: one per table or index, in the order of `ASSET_SYNC_DYNAMO_CALLS`. */
export function assetSyncDynamoStatements(
    storageResources: CatalogStorageResources
): iam.PolicyStatement[] {
    const dynamo = storageResources.dynamo;
    return [
        dynamoStatement(ASSET_SYNC_DYNAMO_CALLS.assetDataCatalogState, [
            dynamo.assetDataCatalogStateStorageTable.tableArn,
        ]),
        dynamoStatement(ASSET_SYNC_DYNAMO_CALLS.asset, [dynamo.assetStorageTable.tableArn]),
        dynamoStatement(ASSET_SYNC_DYNAMO_CALLS.assetLocationIndex, [
            `${dynamo.assetStorageTable.tableArn}/index/${ASSET_LOCATION_INDEX}`,
        ]),
        dynamoStatement(ASSET_SYNC_DYNAMO_CALLS.s3AssetBuckets, [
            dynamo.s3AssetBucketsStorageTable.tableArn,
        ]),
        dynamoStatement(ASSET_SYNC_DYNAMO_CALLS.s3AssetBucketsByName, [
            `${dynamo.s3AssetBucketsStorageTable.tableArn}/index/bucketNameGSI`,
        ]),
        dynamoStatement(ASSET_SYNC_DYNAMO_CALLS.workflowExecutionInputsByAsset, [
            `${dynamo.workflowExecutionInputsStorageTable.tableArn}/index/WorkflowExecInputsByAssetGSI`,
        ]),
    ];
}

/** The reconcile sweep's statements, in the order of `RECONCILE_SWEEP_DYNAMO_CALLS`. */
export function reconcileSweepDynamoStatements(
    storageResources: CatalogStorageResources
): iam.PolicyStatement[] {
    const dynamo = storageResources.dynamo;
    const state = dynamo.assetDataCatalogStateStorageTable.tableArn;
    return [
        dynamoStatement(RECONCILE_SWEEP_DYNAMO_CALLS.assetDataCatalogState, [state]),
        dynamoStatement(RECONCILE_SWEEP_DYNAMO_CALLS.assetDataCatalogStateIndexes, [
            `${state}/index/${CATALOGED_ASSETS_INDEX}`,
            `${state}/index/${CATALOGED_ASSETS_BY_DATABASE_INDEX}`,
            `${state}/index/${DEREGISTERED_ASSETS_INDEX}`,
        ]),
        dynamoStatement(RECONCILE_SWEEP_DYNAMO_CALLS.asset, [dynamo.assetStorageTable.tableArn]),
        dynamoStatement(RECONCILE_SWEEP_DYNAMO_CALLS.assetLocationIndex, [
            `${dynamo.assetStorageTable.tableArn}/index/${ASSET_LOCATION_INDEX}`,
        ]),
        dynamoStatement(RECONCILE_SWEEP_DYNAMO_CALLS.s3AssetBuckets, [
            dynamo.s3AssetBucketsStorageTable.tableArn,
        ]),
        dynamoStatement(RECONCILE_SWEEP_DYNAMO_CALLS.s3AssetBucketsByName, [
            `${dynamo.s3AssetBucketsStorageTable.tableArn}/index/bucketNameGSI`,
        ]),
    ];
}

/**
 * What `grantAssetDataCatalogFunctions` needs: the stack's resources and the five functions. Every function
 * already holds the deployment key through the services it uses (`grantCatalogKms`), so no KMS grant
 * is added here, and the table and queue grants are the key-less forms (`grantCatalogTable`,
 * `grantCatalogQueueSend`).
 */
export interface AssetDataCatalogGrantProps {
    config: Config.Config;
    storageResources: CatalogStorageResources;
    glueDatabaseName: string;
    workGroupName: string;
    resultsBucket: s3.IBucket;
    launcherQueue: sqs.IQueue;
    assetSyncQueue: sqs.IQueue;
    executionAbortFunctionName: string;
    executionDetailsFunctionName: string;
    functions: {
        assetDataCatalogService: lambda.Function;
        dataCatalogQueryService: lambda.Function;
        assetDataCatalogFileSync: lambda.Function;
        assetDataCatalogAssetSync: lambda.Function;
        assetDataCatalogReconcileSweep: lambda.Function;
    };
}

/** Construct id of the deploy-time call that adds the query role's self-trust statement. */
export const QUERY_ROLE_SELF_TRUST_ID = "QueryRoleSelfTrust";

/**
 * `query.scopedCredentials: enforce` (#3188). The query function starts each Athena query with a session of its OWN
 * role, narrowed by an inline session policy to what that statement reads, so a defect in the query path cannot make
 * Athena read another asset's objects. No new role: the same role assumes itself.
 *
 * - The role may call `sts:AssumeRole` on its own ARN (exact resource).
 * - Its trust policy must name its own ARN, which IAM refuses while the role does not exist, so the role is created
 *   with the Lambda service trust CDK writes, and one deploy-time call (`iam:UpdateAssumeRolePolicy` on this role
 *   only, through the stack's shared custom resource role, so no role is added) sets the trust to the Lambda service
 *   plus the role's own exact ARN. No wildcard, no other account, no account root. Turning the mode off (or the
 *   add-on) deletes the call, which writes the Lambda-only trust back.
 * - The role keeps its logical id and name: an upgrade updates it in place, never replaces it.
 * - With pre-created VAMS stack roles CDK cannot change the trust policy: the mode defaults to `off`, and with an
 *   explicit `enforce` the customer adds the statement (configuration warning); nothing is written to that role.
 * - The environment carries the role ARN, the workgroup's results location and, with the customer managed key, its
 *   ARN; the session policy names them.
 */
export function grantScopedQuerySessions(
    scope: Construct,
    fn: lambda.Function,
    props: AssetDataCatalogGrantProps
): void {
    const role = fn.role;
    if (!role) {
        throw new Error("The query function has no role");
    }
    fn.addEnvironment("DATA_CATALOG_QUERY_ROLE_ARN", role.roleArn);
    fn.addEnvironment(
        "DATA_CATALOG_QUERY_RESULTS_LOCATION",
        `s3://${props.resultsBucket.bucketName}/athena/`
    );
    const kmsKey = props.storageResources.encryption.kmsKey;
    if (kmsKey) {
        fn.addEnvironment("DATA_CATALOG_QUERY_KMS_KEY_ARN", kmsKey.keyArn);
    }
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["sts:AssumeRole"],
            resources: [role.roleArn],
        })
    );
    if (
        props.config.app.iamRoleConfig?.useCustomVamsStackRoles === true ||
        !(role instanceof iam.Role)
    ) {
        return;
    }
    const stack = Stack.of(scope);
    const lambdaService = Service("LAMBDA").PrincipalString;
    const trust = (self: boolean) =>
        stack.toJsonString({
            Version: "2012-10-17",
            Statement: [
                {
                    Effect: "Allow",
                    Principal: { Service: lambdaService },
                    Action: "sts:AssumeRole",
                },
                ...(self
                    ? [
                          {
                              Effect: "Allow",
                              Principal: { AWS: role.roleArn },
                              Action: "sts:AssumeRole",
                          },
                      ]
                    : []),
            ],
        });
    // The physical id carries a digest of the role's template trust: if a later change makes CloudFormation rewrite
    // that trust (which drops the self statement), the call's properties change too and it runs again after it.
    // Lazy, so the digest is taken from the rendered template trust at synth, not from construction-time tokens.
    const cfnRole = role.node.defaultChild as iam.CfnRole;
    const digest = Lazy.string({
        produce: () =>
            createHash("sha256")
                .update(JSON.stringify(stack.resolve(cfnRole.assumeRolePolicyDocument)))
                .digest("hex")
                .slice(0, 16),
    });
    const call = (self: boolean) => ({
        service: "IAM",
        action: "updateAssumeRolePolicy",
        parameters: { RoleName: role.roleName, PolicyDocument: trust(self) },
        physicalResourceId: PhysicalResourceId.of(`${QUERY_ROLE_SELF_TRUST_ID}-${digest}`),
    });
    const selfTrust = vamsAwsCustomResource(scope, QUERY_ROLE_SELF_TRUST_ID, {
        onCreate: call(true),
        onUpdate: call(true),
        onDelete: call(false),
        statements: [
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["iam:UpdateAssumeRolePolicy"],
                resources: [role.roleArn],
            }),
        ],
    });
    selfTrust.node.addDependency(role);
}

/** Results-bucket actions the query role needs for Athena's result files. */
const RESULTS_BUCKET_ACTIONS = [
    "s3:GetObject",
    "s3:PutObject",
    "s3:ListBucket",
    "s3:GetBucketLocation",
    "s3:AbortMultipartUpload",
    "s3:ListMultipartUploadParts",
    "s3:ListBucketMultipartUploads",
];

/** The grants of the five stack functions. The stack calls it once, after the queues and functions exist. */
export function grantAssetDataCatalogFunctions(
    scope: Construct,
    props: AssetDataCatalogGrantProps
): void {
    const { config, storageResources: storage, functions: fns } = props;
    const dynamo = storage.dynamo;
    const region = config.env.region;
    const stack = Stack.of(scope);

    // S3 on the asset buckets.
    grantCatalogAccessToAllAssetBuckets(
        fns.dataCatalogQueryService,
        "queryRead",
        region,
        DATA_CATALOG_QUERY_S3_NAG_REASON
    );
    grantCatalogAccessToAllAssetBuckets(fns.assetDataCatalogService, "queryRead", region);
    for (const fn of [
        fns.assetDataCatalogFileSync,
        fns.assetDataCatalogAssetSync,
        fns.assetDataCatalogReconcileSweep,
    ]) {
        grantCatalogAccessToAllAssetBuckets(fn, "subscriberRead", region);
    }

    // Glue, scoped to the add-on's own database.
    const glueGrants: [lambda.Function, string[]][] = [
        [
            fns.dataCatalogQueryService,
            ["GetDatabase", "GetTable", "GetPartitions", "GetPartition", "BatchGetPartition"],
        ],
        // The status route reads the database's creation time (`GetDatabase`) to tell a record of a replaced database (add-on
        // switched off and on) from a current one; the asset and database schema routes read `GetTable`.
        [fns.assetDataCatalogService, ["GetTable", "GetDatabase"]],
        [
            fns.assetDataCatalogReconcileSweep,
            [
                "GetDatabase",
                "GetTables",
                "GetPartitions",
                "DeleteTable",
                "BatchDeletePartition",
                "DeletePartition",
            ],
        ],
    ];
    for (const [fn, actions] of glueGrants) {
        grantAssetDataCatalogGlue(fn, config, props.glueDatabaseName, actions);
    }
    grantAssetSyncGlue(fns.assetDataCatalogAssetSync, props.glueDatabaseName);

    // Athena, on the add-on's workgroup only, and the results bucket.
    fns.dataCatalogQueryService.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: [
                "athena:StartQueryExecution",
                "athena:GetQueryExecution",
                "athena:GetQueryResults",
                "athena:GetQueryRuntimeStatistics",
                "athena:StopQueryExecution",
            ],
            resources: [
                stack.formatArn({
                    service: "athena",
                    resource: "workgroup",
                    resourceName: props.workGroupName,
                }),
            ],
        })
    );
    fns.dataCatalogQueryService.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: RESULTS_BUCKET_ACTIONS,
            resources: [props.resultsBucket.bucketArn, props.resultsBucket.arnForObjects("*")],
        })
    );
    if (config.app.addons.useAssetDataCatalog.query.scopedCredentials === "enforce") {
        grantScopedQuerySessions(scope, fns.dataCatalogQueryService, props);
    }

    // DynamoDB, without the tables' key (the key comes through `grantCatalogKms`, conditioned on kms:ViaService).
    // The query-state table holds the records, slots and counters: point reads, writes and deletes of known keys,
    // the reaper's BatchGetItem and the terminal transaction's UpdateItem. No Query, no Scan, no BatchWriteItem,
    // and the table has no index. Exact statements, so no wildcard needs a justification.
    fns.dataCatalogQueryService.addToRolePolicy(
        dynamoStatement(QUERY_FUNCTION_QUERY_TABLE_CALLS, [
            dynamo.assetDataCatalogQueryStorageTable.tableArn,
        ])
    );
    grantCatalogTable(
        fns.dataCatalogQueryService,
        dynamo.assetDataCatalogStateStorageTable.tableArn,
        { indexes: true }
    );
    grantCatalogTable(fns.dataCatalogQueryService, dynamo.assetStorageTable.tableArn, {
        indexes: true,
    });
    // The asset query start route reads the asset's bucket registration (`asset_bucket_details`, before a slot is taken) and the database query start route and the
    // stored-scope re-check of the query status route read the database record (`DatabaseAccessManager.get_accessible_database`).
    // Exact calls on the table ARNs, no index: `asset_bucket_details` queries the buckets table by its key, and
    // `get_accessible_database` gets one database row.
    fns.dataCatalogQueryService.addToRolePolicy(
        dynamoStatement(["dynamodb:Query"], [dynamo.s3AssetBucketsStorageTable.tableArn])
    );
    fns.dataCatalogQueryService.addToRolePolicy(
        dynamoStatement(["dynamodb:GetItem"], [dynamo.databaseStorageTable.tableArn])
    );

    grantCatalogTable(
        fns.assetDataCatalogService,
        dynamo.assetDataCatalogStateStorageTable.tableArn,
        {
            indexes: true,
        }
    );
    fns.assetDataCatalogService.addToRolePolicy(
        dynamoStatement(
            ["dynamodb:UpdateItem"],
            [dynamo.assetDataCatalogStateStorageTable.tableArn]
        )
    );
    grantCatalogTable(fns.assetDataCatalogService, dynamo.assetStorageTable.tableArn, {
        indexes: true,
    });
    // The asset schema route and the reprocess route read the asset's bucket registration (`asset_bucket_details`, and the registrations the nested
    // location lookup of a single-file reprocess reads); the grant covers the table's indexes.
    grantCatalogTable(fns.assetDataCatalogService, dynamo.s3AssetBucketsStorageTable.tableArn, {
        indexes: true,
    });
    // The database schema route reads the database record for its Tier 2 check (`DatabaseAccessManager.get_accessible_database`).
    grantCatalogTable(fns.assetDataCatalogService, dynamo.databaseStorageTable.tableArn, {
        indexes: false,
    });

    // The quarantine state the query scope reads (`dataCatalogAuthzScope.quarantined_among`): one
    // `BatchGetItem` on the page's keys, with no query and no index. The statement is skipped while the block
    // is off, as the environment variable then reads "false" and the scope reads nothing.
    if (config.app.compliance.quarantineBlocksDownload) {
        for (const fn of [fns.dataCatalogQueryService]) {
            fn.addToRolePolicy(
                dynamoStatement(
                    ["dynamodb:BatchGetItem"],
                    [dynamo.complianceAssetStateStorageTable.tableArn]
                )
            );
        }
    }

    grantCatalogTable(
        fns.assetDataCatalogFileSync,
        dynamo.assetDataCatalogStateStorageTable.tableArn,
        { indexes: true, write: true }
    );
    grantCatalogTable(fns.assetDataCatalogFileSync, dynamo.assetStorageTable.tableArn, {
        indexes: true,
    });
    grantCatalogTable(fns.assetDataCatalogFileSync, dynamo.s3AssetBucketsStorageTable.tableArn, {
        indexes: true,
    });

    for (const statement of assetSyncDynamoStatements(storage)) {
        fns.assetDataCatalogAssetSync.addToRolePolicy(statement);
    }
    for (const statement of reconcileSweepDynamoStatements(storage)) {
        fns.assetDataCatalogReconcileSweep.addToRolePolicy(statement);
    }

    // SQS sends, without the queues' key. Consumption is the event source mapping's.
    for (const fn of [
        fns.assetDataCatalogService,
        fns.assetDataCatalogFileSync,
        fns.assetDataCatalogAssetSync,
        fns.assetDataCatalogReconcileSweep,
    ]) {
        grantCatalogQueueSend(fn, props.launcherQueue);
    }
    grantCatalogQueueSend(fns.assetDataCatalogAssetSync, props.assetSyncQueue);
    grantCatalogQueueSend(fns.assetDataCatalogReconcileSweep, props.assetSyncQueue);

    // Cross-calls: asset sync may abort a run, the sweep may read a run's details.
    fns.assetDataCatalogAssetSync.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["lambda:InvokeFunction"],
            resources: [IAMArn(props.executionAbortFunctionName).lambda],
        })
    );
    fns.assetDataCatalogReconcileSweep.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["lambda:InvokeFunction"],
            resources: [IAMArn(props.executionDetailsFunctionName).lambda],
        })
    );
    // The sweep's invoke of itself is a standalone policy attached to the role: a statement in the role's
    // default policy that names the function would make the function and its policy depend on each other,
    // and a policy created with `roles` is an IAM write the pre-created-roles guard forbids.
    const selfInvoke = new iam.Policy(scope, "assetDataCatalogReconcileSweepSelfInvokePolicy", {
        statements: [
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["lambda:InvokeFunction"],
                resources: [fns.assetDataCatalogReconcileSweep.functionArn],
            }),
        ],
    });
    (fns.assetDataCatalogReconcileSweep.role as iam.IRole).attachInlinePolicy(selfInvoke);
}

// ---------------------------------------------------------------------------------------------------------------
// The catalog pipeline's container-image functions
// ---------------------------------------------------------------------------------------------------------------

/** The catalog pipeline's source directory: the zip functions' code and the one container image's build context. */
export const CATALOG_LAMBDA_DIR = path.join(
    __dirname,
    "../../../../../../backendPipelines/system/assetDataCatalog/lambda"
);

/**
 * The ten catalog functions' handlers, by the state each one runs (`vamsExecute` and `OpenPipeline` are not
 * states). The zip handlers run from `CATALOG_LAMBDA_DIR` with the common base layer; the image handlers are the
 * image's `CMD`. The state names are the ASL state names, which `openPipeline.py` registers as log sources.
 */
export const CATALOG_HANDLERS = {
    vamsExecute: "vamsExecuteAssetDataCatalogPipeline.lambda_handler",
    OpenPipeline: "openPipeline.lambda_handler",
    ClaimAndRouteTask: "claimAndRoute.lambda_handler",
    CollectFargateResultTask: "collectFargateResult.lambda_handler",
    WriteReportTask: "writeReport.lambda_handler",
    PipelineEndTask: "pipelineEnd.lambda_handler",
    CatalogGateTask: "catalogGate.lambda_handler",
    ResolveSchemaTask: "resolveSchema.lambda_handler",
    ExtractFileTask: "extractFile.lambda_handler",
    CommitTask: "commitCatalog.lambda_handler",
} as const;

/** What `buildCatalogImageFunction` takes. */
export interface CatalogImageFunctionProps {
    config: Config.Config;
    vpc: ec2.IVpc;
    isolatedSubnets: ec2.ISubnet[];
    /** The image `CMD`, for example `catalogGate.lambda_handler`. */
    handler: string;
    /** The image; by default the local image asset of `CATALOG_LAMBDA_DIR` with `cmd: [handler]`. */
    code?: lambda.DockerImageCode;
    memorySize: number;
    timeout: Duration;
    ephemeralStorage?: Size;
    environment: Record<string, string>;
    recursiveLoop?: lambda.RecursiveLoop;
}

/**
 * One catalog container-image function. Every catalog image function is built from the one image asset in
 * `CATALOG_LAMBDA_DIR` (so they share one image hash), with its own `CMD`, on `linux/amd64`. No `functionName` is
 * set: CloudFormation derives it from the stack name, which carries the deployment name, so the workflow role's
 * `*{config.name}*` invoke grant covers it.
 *
 * Grants, the deployment-key statement and the nag entries stay with the caller (`catalogPipelineFunctions.ts`):
 * the pipeline reads no Parameter Store value, so the function carries no resource-name grant. The function is
 * placed in the isolated subnets only when every Lambda is (`useGlobalVpc.enabled && useForAllLambdas`).
 */
export function buildCatalogImageFunction(
    scope: Construct,
    id: string,
    props: CatalogImageFunctionProps
): lambda.DockerImageFunction {
    const { config } = props;
    const inVpc = config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas;
    const fn = new lambda.DockerImageFunction(scope, id, {
        code:
            props.code ??
            lambda.DockerImageCode.fromImageAsset(CATALOG_LAMBDA_DIR, {
                cmd: [props.handler],
                platform: ecr_assets.Platform.LINUX_AMD64,
            }),
        architecture: lambda.Architecture.X86_64,
        memorySize: props.memorySize,
        timeout: props.timeout,
        ephemeralStorageSize: props.ephemeralStorage,
        vpc: inVpc ? props.vpc : undefined,
        vpcSubnets: inVpc ? { subnets: props.isolatedSubnets } : undefined,
        recursiveLoop: props.recursiveLoop,
        environment: props.environment,
    });
    return fn;
}

// ---------------------------------------------------------------------------------------------------------------
// The prune function
// ---------------------------------------------------------------------------------------------------------------

/**
 * The Glue table actions of the prune function: exactly the calls `prune_handler.py` and `glueRegistration.py` make
 * on the per-asset tables (`GetTable` for the Location and the version to swap against, `UpdateTable` for the swap,
 * `DeleteTable` for the first build of an abandoned run folder). It creates no table and lists none.
 */
export const CATALOG_PRUNE_GLUE_TABLE_ACTIONS = ["GetTable", "UpdateTable", "DeleteTable"];
/**
 * The partition actions, on the shared `file_index` table only: `GetPartition` to compare an abandoned folder with
 * the partition, the batch calls of `swap_file_index_partition` and `delete_partition`, and the actions Glue also
 * authorises for the batch update and delete (`CATALOG_GLUE_DEPENDENT_ACTIONS`).
 */
export const CATALOG_PRUNE_GLUE_PARTITION_ACTIONS = [
    "GetPartition",
    "BatchCreatePartition",
    "BatchUpdatePartition",
    "BatchDeletePartition",
    "UpdatePartition",
    "DeletePartition",
];
/** Every Glue action of the prune role (the pipeline test compares this list with the calls in the code). */
export const CATALOG_PRUNE_GLUE_ACTIONS = [
    ...CATALOG_PRUNE_GLUE_TABLE_ACTIONS,
    ...CATALOG_PRUNE_GLUE_PARTITION_ACTIONS,
];

/**
 * The prune function's catalog-state calls: point reads, the `FILE#`, `TABLE#` and `DROPPED#` queries, conditional
 * updates, and the conditional deletes of a dropped table's `TABLE#` row and of a `DROPPED#` record once its
 * folder is gone.
 */
export const CATALOG_PRUNE_STATE_CALLS = [
    "dynamodb:GetItem",
    "dynamodb:Query",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
];

/** What `buildAssetDataCatalogPruneFunction` takes. */
export interface CatalogPruneFunctionProps {
    storageResources: CatalogStorageResources;
    vpc: ec2.IVpc;
    isolatedSubnets: ec2.ISubnet[];
    kmsKey?: kms.IKey;
    glueDatabaseName: string;
    assetSyncQueue: sqs.IQueue;
    /** The image of one handler; the pipeline's, so the function runs the same build (CodeBuild or local asset). */
    imageCode?: (handler: string) => lambda.DockerImageCode;
}

/** The environment variable the three callers read the prune function's name from. */
export const PRUNE_FUNCTION_NAME_ENV = "ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME";

/**
 * The prune function: the catalog image with `prune_handler.lambda_handler`, 3,008 MB, 900 s. It sets no
 * `recursiveLoop` (it does not continue itself, so detection stays on), takes no Parameter Store grant and queries
 * no asset-table index: the asset row is read by its key and the bucket registration by its hash key.
 *
 * Grants are exact statements. Catalog state: get, query and update. Asset table: `GetItem`. Bucket table: `Query`.
 * Asset buckets: the `catalogWrite` form (reads, lists versions, writes and deletes versions below `.vams-catalog/`).
 * Glue: table calls on `a_*` tables and partition calls on `file_index` only. SQS: `SendMessage` on the asset sync
 * queue. The deployment key only through DynamoDB, S3 and SQS (`kms:ViaService`).
 */
export function buildAssetDataCatalogPruneFunction(
    scope: Construct,
    config: Config.Config,
    props: CatalogPruneFunctionProps
): lambda.DockerImageFunction {
    const dynamo = props.storageResources.dynamo;
    const handler = "prune_handler.lambda_handler";
    const fn = buildCatalogImageFunction(scope, "assetDataCatalogPrune", {
        config,
        vpc: props.vpc,
        isolatedSubnets: props.isolatedSubnets,
        handler,
        code: props.imageCode?.(handler),
        memorySize: 3008,
        timeout: Duration.seconds(900),
        environment: {
            ...dataCatalogConfigEnvironment(config),
            ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME:
                dynamo.assetDataCatalogStateStorageTable.tableName,
            ASSET_STORAGE_TABLE_NAME: dynamo.assetStorageTable.tableName,
            S3_ASSET_BUCKETS_STORAGE_TABLE_NAME: dynamo.s3AssetBucketsStorageTable.tableName,
            ASSET_DATA_CATALOG_GLUE_DATABASE: props.glueDatabaseName,
            ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL: props.assetSyncQueue.queueUrl,
        },
    });

    grantCatalogAccessToAllAssetBuckets(
        fn,
        "catalogWrite",
        config.env.region,
        DATA_CATALOG_CATALOG_WRITE_NAG_REASON
    );
    // No dynamodb:LeadingKeys condition: the state table's partition key is the asset's databaseId:assetId, a value
    // of the invocation and not of the role, so a key list cannot name it. The bound is in the code: every delete is
    // keyed from the invocation's own asset and is conditional (see prune_handler.py).
    fn.addToRolePolicy(
        dynamoStatement(CATALOG_PRUNE_STATE_CALLS, [
            dynamo.assetDataCatalogStateStorageTable.tableArn,
        ])
    );
    fn.addToRolePolicy(dynamoStatement(["dynamodb:GetItem"], [dynamo.assetStorageTable.tableArn]));
    fn.addToRolePolicy(
        dynamoStatement(["dynamodb:Query"], [dynamo.s3AssetBucketsStorageTable.tableArn])
    );
    grantPruneGlue(fn, props.glueDatabaseName);
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["sqs:SendMessage"],
            resources: [props.assetSyncQueue.queueArn],
        })
    );
    grantCatalogKms(fn, props.kmsKey, ["dynamodb", "s3", "sqs"]);
    suppressCdkNagErrorsByGrantReadWrite(fn);
    suppressCdkNagLambda(fn);
    return fn;
}

/**
 * The prune role's Glue statements: table calls on the per-asset tables (`table/<db>/a_*`, the prefix
 * `glue_table_name` gives every name) and partition calls on the shared `file_index` table, so no single statement
 * can both replace a per-asset table and every asset's partitions.
 */
function grantPruneGlue(fn: lambda.Function, databaseName: string): void {
    const stack = Stack.of(fn);
    const arn = (resource: string, resourceName?: string) =>
        stack.formatArn({ service: "glue", resource, resourceName });
    const base = [arn("catalog"), arn("database", databaseName)];
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: CATALOG_PRUNE_GLUE_TABLE_ACTIONS.map((a) => `glue:${a}`),
            resources: [...base, arn("table", `${databaseName}/a_*`)],
        })
    );
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: CATALOG_PRUNE_GLUE_PARTITION_ACTIONS.map((a) => `glue:${a}`),
            resources: [
                ...base,
                arn("table", `${databaseName}/${ASSET_DATA_CATALOG_FILE_INDEX_TABLE}`),
            ],
        })
    );
    addIamNagSuppressions(fn, [
        {
            id: "AwsSolutions-IAM5",
            reason: DATA_CATALOG_GLUE_TABLE_NAG_REASON,
            appliesTo: [
                {
                    regex: `/^Resource::arn:<AWS::Partition>:glue:[^:]+:(?:[^:]+|<AWS::AccountId>):table\\/${databaseName}\\/a_\\*$/g`,
                },
            ],
        },
    ]);
}

/** An exact invoke grant on the prune function, and its name in the caller's environment. */
export function grantPruneInvoke(caller: lambda.Function, prune: lambda.IFunction): void {
    caller.addEnvironment(PRUNE_FUNCTION_NAME_ENV, prune.functionName);
    caller.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["lambda:InvokeFunction"],
            resources: [prune.functionArn],
        })
    );
}
