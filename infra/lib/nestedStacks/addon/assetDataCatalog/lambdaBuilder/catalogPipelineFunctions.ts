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
import {
    addIamNagSuppressions,
    catalogEligibleAssetBucketRecords,
    globalLambdaEnvironmentsAndPermissions,
    grantCatalogAccessToAllAssetBuckets,
    kmsKeyLambdaPermissionAddToResourcePolicy,
    suppressCdkNagErrorsByGrantReadWrite,
    suppressCdkNagLambda,
} from "../../../../helper/security";
import * as s3AssetBuckets from "../../../../helper/s3AssetBuckets";
import {
    ASSET_LOCATION_INDEX,
    storageResources,
} from "../../../storage/storageBuilder-nestedStack";
import {
    CATALOG_HANDLERS,
    CATALOG_LAMBDA_DIR,
    DATA_CATALOG_CATALOG_WRITE_NAG_REASON,
    buildCatalogImageFunction,
    dataCatalogConfigEnvironment,
    dynamoStatement,
    grantAssetDataCatalogGlue,
} from "./assetDataCatalogFunctions";

/** The zip functions' timeout. vamsExecute keeps the Lambda maximum, 900 s. */
const ZIP_TIMEOUT = Duration.seconds(900);
/**
 * openPipeline's timeout. It starts one execution and puts one event, so it ends in seconds. It is kept well below
 * vamsExecute's 900 s (the Lambda maximum), and below the vamsExecute invoke client's 910 s read timeout, so a call
 * that never returns is ended by openPipeline's own timeout while vamsExecute can still report it on the token.
 */
export const OPEN_PIPELINE_TIMEOUT = Duration.seconds(300);

/**
 * The Glue actions of the commit step (spec 3.5 "Catalog pipeline Lambdas": table and partition get, create,
 * update, batch and delete on the add-on database; Task 39 registers tables and swaps `file_index` partitions).
 */
export const CATALOG_COMMIT_GLUE_ACTIONS = [
    "GetDatabase",
    "GetTable",
    "GetTables",
    "CreateTable",
    "UpdateTable",
    "DeleteTable",
    "GetPartition",
    "GetPartitions",
    "BatchCreatePartition",
    "BatchUpdatePartition",
    "BatchDeletePartition",
];

/** The environment every catalog function carries. */
export function catalogPipelineEnvironment(
    config: Config.Config,
    storage: storageResources,
    glueDatabaseName: string
): Record<string, string> {
    const dynamo = storage.dynamo;
    return {
        ...dataCatalogConfigEnvironment(config),
        DATASET_CATALOG_STATE_STORAGE_TABLE_NAME: dynamo.datasetCatalogStateStorageTable.tableName,
        ASSET_STORAGE_TABLE_NAME: dynamo.assetStorageTable.tableName,
        S3_ASSET_BUCKETS_STORAGE_TABLE_NAME: dynamo.s3AssetBucketsStorageTable.tableName,
        WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME: dynamo.workflowExecutionsStorageTableV2.tableName,
        ASSET_DATA_CATALOG_GLUE_DATABASE: glueDatabaseName,
        ASSET_AUXILIARY_BUCKET_NAME: storage.s3.assetAuxiliaryBucket.bucketName,
        // Conditional CopyObject is confirmed in aws only (UA-09); the restricted partitions copy unconditionally.
        DATA_CATALOG_CONDITIONAL_COPY_SUPPORTED: config.env.partition === "aws" ? "true" : "false",
    };
}

/** What every catalog function builder takes. */
export interface CatalogPipelineFunctionProps {
    config: Config.Config;
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    vpc: ec2.IVpc;
    isolatedSubnets: ec2.ISubnet[];
    kmsKey?: kms.IKey;
    environment: Record<string, string>;
}

/**
 * A catalog zip function: the pipeline's `lambda/` directory without the image-only files, the common base layer,
 * and the calls every Lambda builder makes. No `functionName`: CloudFormation derives it from the stack name.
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
    const fn = new lambda.Function(scope, id, {
        code: lambda.Code.fromAsset(CATALOG_LAMBDA_DIR, {
            exclude: [
                "tests",
                "Dockerfile",
                ".dockerignore",
                "catalogEntrypoint.sh",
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
    kmsKeyLambdaPermissionAddToResourcePolicy(fn, props.kmsKey);
    globalLambdaEnvironmentsAndPermissions(fn, config);
    suppressCdkNagErrorsByGrantReadWrite(scope);
    suppressCdkNagLambda(fn);
    return fn;
}

/**
 * The task-token callback scope: SendTaskSuccess and SendTaskFailure have no resource type in the Service
 * Authorization Reference, so the narrowest form is this account and Region (`taskTokenFailureGrants.test.ts`).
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
            })
        );
    }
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
    const key = area.record.kmsKeyArn || area.record.registrationKmsKeyArn;
    if (key) {
        fn.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: write ? ["kms:Decrypt", "kms:GenerateDataKey"] : ["kms:Decrypt"],
                resources: [key],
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

/** `actions` on the auxiliary bucket's `pipelines/*` objects (the run's plan files and Map results). */
function grantAuxiliaryPipelines(
    fn: iam.IGrantable & Construct,
    aux: s3.IBucket,
    actions: string[]
) {
    fn.grantPrincipal.addToPrincipalPolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions,
            resources: [aux.arnForObjects("pipelines/*")],
        })
    );
    addIamNagSuppressions(fn, [
        {
            id: "AwsSolutions-IAM5",
            reason: DATA_CATALOG_RUN_IO_NAG_REASON,
            appliesTo: RUN_IO_APPLIES_TO,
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
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["lambda:InvokeFunction"],
            resources: [openPipelineFunction.functionArn],
        })
    );
    fun.addToRolePolicy(taskTokenStatement(fun, ["states:SendTaskFailure"]));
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
    // A failed start is reported on the parent workflow's token.
    fun.addToRolePolicy(taskTokenStatement(fun, ["states:SendTaskFailure"]));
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
    return fun;
}

// ---------------------------------------------------------------------------------------------------------------
// The steps
// ---------------------------------------------------------------------------------------------------------------

/** The image functions' sizes (plan Task 35b Step 3). */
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
    storageResources: storageResources;
    glueDatabaseName: string;
    assetSyncQueueUrl: string;
    grantAssetSyncSend: (fn: lambda.Function) => void;
}

/**
 * Builds the eight state functions and grants each its own statements. The five whose handlers exist (gate,
 * resolveSchema, pipelineEnd here; openPipeline and vamsExecute above) get exactly the calls their code makes;
 * the five whose handlers land with Tasks 37 to 45 (claimAndRoute, extractFile, collectFargateResult, commit,
 * writeReport) get the spec 3.5 "Catalog pipeline Lambdas" row (`catalogWrite`) until then.
 */
export function buildCatalogStepFunctions(
    scope: Construct,
    props: CatalogPipelineFunctionProps,
    grants: CatalogStepGrantProps
): CatalogPipelineFunctions {
    const { config, storageResources: storage } = grants;
    const region = config.env.region;
    const dynamo = storage.dynamo;
    const state = dynamo.datasetCatalogStateStorageTable.tableArn;
    const asset = dynamo.assetStorageTable.tableArn;
    const buckets = dynamo.s3AssetBucketsStorageTable.tableArn;
    const aux = storage.s3.assetAuxiliaryBucket;

    const image = (stateName: keyof typeof IMAGE_SIZES, id: string, extra = {}) =>
        buildCatalogImageFunction(scope, id, {
            config,
            vpc: props.vpc,
            isolatedSubnets: props.isolatedSubnets,
            kmsKey: props.kmsKey,
            handler: CATALOG_HANDLERS[stateName as keyof typeof CATALOG_HANDLERS],
            memorySize: IMAGE_SIZES[stateName].memorySize,
            timeout: IMAGE_SIZES[stateName].timeout,
            ephemeralStorage: IMAGE_SIZES[stateName].ephemeral,
            environment: { ...props.environment, ...extra },
        });
    const zip = (stateName: keyof typeof CATALOG_HANDLERS, id: string) =>
        catalogZipFunction(
            scope,
            id,
            { handler: CATALOG_HANDLERS[stateName], timeout: ZIP_TIMEOUT },
            props
        );

    // CatalogGateTask (catalogGate.py, dataCatalogPreflight.py, catalogTemplate.py, catalogState.py).
    const gate = image("CatalogGateTask", "AssetDataCatalogCatalogGate");
    grantEligibleBuckets(
        gate,
        region,
        ["s3:GetBucketVersioning", "s3:GetEncryptionConfiguration", "s3:ListBucket"],
        ["s3:GetObject"]
    );
    grantRunIo(gate, false); // the template configuration (inputConfigurationS3Location)
    gate.addToRolePolicy(dynamoStatement(["dynamodb:GetItem"], [asset]));
    gate.addToRolePolicy(
        dynamoStatement(["dynamodb:Query"], [`${asset}/index/${ASSET_LOCATION_INDEX}`])
    );
    gate.addToRolePolicy(dynamoStatement(["dynamodb:Query"], [buckets]));
    gate.addToRolePolicy(
        dynamoStatement(["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"], [state])
    );

    // ResolveSchemaTask (resolveSchema.py, catalogResolve.py, catalogState.py).
    const resolve = image("ResolveSchemaTask", "AssetDataCatalogResolveSchema");
    grantEligibleBuckets(
        resolve,
        region,
        ["s3:ListBucket", "s3:ListBucketVersions"],
        ["s3:GetObject", "s3:GetObjectVersion"]
    );
    grantAuxiliaryPipelines(resolve, aux, ["s3:PutObject"]);
    resolve.addToRolePolicy(
        dynamoStatement(["dynamodb:GetItem", "dynamodb:Query", "dynamodb:UpdateItem"], [state])
    );
    resolve.addToRolePolicy(dynamoStatement(["dynamodb:GetItem"], [asset]));

    // The five steps whose handlers land later: the spec 3.5 row.
    const claim = zip("ClaimAndRouteTask", "AssetDataCatalogClaimAndRoute");
    const extract = image("ExtractFileTask", "AssetDataCatalogExtractFile");
    const collect = zip("CollectFargateResultTask", "AssetDataCatalogCollectFargateResult");
    const commit = image("CommitTask", "AssetDataCatalogCommitCatalog", {
        ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL: grants.assetSyncQueueUrl,
    });
    const report = zip("WriteReportTask", "AssetDataCatalogWriteReport");
    for (const fn of [claim, extract, collect, commit, report]) {
        grantCatalogAccessToAllAssetBuckets(
            fn,
            "catalogWrite",
            region,
            DATA_CATALOG_CATALOG_WRITE_NAG_REASON
        );
        fn.addToRolePolicy(dynamoStatement(CATALOG_STATE_READ_WRITE, [state]));
        fn.addToRolePolicy(dynamoStatement(["dynamodb:GetItem"], [asset]));
        fn.addToRolePolicy(dynamoStatement(["dynamodb:Query"], [buckets]));
        grantAuxiliaryPipelines(fn, aux, ["s3:GetObject", "s3:PutObject"]);
    }
    // A claim takeover reads the holder's execution status (spec 7.3).
    claim.addToRolePolicy(
        dynamoStatement(["dynamodb:GetItem"], [dynamo.workflowExecutionsStorageTableV2.tableArn])
    );
    // The report and execution.outputs.json go to the run's results path.
    grantRunIo(report, true);
    grantAssetDataCatalogGlue(commit, config, grants.glueDatabaseName, CATALOG_COMMIT_GLUE_ACTIONS);
    grants.grantAssetSyncSend(commit);

    const end = buildCatalogPipelineEndFunction(scope, props);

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

/** Catalog-state calls of the later steps (claims, file rows, commit lease and the guarded commit). */
export const CATALOG_STATE_READ_WRITE = [
    "dynamodb:GetItem",
    "dynamodb:Query",
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
    "dynamodb:BatchWriteItem",
];
