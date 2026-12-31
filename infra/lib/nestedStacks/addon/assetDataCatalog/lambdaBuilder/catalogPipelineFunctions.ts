/*
 * Asset Data Catalog add-on: the catalog pipeline's functions (six zip, four container image) and their grants.
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { ArnFormat, Duration, Size, Stack } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as s3 from "aws-cdk-lib/aws-s3";
import { Construct } from "constructs";
import * as Config from "../../../../../config/config";
import { LAMBDA_PYTHON_RUNTIME } from "../../../../../config/config";
import { SYSTEM_ASSET_DATA_CATALOG_CATALOG_PIPELINE_ID } from "../../../../../common/addonSystemPipelines";
import {
    addIamNagSuppressions,
    CATALOG_OBJECT_ACL,
    catalogBasePrefix,
    catalogEligibleAssetBucketRecords,
    grantCatalogAccessToAllAssetBuckets,
    tagRuntimeBucketAccess,
    tagRuntimeBucketAddonAccess,
    suppressCdkNagErrorsByGrantReadWrite,
    suppressCdkNagLambda,
} from "../../../../helper/security";
import * as s3AssetBuckets from "../../../../helper/s3AssetBuckets";
import { CATALOG_RUNTIME_TAG_KEY } from "../catalogRuntimeBucketAccess";
import { CATALOG_FOLDER_NAME } from "../../../../../common/addonSystemFolders";
import {
    ASSET_LOCATION_INDEX,
    storageResources,
} from "../../../storage/storageBuilder-nestedStack";
import { CatalogStorageResources } from "../assetDataCatalogTables";
import {
    CATALOG_HANDLERS,
    CATALOG_LAMBDA_DIR,
    DATA_CATALOG_CATALOG_WRITE_NAG_REASON,
    DATA_CATALOG_GLUE_TABLE_NAG_REASON,
    buildCatalogImageFunction,
    dataCatalogConfigEnvironment,
    dynamoStatement,
    grantCatalogKms,
} from "./assetDataCatalogFunctions";

export type { CatalogKmsService } from "./assetDataCatalogFunctions";
export { grantCatalogKms } from "./assetDataCatalogFunctions";

/** The zip functions' Lambda timeout. vamsExecute keeps the Lambda maximum, 900 s. */
const ZIP_TIMEOUT = Duration.seconds(900);
/**
 * openPipeline's timeout. It starts one execution and puts one event, so it ends in seconds. It is kept well below
 * vamsExecute's 900 s (the Lambda maximum), and below the vamsExecute invoke client's 910 s read timeout, so a call
 * that never returns is ended by openPipeline's own timeout while vamsExecute can still report it on the token.
 */
export const OPEN_PIPELINE_TIMEOUT = Duration.seconds(300);
/** The Map child's two bookkeeping steps (claim, collect): DynamoDB and small S3 reads, seconds each. */
export const CATALOG_CHILD_STEP_TIMEOUT = Duration.seconds(60);

/** Each state's own `TimeoutSeconds` is its function's timeout plus this margin (invoke and cold start). */
export const STATE_TIMEOUT_MARGIN_SECONDS = 30;

/**
 * The Glue actions of the commit step: exactly the calls `glueRegistration.py` makes (it registers tables and
 * swaps `file_index` partitions), on the add-on database and its tables only. Each action and its resource types
 * come from the AWS Service Reference for Glue.
 */
export const CATALOG_COMMIT_GLUE_TABLE_ACTIONS = [
    // glueRegistration.py: register_table, swap_table_location, delete_table, on the per-asset
    // tables only (`table/<db>/a_*`).
    "GetTable",
    "CreateTable",
    "UpdateTable",
    "DeleteTable",
];
export const CATALOG_COMMIT_GLUE_PARTITION_ACTIONS = [
    // swap_file_index_partition, delete_partition (the superseded path), on `file_index` only.
    "BatchCreatePartition",
    "BatchUpdatePartition",
    "BatchDeletePartition",
    // Actions Glue also authorises for the batch calls, which the Service Reference does not list
    // (CATALOG_GLUE_DEPENDENT_ACTIONS).
    "UpdatePartition",
    "DeletePartition",
];

/**
 * The actions Glue authorises besides the one a call is named for. `BatchUpdatePartition` also needs
 * `glue:UpdatePartition`: proven on a live deployment (a live test: clone roles with the commit policy were denied
 * `glue:UpdatePartition` on the catalog; the same role with it succeeded). `BatchDeletePartition` is granted
 * `glue:DeletePartition` by the same rule (not yet proven live: the smoke only met a missing partition, which answers
 * EntityNotFound before the check). `BatchCreatePartition` needed nothing more live. The pipeline test
 * `test_sysdata_catalog_glue_grants.py` holds the same map and fails when a Glue call lacks a grant.
 */
export const CATALOG_GLUE_DEPENDENT_ACTIONS: Record<string, string[]> = {
    BatchUpdatePartition: ["UpdatePartition"],
    BatchDeletePartition: ["DeletePartition"],
};
export const CATALOG_COMMIT_GLUE_ACTIONS = [
    ...CATALOG_COMMIT_GLUE_TABLE_ACTIONS,
    ...CATALOG_COMMIT_GLUE_PARTITION_ACTIONS,
];

/** The environment every catalog function and the Fargate extractor carry. */
export function catalogPipelineEnvironment(
    config: Config.Config,
    storage: CatalogStorageResources,
    glueDatabaseName: string,
    runItems: { lambda: number; fargate: number }
): Record<string, string> {
    const dynamo = storage.dynamo;
    return {
        ...dataCatalogConfigEnvironment(config),
        ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME:
            dynamo.assetDataCatalogStateStorageTable.tableName,
        ASSET_STORAGE_TABLE_NAME: dynamo.assetStorageTable.tableName,
        S3_ASSET_BUCKETS_STORAGE_TABLE_NAME: dynamo.s3AssetBucketsStorageTable.tableName,
        WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME: dynamo.workflowExecutionsStorageTableV2.tableName,
        ASSET_DATA_CATALOG_GLUE_DATABASE: glueDatabaseName,
        ASSET_AUXILIARY_BUCKET_NAME: storage.s3.assetAuxiliaryBucket.bucketName,
        // The most Lambda- and Fargate-routed Map items one run plans (resolveSchema); the ItemReader caps at their sum.
        DATA_CATALOG_RUN_ITEMS_MAX: String(runItems.lambda),
        DATA_CATALOG_RUN_FARGATE_ITEMS_MAX: String(runItems.fargate),
        // Conditional CopyObject is confirmed in aws only (UA-09); the restricted partitions copy unconditionally.
        DATA_CATALOG_CONDITIONAL_COPY_SUPPORTED: config.env.partition === "aws" ? "true" : "false",
    };
}

/** What every catalog function builder takes. */
export interface CatalogPipelineFunctionProps {
    config: Config.Config;
    storageResources: CatalogStorageResources;
    lambdaCommonBaseLayer: LayerVersion;
    vpc: ec2.IVpc;
    isolatedSubnets: ec2.ISubnet[];
    kmsKey?: kms.IKey;
    environment: Record<string, string>;
    /** The image code of one handler: the local image asset, or the CodeBuild-built ECR image. */
    imageCode?: (handler: string) => lambda.DockerImageCode;
}

/**
 * A catalog zip function: the pipeline's `lambda/` directory without the image-only files and the common base
 * layer. No `functionName`: CloudFormation derives it from the stack name. The pipeline's code reads no Parameter
 * Store value and no core handler setting, so the functions carry neither the resource-name grants nor the core
 * handler environment (`globalLambdaEnvironmentsAndPermissions`). Its nag entries are written by
 * `finishCatalogFunction` once every grant exists.
 */
function catalogZipFunction(
    scope: Construct,
    id: string,
    spec: { handler: string; timeout: Duration },
    props: CatalogPipelineFunctionProps
): lambda.Function {
    const { handler, timeout } = spec;
    const { config } = props;
    const inVpc = config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas;
    return new lambda.Function(scope, id, {
        code: lambda.Code.fromAsset(CATALOG_LAMBDA_DIR, {
            exclude: [
                "tests",
                "Dockerfile",
                ".dockerignore",
                "catalogEntrypoint.sh",
                "buildspec.yml",
                "requirements.txt",
                "pyproject.toml",
                "uv.lock",
                "__pycache__",
            ],
        }),
        handler,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [props.lambdaCommonBaseLayer],
        timeout,
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? props.vpc : undefined,
        vpcSubnets: inVpc ? { subnets: props.isolatedSubnets } : undefined,
        environment: props.environment,
    });
}

/** The nag entries every Lambda builder writes, after the function's grants exist. */
export function finishCatalogFunction(fn: lambda.Function): void {
    suppressCdkNagErrorsByGrantReadWrite(fn);
    suppressCdkNagLambda(fn);
}

/**
 * The task-token callback scope: SendTaskSuccess and SendTaskFailure have no resource type in the Service
 * Authorization Reference, so the narrowest form is this account and Region (`taskTokenFailureGrants.test.ts`).
 * One form for both actions and all three callers; the first live failure callback (2026-12-12) was made by
 * pipelineEnd with it.
 */
function taskTokenStatement(fn: lambda.Function, actions: string[]): iam.PolicyStatement {
    return new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions,
        resources: [
            Stack.of(fn).formatArn({
                service: "states",
                resource: "*",
                arnFormat: ArnFormat.NO_RESOURCE_NAME,
            }),
        ],
    });
}

/**
 * The run-I/O area of the default asset bucket (`{baseAssetsPrefix}pipelines/*`): each workflow execution's
 * manifest, template configuration and results. Throws when no default bucket is registered.
 */
export function catalogRunIoArea(): { record: s3AssetBuckets.S3AssetBucketRecord; key: string } {
    const record = s3AssetBuckets.getS3AssetBucketRecords().find((r) => r.isDefault);
    if (!record) {
        throw new Error(
            "The catalog pipeline needs the default asset bucket, and none is registered."
        );
    }
    const prefix = (record.prefix || "").replace(/^\/+/, "");
    const base = prefix === "" ? "" : prefix.endsWith("/") ? prefix : prefix + "/";
    return { record, key: `${base}pipelines/*` };
}

/** Reason for the run-I/O and auxiliary `pipelines/*` object wildcards. */
export const DATA_CATALOG_RUN_IO_NAG_REASON =
    "Each workflow execution's manifest, configuration, plan files and results live under per-execution keys below pipelines/, named at run time.";

const RUN_IO_APPLIES_TO = [{ regex: "/^Resource::.*\\/pipelines\\/\\*$/g" }];

/** The keys of the eligible asset buckets the deployment holds (`kmsKeyArn || registrationKmsKeyArn`). */
function eligibleBucketKeyArns(region: string): string[] {
    return Array.from(
        new Set(
            catalogEligibleAssetBucketRecords(region)
                .map((record) => record.kmsKeyArn || record.registrationKmsKeyArn)
                .filter((arn): arn is string => !!arn)
        )
    );
}

/**
 * Exact S3 statements on every eligible asset bucket: `bucketActions` on the bucket ARNs, `objectActions` on their
 * objects, and `kms:Decrypt` on each key the deployment holds for them (a read of a KMS object needs it).
 */
function grantEligibleBuckets(
    fn: lambda.Function,
    region: string,
    bucketActions: string[],
    objectActions: string[]
): void {
    const records = catalogEligibleAssetBucketRecords(region);
    if (records.length === 0) return;
    // The run-time bucket read tag (#1735): this role reads asset files, as the catalog grant helper's roles do.
    tagRuntimeBucketAccess(fn.role, "read");
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: bucketActions,
            resources: records.map((record) => record.bucket.bucketArn),
        })
    );
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: objectActions,
            resources: records.map((record) => record.bucket.arnForObjects("*")),
        })
    );
    const keys = eligibleBucketKeyArns(region);
    if (keys.length > 0) {
        fn.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["kms:Decrypt"],
                resources: keys,
                conditions: { StringLike: { "kms:ViaService": "s3.*" } },
            })
        );
    }
}

/**
 * The stamped `.vams-catalog/schema.json` write of ResolveSchemaTask (7.4): `s3:PutObject` and
 * `s3:PutObjectAcl` (the write sets `bucket-owner-full-control`) on `*\/.vams-catalog/schema.json` of every eligible
 * bucket, nothing else, and `kms:GenerateDataKey` through S3 on each key the deployment holds for them (a put of a
 * KMS object needs it; `kms:Decrypt` is already granted for the reads).
 */
function grantSchemaFileWrite(fn: lambda.Function, region: string): void {
    const records = catalogEligibleAssetBucketRecords(region);
    if (records.length === 0) return;
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["s3:PutObject", "s3:PutObjectAcl"],
            resources: records.map((record) =>
                record.bucket.arnForObjects(
                    `${catalogBasePrefix(record.prefix)}${CATALOG_SCHEMA_OBJECT_PATTERN}`
                )
            ),
            conditions: { StringEquals: { "s3:x-amz-acl": CATALOG_OBJECT_ACL } },
        })
    );
    addIamNagSuppressions(fn, [
        {
            id: "AwsSolutions-IAM5",
            reason: "The schema step writes the stamped .vams-catalog/schema.json of the asset it catalogs. An asset's root is any folder of an asset bucket, so the object ARN names every asset's .vams-catalog/schema.json and no other key.",
            // The registration's base prefix (literal: no `*` or `?`, so a wildcard prefix stays a finding) may sit
            // between the bucket and the asset-root wildcard, as in security.ts's catalog-folder grants.
            appliesTo: CATALOG_SCHEMA_NAG_APPLIES_TO,
        },
    ]);
    const keys = eligibleBucketKeyArns(region);
    if (keys.length > 0) {
        fn.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["kms:GenerateDataKey"],
                resources: keys,
                conditions: { StringLike: { "kms:ViaService": "s3.*" } },
            })
        );
    }
}

/** The object pattern of every asset's `.vams-catalog/schema.json`. */
export const CATALOG_SCHEMA_OBJECT_PATTERN = `*/${CATALOG_FOLDER_NAME}/schema.json`;

/**
 * The IAM5 findings the schema-file grant may carry: `<bucket>/[base prefix/]*\/.vams-catalog/schema.json`, for a bucket
 * token or a literal ARN. The prefix is one or more literal segments; a `*` or `?` anywhere but the asset-root
 * position stays a finding.
 */
export const CATALOG_SCHEMA_NAG_APPLIES_TO = [
    {
        regex: "/^Resource::<(?:[^<>/\\*?]+)?Bucket(?:[^<>/\\*?]+)?\\.Arn>/(?:[^\\*?]+/)?\\*/\\.vams-catalog/schema\\.json$/g",
    },
    {
        regex: "/^Resource::arn:[a-z-]+:s3:::[^/\\*?]+/(?:[^\\*?]+/)?\\*/\\.vams-catalog/schema\\.json$/g",
    },
];

/** Whether the default bucket is one of the eligible buckets (its objects are then already readable). */
function runIoBucketIsEligible(region: string): boolean {
    const area = catalogRunIoArea();
    return catalogEligibleAssetBucketRecords(region).includes(area.record);
}

/** `s3:GetObject` (and with `write`, `s3:PutObject`) on the run-I/O area of the default asset bucket. */
function grantRunIo(fn: lambda.Function, write: boolean): void {
    const area = catalogRunIoArea();
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: write ? ["s3:GetObject", "s3:PutObject"] : ["s3:GetObject"],
            resources: [area.record.bucket.arnForObjects(area.key)],
        })
    );
    // An external default bucket's own key; the VAMS bucket's key is the deployment key (grantCatalogKms, s3).
    if (area.record.kmsKeyArn) {
        fn.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: write ? ["kms:Decrypt", "kms:GenerateDataKey"] : ["kms:Decrypt"],
                resources: [area.record.kmsKeyArn],
                conditions: { StringLike: { "kms:ViaService": "s3.*" } },
            })
        );
    }
    addIamNagSuppressions(fn, [
        {
            id: "AwsSolutions-IAM5",
            reason: DATA_CATALOG_RUN_IO_NAG_REASON,
            appliesTo: RUN_IO_APPLIES_TO,
        },
    ]);
}

/**
 * The objects of every catalog run in the auxiliary bucket: `pipelines/{pipelineId}/{executionId}/` (the
 * workflow builder's per-pipeline, per-execution prefix). A run's own execution id is not known to IAM, so the
 * narrowest static scope is the catalog pipeline's prefix plus the object's name inside the run.
 */
export const CATALOG_AUX_RUN_PREFIX = `pipelines/${SYSTEM_ASSET_DATA_CATALOG_CATALOG_PIPELINE_ID}/*/`;
/** Every catalog run object in the auxiliary bucket is under this prefix. */
export const CATALOG_AUX_PIPELINE_PREFIX = `pipelines/${SYSTEM_ASSET_DATA_CATALOG_CATALOG_PIPELINE_ID}/`;
/** What the Map child steps and the Fargate job touch under a run prefix. */
export const CATALOG_AUX_OBJECTS = {
    planningDocument: "catalog-plan/schema.json",
    fargateItem: "catalog-fargate/*/item.json",
    fargateResult: "catalog-fargate/*/result.json",
};

/**
 * `actions` on named objects of the catalog runs (`CATALOG_AUX_RUN_PREFIX` + each of `names`): the roles that
 * parse untrusted files read or write only these, never the plan, the Map results or another pipeline's prefix.
 */
export function grantAuxiliaryRunObjects(
    grantee: iam.IGrantable & Construct,
    aux: s3.IBucket,
    actions: string[],
    names: string[]
): void {
    grantee.grantPrincipal.addToPrincipalPolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions,
            resources: names.map((name) => aux.arnForObjects(CATALOG_AUX_RUN_PREFIX + name)),
        })
    );
    addIamNagSuppressions(grantee, [
        {
            id: "AwsSolutions-IAM5",
            reason: "A catalog run's own objects in the auxiliary bucket: the execution id is a path segment IAM cannot name in advance.",
            appliesTo: [
                {
                    regex: "/^Resource::.*\\/pipelines\\/system-asset-data-catalog\\/\\*\\/catalog-(plan|fargate)\\/.*$/g",
                },
            ],
        },
    ]);
}

/** `actions` on the auxiliary bucket's `pipelines/*` objects (the run's plan files and Map results). */
export function grantAuxiliaryPipelines(
    grantee: iam.IGrantable & Construct,
    aux: s3.IBucket,
    actions: string[]
): void {
    // The catalog runs' own prefix only, not every pipeline's.
    grantee.grantPrincipal.addToPrincipalPolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions,
            resources: [aux.arnForObjects(CATALOG_AUX_PIPELINE_PREFIX + "*")],
        })
    );
    addIamNagSuppressions(grantee, [
        {
            id: "AwsSolutions-IAM5",
            reason: DATA_CATALOG_RUN_IO_NAG_REASON,
            appliesTo: [
                { regex: "/^Resource::.*\\/pipelines\\/system-asset-data-catalog\\/\\*$/g" },
            ],
        },
    ]);
}

// ---------------------------------------------------------------------------------------------------------------
// The three functions that report on the parent workflow's task token
// ---------------------------------------------------------------------------------------------------------------

/**
 * vamsExecute: reads the run manifest from the run-I/O area, invokes openPipeline, and reports every failure before
 * the sub-state machine starts with `SendTaskFailure`.
 */
export function buildCatalogVamsExecuteFunction(
    scope: Construct,
    props: CatalogPipelineFunctionProps,
    openPipelineFunction: lambda.IFunction
): lambda.Function {
    const fun = catalogZipFunction(
        scope,
        "AssetDataCatalogVamsExecute",
        { handler: "vamsExecuteAssetDataCatalogPipeline.lambda_handler", timeout: ZIP_TIMEOUT },
        {
            ...props,
            environment: {
                ...props.environment,
                OPEN_PIPELINE_FUNCTION_NAME: openPipelineFunction.functionName,
            },
        }
    );
    grantRunIo(fun, false);
    grantCatalogKms(fun, props.kmsKey, ["s3"]);
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["lambda:InvokeFunction"],
            resources: [openPipelineFunction.functionArn],
        })
    );
    fun.addToRolePolicy(taskTokenStatement(fun, ["states:SendTaskFailure"]));
    finishCatalogFunction(fun);
    return fun;
}

/** What openPipeline registers: the machine, its log group, and with the Fargate arm the job's log source. */
export interface CatalogOpenPipelineProps {
    stateMachineArn: string;
    stateMachineLogGroupName: string;
    stateMachineLogGroupArn: string;
    orchestrationBusName: string;
    /** `{stateName: functionName}` as JSON. */
    functionNames: string;
    batch?: {
        jobDefinitionName: string;
        logGroupName: string;
        logGroupArn: string;
    };
}

/** openPipeline: starts the catalog state machine and registers the run and its log sources. */
export function buildCatalogOpenPipelineFunction(
    scope: Construct,
    props: CatalogPipelineFunctionProps,
    registration: CatalogOpenPipelineProps
): lambda.Function {
    const fun = catalogZipFunction(
        scope,
        "AssetDataCatalogOpenPipeline",
        { handler: "openPipeline.lambda_handler", timeout: OPEN_PIPELINE_TIMEOUT },
        {
            ...props,
            environment: {
                ...props.environment,
                CATALOG_STATE_MACHINE_ARN: registration.stateMachineArn,
                ORCHESTRATION_BUS_NAME: registration.orchestrationBusName,
                STATE_MACHINE_LOG_GROUP_NAME: registration.stateMachineLogGroupName,
                STATE_MACHINE_LOG_GROUP_ARN: registration.stateMachineLogGroupArn,
                CATALOG_FUNCTION_NAMES: registration.functionNames,
                ...(registration.batch
                    ? {
                          BATCH_JOB_DEFINITION_NAME: registration.batch.jobDefinitionName,
                          BATCH_JOB_LOG_GROUP_NAME: registration.batch.logGroupName,
                          BATCH_JOB_LOG_GROUP_ARN: registration.batch.logGroupArn,
                      }
                    : {}),
            },
        }
    );
    // The orchestration bus is encrypted with the deployment key (commercial partition, key on).
    grantCatalogKms(fun, props.kmsKey, ["events"]);
    // A failed start is reported on the parent workflow's token; the same form as pipelineEnd's.
    fun.addToRolePolicy(taskTokenStatement(fun, ["states:SendTaskFailure"]));
    finishCatalogFunction(fun);
    return fun;
}

/** pipelineEnd: the only state that reports on the parent workflow's task token. */
export function buildCatalogPipelineEndFunction(
    scope: Construct,
    props: CatalogPipelineFunctionProps
): lambda.Function {
    const fun = catalogZipFunction(
        scope,
        "AssetDataCatalogPipelineEnd",
        { handler: "pipelineEnd.lambda_handler", timeout: ZIP_TIMEOUT },
        props
    );
    fun.addToRolePolicy(
        taskTokenStatement(fun, ["states:SendTaskSuccess", "states:SendTaskFailure"])
    );
    // catalogClaims.release_run_claims on $.error (a Query of the asset's CLAIM# records and a conditional DeleteItem
    // of each one the run holds), and catalogState.stamp_open_run_ended on every
    // end (a GetItem of the ASSET record and one conditional UpdateItem).
    fun.addToRolePolicy(
        dynamoStatement(
            ["dynamodb:Query", "dynamodb:DeleteItem", "dynamodb:GetItem", "dynamodb:UpdateItem"],
            [props.storageResources.dynamo.assetDataCatalogStateStorageTable.tableArn]
        )
    );
    grantCatalogKms(fun, props.kmsKey, ["dynamodb"]);
    finishCatalogFunction(fun);
    return fun;
}

// ---------------------------------------------------------------------------------------------------------------
// The steps
// ---------------------------------------------------------------------------------------------------------------

/** The image functions' sizes (the task-token grants Step 3). */
const IMAGE_SIZES: Record<string, { memorySize: number; timeout: Duration; ephemeral?: Size }> = {
    CatalogGateTask: { memorySize: 2048, timeout: Duration.seconds(300) },
    ResolveSchemaTask: {
        memorySize: 4096,
        timeout: Duration.seconds(900),
        ephemeral: Size.mebibytes(10240),
    },
    ExtractFileTask: {
        memorySize: 4096,
        timeout: Duration.seconds(900),
        ephemeral: Size.mebibytes(10240),
    },
    CommitTask: {
        memorySize: 4096,
        timeout: Duration.seconds(900),
        ephemeral: Size.mebibytes(10240),
    },
};

/** The ten functions, keyed by the state they run (`vamsExecute` and `OpenPipeline` are not states). */
export interface CatalogPipelineFunctions {
    CatalogGateTask: lambda.Function;
    ResolveSchemaTask: lambda.Function;
    ClaimAndRouteTask: lambda.Function;
    ExtractFileTask: lambda.Function;
    CollectFargateResultTask: lambda.Function;
    CommitTask: lambda.Function;
    WriteReportTask: lambda.Function;
    PipelineEndTask: lambda.Function;
}

/** What the step grants need besides the functions. */
export interface CatalogStepGrantProps {
    config: Config.Config;
    storageResources: CatalogStorageResources;
    glueDatabaseName: string;
    assetSyncQueueUrl: string;
    grantAssetSyncSend: (fn: lambda.Function) => void;
}

/**
 * Builds the eight state functions and grants each its own statements. The handlers that exist (gate,
 * resolveSchema, pipelineEnd here; openPipeline and vamsExecute above) get exactly the calls their code makes.
 * Of the five whose handlers land with the extractor to 45, only the two that write catalog parts reach the asset
 * buckets: extractFile stages parts (`catalogStage`: read, list versions, put, no version delete) and the commit
 * prunes superseded parts (`catalogWrite`, the only role with `s3:DeleteObjectVersion`). claimAndRoute,
 * collectFargateResult and writeReport get no asset-bucket grant until their handlers need one.
 */
export function buildCatalogStepFunctions(
    scope: Construct,
    props: CatalogPipelineFunctionProps,
    grants: CatalogStepGrantProps
): CatalogPipelineFunctions {
    const { config, storageResources: storage } = grants;
    const region = config.env.region;
    const dynamo = storage.dynamo;
    const state = dynamo.assetDataCatalogStateStorageTable.tableArn;
    const asset = dynamo.assetStorageTable.tableArn;
    const buckets = dynamo.s3AssetBucketsStorageTable.tableArn;
    const aux = storage.s3.assetAuxiliaryBucket;

    const image = (stateName: keyof typeof IMAGE_SIZES, id: string, extra = {}) => {
        const handler = CATALOG_HANDLERS[stateName as keyof typeof CATALOG_HANDLERS];
        return buildCatalogImageFunction(scope, id, {
            config,
            vpc: props.vpc,
            isolatedSubnets: props.isolatedSubnets,
            handler,
            code: props.imageCode?.(handler),
            memorySize: IMAGE_SIZES[stateName].memorySize,
            timeout: IMAGE_SIZES[stateName].timeout,
            ephemeralStorage: IMAGE_SIZES[stateName].ephemeral,
            environment: { ...props.environment, ...extra },
        });
    };
    const zip = (stateName: keyof typeof CATALOG_HANDLERS, id: string, timeout = ZIP_TIMEOUT) =>
        catalogZipFunction(scope, id, { handler: CATALOG_HANDLERS[stateName], timeout }, props);

    // CatalogGateTask (catalogGate.py, dataCatalogPreflight.py, catalogTemplate.py, catalogState.py).
    const gate = image("CatalogGateTask", "AssetDataCatalogCatalogGate");
    // The gate reads a bucket's versioning and default encryption; on a run-time bucket the generated policy
    // lets the `gate` tier do so (#3315). It writes nothing.
    tagRuntimeBucketAddonAccess(gate.role, CATALOG_RUNTIME_TAG_KEY, "gate");
    grantEligibleBuckets(
        gate,
        region,
        ["s3:GetBucketVersioning", "s3:GetEncryptionConfiguration", "s3:ListBucket"],
        ["s3:GetObject"]
    );
    // The template configuration (inputConfigurationS3Location) is in the run-I/O area of the default bucket,
    // already readable when that bucket is eligible.
    if (!runIoBucketIsEligible(region)) grantRunIo(gate, false);
    gate.addToRolePolicy(dynamoStatement(["dynamodb:GetItem"], [asset]));
    gate.addToRolePolicy(
        dynamoStatement(["dynamodb:Query"], [`${asset}/index/${ASSET_LOCATION_INDEX}`])
    );
    gate.addToRolePolicy(dynamoStatement(["dynamodb:Query"], [buckets]));
    gate.addToRolePolicy(
        dynamoStatement(["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"], [state])
    );
    grantCatalogKms(gate, props.kmsKey, ["dynamodb", "s3"]);

    // ResolveSchemaTask (resolveSchema.py, catalogResolve.py, catalogState.py).
    const resolve = image("ResolveSchemaTask", "AssetDataCatalogResolveSchema");
    // Writes `.vams-catalog/schema.json` only; on a run-time bucket the `schema` tier of the generated policy (#3315).
    tagRuntimeBucketAddonAccess(resolve.role, CATALOG_RUNTIME_TAG_KEY, "schema");
    grantEligibleBuckets(
        resolve,
        region,
        ["s3:ListBucket", "s3:ListBucketVersions"],
        ["s3:GetObject", "s3:GetObjectVersion"]
    );
    grantAuxiliaryPipelines(resolve, aux, ["s3:PutObject"]);
    grantSchemaFileWrite(resolve, region);
    resolve.addToRolePolicy(
        dynamoStatement(["dynamodb:GetItem", "dynamodb:Query", "dynamodb:UpdateItem"], [state])
    );
    resolve.addToRolePolicy(dynamoStatement(["dynamodb:GetItem"], [asset]));
    grantCatalogKms(resolve, props.kmsKey, ["dynamodb", "s3"]);

    // The five steps whose handlers land later.
    const claim = zip(
        "ClaimAndRouteTask",
        "AssetDataCatalogClaimAndRoute",
        CATALOG_CHILD_STEP_TIMEOUT
    );
    const extract = image("ExtractFileTask", "AssetDataCatalogExtractFile");
    const collect = zip(
        "CollectFargateResultTask",
        "AssetDataCatalogCollectFargateResult",
        CATALOG_CHILD_STEP_TIMEOUT
    );
    const commit = image("CommitTask", "AssetDataCatalogCommitCatalog", {
        ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL: grants.assetSyncQueueUrl,
    });
    const report = zip("WriteReportTask", "AssetDataCatalogWriteReport");
    grantCatalogAccessToAllAssetBuckets(
        extract,
        "catalogStage",
        region,
        DATA_CATALOG_CATALOG_WRITE_NAG_REASON
    );
    grantCatalogAccessToAllAssetBuckets(
        commit,
        "catalogWrite",
        region,
        DATA_CATALOG_CATALOG_WRITE_NAG_REASON
    );
    // The commit (commitCatalog.py, guardedCommit.py, catalogCommit.py, catalogClaims.py, commitLease.py): every
    // catalog-state call (BatchWriteItem from the row writes' batch writer), and the run's objects under
    // pipelines/: the plan, the Map results (listed, so ListBucket on that prefix), the intent and the write list.
    commit.addToRolePolicy(dynamoStatement(CATALOG_STATE_READ_WRITE, [state]));
    grantAuxiliaryPipelines(commit, aux, ["s3:GetObject", "s3:PutObject"]);
    commit.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["s3:ListBucket"],
            resources: [aux.bucketArn],
            conditions: { StringLike: { "s3:prefix": [CATALOG_AUX_RUN_PREFIX + "*"] } },
        })
    );
    // The report (writeReport.py): reads the commit's write list and skips and the plan's listing skips under
    // pipelines/, and records a failure code on the ASSET record (one conditional UpdateItem).
    report.addToRolePolicy(dynamoStatement(["dynamodb:UpdateItem"], [state]));
    grantAuxiliaryPipelines(report, aux, ["s3:GetObject"]);
    // claimAndRoute (catalogClaims.take_claim): the conditional claim put and the holder reads, and the Fargate
    // item object. No Query, UpdateItem or delete: releasing a run's claims is pipelineEnd's and the sweep's.
    // dynamodb:LeadingKeys cannot narrow it further: the partition key is the asset's databaseId:assetId, a
    // value of the run, not of the role.
    claim.addToRolePolicy(dynamoStatement(["dynamodb:GetItem", "dynamodb:PutItem"], [state]));
    claim.addToRolePolicy(
        dynamoStatement(["dynamodb:GetItem"], [dynamo.workflowExecutionsStorageTableV2.tableArn])
    );
    grantAuxiliaryRunObjects(claim, aux, ["s3:PutObject"], [CATALOG_AUX_OBJECTS.fargateItem]);
    // extractFile and collectFargateResult parse untrusted bytes: no DynamoDB at all, and only the objects
    // they read (the planning document; the Fargate result). Their results travel in the Map payload.
    grantAuxiliaryRunObjects(
        extract,
        aux,
        ["s3:GetObject"],
        [CATALOG_AUX_OBJECTS.planningDocument]
    );
    grantAuxiliaryRunObjects(collect, aux, ["s3:GetObject"], [CATALOG_AUX_OBJECTS.fargateResult]);
    // The report and execution.outputs.json go to the run's results path.
    grantRunIo(report, true);
    grantCommitGlue(commit, grants.glueDatabaseName);
    grants.grantAssetSyncSend(commit);
    for (const fn of [claim, report]) {
        grantCatalogKms(fn, props.kmsKey, ["dynamodb", "s3"]);
    }
    for (const fn of [extract, collect]) {
        grantCatalogKms(fn, props.kmsKey, ["s3"]);
    }
    grantCatalogKms(commit, props.kmsKey, ["dynamodb", "s3", "sqs"]);

    const end = buildCatalogPipelineEndFunction(scope, props);
    for (const fn of [gate, resolve, claim, extract, collect, commit, report]) {
        finishCatalogFunction(fn);
    }

    return {
        CatalogGateTask: gate,
        ResolveSchemaTask: resolve,
        ClaimAndRouteTask: claim,
        ExtractFileTask: extract,
        CollectFargateResultTask: collect,
        CommitTask: commit,
        WriteReportTask: report,
        PipelineEndTask: end,
    };
}

/**
 * The commit's Glue statements: table get, create, update and delete only on the per-asset tables
 * (`table/<db>/a_*`, the prefix `glueRegistration.glue_table_name` gives every name), and the partition calls only on
 * the shared `file_index` table, so no single statement can both replace a per-asset table and every asset's
 * partitions. Both name the add-on's catalog and database (the resource types the Service Reference lists).
 */
function grantCommitGlue(fn: lambda.Function, databaseName: string): void {
    const stack = Stack.of(fn);
    const arn = (resource: string, resourceName?: string) =>
        stack.formatArn({ service: "glue", resource, resourceName });
    const base = [arn("catalog"), arn("database", databaseName)];
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: CATALOG_COMMIT_GLUE_TABLE_ACTIONS.map((a) => `glue:${a}`),
            resources: [...base, arn("table", `${databaseName}/a_*`)],
        })
    );
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: CATALOG_COMMIT_GLUE_PARTITION_ACTIONS.map((a) => `glue:${a}`),
            resources: [...base, arn("table", `${databaseName}/${FILE_INDEX_TABLE_NAME}`)],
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

/** The shared file-index table's name (equal to `catalogLayout.FILE_INDEX_TABLE`). */
const FILE_INDEX_TABLE_NAME = "file_index";

/** Catalog-state calls of the later steps (claims, file rows, commit lease and the guarded commit). */
export const CATALOG_STATE_READ_WRITE = [
    "dynamodb:GetItem",
    "dynamodb:Query",
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
    "dynamodb:BatchWriteItem",
];
