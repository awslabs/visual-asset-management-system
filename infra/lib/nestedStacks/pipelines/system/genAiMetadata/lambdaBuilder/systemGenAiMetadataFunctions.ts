/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as path from "path";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";
import * as events from "aws-cdk-lib/aws-events";
import * as logs from "aws-cdk-lib/aws-logs";
import * as iam from "aws-cdk-lib/aws-iam";
import * as ecr_assets from "aws-cdk-lib/aws-ecr-assets";
import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import { NagSuppressions } from "cdk-nag";
import { Duration } from "aws-cdk-lib";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { LAMBDA_PYTHON_RUNTIME } from "../../../../../../config/config";
import * as Config from "../../../../../../config/config";
import * as kms from "aws-cdk-lib/aws-kms";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    suppressCdkNagLambda,
    suppressCdkNagErrorsByGrantReadWrite,
    grantReadWritePermissionsToAllAssetBuckets,
    grantReadPermissionsToAllAssetBuckets,
} from "../../../../../helper/security";
import * as ServiceHelper from "../../../../../helper/service-helper";
import { Service } from "../../../../../helper/service-helper";
import { vendedBatchJobLogGroupEnvironment } from "../../../../../helper/batchJobLogGroup";
import { SystemGenAiGuardrailReference } from "../constructs/systemGenAiGuardrail-construct";

/** The zip handlers of the pipeline: one module per state-machine task plus the two entry Lambdas. */
const LAMBDA_DIR = path.join(
    __dirname,
    "../../../../../../../backendPipelines/system/genAiMetadata/lambda"
);
/** The Blender and media Lambda images. */
const CONTAINERS_DIR = path.join(
    __dirname,
    "../../../../../../../backendPipelines/system/genAiMetadata/containers"
);
/** The 3D thumbnail container directory, whose Dockerfile.lambda builds the render3d Lambda image. */
const RENDER3D_IMAGE_DIR = path.join(
    __dirname,
    "../../../../../../../backendPipelines/preview/3dThumbnail/container"
);

// The rendering images load whole 3D scenes and point clouds into memory and write frames to disk.
const RENDER_IMAGE_MEMORY_MB = 10240;
const RENDER_IMAGE_TIMEOUT = Duration.seconds(900);
const RENDER_IMAGE_EPHEMERAL_STORAGE = cdk.Size.mebibytes(10240);
// The media image decodes single video frames, documents and audio headers.
const MEDIA_IMAGE_MEMORY_MB = 3008;
const MEDIA_IMAGE_TIMEOUT = Duration.seconds(600);
const MEDIA_IMAGE_EPHEMERAL_STORAGE = cdk.Size.mebibytes(4096);
// One segment of a file per invocation: a few frames or one text chunk, one Bedrock call each.
const SEGMENT_ANALYZE_TIMEOUT = Duration.seconds(300);

/**
 * The leading prefix of a Bedrock system-defined cross-Region inference-profile id. The prefixes and
 * the partitions each is offered in are one table in config.ts (`BEDROCK_INFERENCE_PROFILE_PREFIXES`),
 * which getConfig() validates every model id against, so a prefix the grant recognises is a prefix
 * the configuration accepts. Anchored: only a leading prefix counts.
 */
export const BEDROCK_INFERENCE_PROFILE_PREFIX = Config.BEDROCK_INFERENCE_PROFILE_PREFIX;

/** True when the model id names a system-defined cross-Region inference profile rather than a model. */
export function isBedrockInferenceProfileId(modelId: string): boolean {
    return BEDROCK_INFERENCE_PROFILE_PREFIX.test(modelId);
}

/**
 * The foundation-model id underneath a cross-Region inference-profile prefix, which is what the
 * `foundation-model/` ARNs in a Bedrock grant name. Only the leading prefix is removed.
 */
export function bedrockFoundationModelId(modelId: string): string {
    return modelId.replace(BEDROCK_INFERENCE_PROFILE_PREFIX, "");
}

/**
 * The one `bedrock:InvokeModel` statement for a configured model id, shared by every VAMS Lambda that
 * calls Bedrock (the pipeline's analysis and embedding functions and the search API's query embedder).
 *
 * A plain model id is invoked in the deployment Region, so the statement names that Region's
 * `foundation-model` ARN and the Region-less form. A system-defined cross-Region inference profile
 * (a `BEDROCK_INFERENCE_PROFILE_PREFIX` id such as `global.` or `us-gov.`) is a resource of this
 * account whose id IS the configured model id, so the profile ARN is exact. The profile routes each request to the underlying
 * model in one of its destination Regions and Bedrock authorises the call against THAT Region's
 * `foundation-model` ARN, so the model is granted in every Region of the partition (`bedrock:*::`);
 * the destination set is chosen by Bedrock per request and changes over time, so no narrower list is
 * correct. No function streams a response, so `InvokeModelWithResponseStream` is never granted.
 */
export function bedrockInvokeModelStatement(
    config: Config.Config,
    modelId: string
): iam.PolicyStatement {
    const partition = ServiceHelper.Partition();
    const model = bedrockFoundationModelId(modelId);
    const resources = isBedrockInferenceProfileId(modelId)
        ? [
              Service("BEDROCK").ARN("inference-profile", modelId),
              `arn:${partition}:bedrock:*::foundation-model/${model}`,
          ]
        : [
              `arn:${partition}:bedrock:${config.env.region}::foundation-model/${model}`,
              `arn:${partition}:bedrock:::foundation-model/${model}`,
          ];
    return new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: ["bedrock:InvokeModel"],
        resources: resources,
    });
}

/**
 * Grants `bedrock:InvokeModel` on each configured model id (one statement per id) and, when any of them
 * is a cross-Region inference profile, records the one IAM5 justification the geographic
 * `foundation-model` grant needs. Called after the function's other grants so the role's default policy
 * exists for the suppression to attach to.
 */
export function grantBedrockInvokeModel(
    fun: lambda.Function,
    config: Config.Config,
    modelIds: string[]
): void {
    for (const modelId of modelIds) {
        fun.addToRolePolicy(bedrockInvokeModelStatement(config, modelId));
    }
    if (modelIds.some(isBedrockInferenceProfileId)) {
        NagSuppressions.addResourceSuppressions(
            fun,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason:
                        "The model is invoked through a system-defined cross-Region inference profile, " +
                        "which routes each request to the foundation model in one of the profile's " +
                        "destination Regions; Bedrock authorises the call against the foundation-model " +
                        "ARN of the Region it chose, so the grant names the one model in every Region " +
                        "of this partition (Region wildcard, exact model id). The inference-profile ARN " +
                        "beside it is exact: the profile id is the configured model id.",
                    appliesTo: [
                        { regex: "/^Resource::arn:.*:bedrock:\\*::foundation-model/.*$/g" },
                    ],
                },
            ],
            true
        );
    }
}

/**
 * The models the whole-file analysis step calls: the analysis model and, when one is configured and
 * differs, the text model that answers the text-only requests. Empty with the GenAI layer off, which
 * makes no Converse call.
 */
export function analysisStepModelIds(config: Config.Config): string[] {
    const pipeline = config.app.pipelines.useSystemGenAiMetadata;
    if (!pipeline.useGenAiAnalysis) return [];
    const ids = [pipeline.bedrockModels.analysisModelId, pipeline.bedrockModels.textModelId ?? ""];
    return ids.filter((id, index) => id.trim() !== "" && ids.indexOf(id) === index);
}

/**
 * The analysis handlers' model settings: the text model (empty: the analysis model answers the
 * text-only requests), the output token limit, the temperature, and whether the analysis model takes
 * images. A null temperature leaves BEDROCK_TEMPERATURE unset, and the handler then sends none.
 */
export function analysisSettingsEnvironment(config: Config.Config): Record<string, string> {
    const pipeline = config.app.pipelines.useSystemGenAiMetadata;
    return {
        BEDROCK_TEXT_MODEL_ID: pipeline.useGenAiAnalysis
            ? (pipeline.bedrockModels.textModelId ?? "").trim()
            : "",
        ...inferenceSettingsEnvironment(config),
        ...imageSupportEnvironment(config),
    };
}

/**
 * The generative calls' inference settings: the output token limit and the temperature. A null
 * temperature leaves BEDROCK_TEMPERATURE unset, and the handler then sends none.
 */
function inferenceSettingsEnvironment(config: Config.Config): Record<string, string> {
    const inference = config.app.pipelines.useSystemGenAiMetadata.bedrockModels.inference;
    return {
        BEDROCK_MAX_TOKENS: String(inference.maxTokens),
        ...(inference.temperature === null
            ? {}
            : { BEDROCK_TEMPERATURE: String(inference.temperature) }),
    };
}

/** Whether the analysis model takes images; false routes the run to attributes and text only. */
function imageSupportEnvironment(config: Config.Config): Record<string, string> {
    return {
        ANALYSIS_MODEL_SUPPORTS_IMAGES: config.app.pipelines.useSystemGenAiMetadata.bedrockModels
            .analysisModelSupportsImages
            ? "true"
            : "false",
    };
}

/** Every function of the pipeline sits in the isolated pipeline subnets only when every Lambda does. */
function lambdasInVpc(config: Config.Config): boolean {
    return config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas;
}

/**
 * The guardrail pair the analysis and embedding handlers read (`bedrockGuardrail.py`: both variables or
 * neither). Two empty strings when the pipeline runs without a guardrail, so the handler logs its
 * unconfigured warning rather than failing on an absent variable.
 */
export function guardrailEnvironment(
    guardrail: SystemGenAiGuardrailReference | undefined
): Record<string, string> {
    return {
        BEDROCK_GUARDRAIL_IDENTIFIER: guardrail?.identifier ?? "",
        BEDROCK_GUARDRAIL_VERSION: guardrail?.version ?? "",
    };
}

/**
 * `bedrock:ApplyGuardrail` on the exact guardrail ARN the function names — on its Converse calls, or on the
 * standalone ApplyGuardrail calls that screen the text it embeds; nothing without one.
 */
export function grantApplyGuardrail(
    fun: lambda.Function,
    guardrail: SystemGenAiGuardrailReference | undefined
): void {
    if (!guardrail) return;
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["bedrock:ApplyGuardrail"],
            resources: [guardrail.arn],
        })
    );
}

export function vpcPlacement(
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    securityGroups: ec2.ISecurityGroup[]
): Pick<lambda.FunctionOptions, "vpc" | "vpcSubnets" | "securityGroups"> {
    return lambdasInVpc(config)
        ? { vpc: vpc, vpcSubnets: { subnets: subnets }, securityGroups: securityGroups }
        : {};
}

export function buildVamsExecuteSystemGenAiMetadataFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    assetAuxiliaryBucket: s3.IBucket,
    openPipelineLambdaFunction: lambda.IFunction,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    pipelineSecurityGroups: ec2.ISecurityGroup[],
    kmsKey?: kms.IKey
): lambda.Function {
    const name = "vamsExecuteSystemGenAiMetadataPipeline";
    const fun = new lambda.Function(scope, "VamsExecuteSystemGenAiMetadataPipeline", {
        code: lambda.Code.fromAsset(LAMBDA_DIR),
        handler: `${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        ...vpcPlacement(config, vpc, subnets, pipelineSecurityGroups),
        environment: {
            OPEN_PIPELINE_FUNCTION_NAME: openPipelineLambdaFunction.functionName,
            // Whether the pipeline's functions run in the isolated subnets. Only then is an input
            // outside the deployment Region and the Regions below rejected at launch; outside the VPC
            // the functions read a bucket in any Region.
            PIPELINE_LAMBDAS_IN_VPC: lambdasInVpc(config) ? "true" : "false",
            // The Regions the isolated-subnet compute reaches Amazon S3 in through a cross-Region
            // interface endpoint.
            CROSS_REGION_S3_ENDPOINT_REGIONS: Config.crossRegionS3EndpointRegions(config).join(","),
        },
    });

    grantReadPermissionsToAllAssetBuckets(fun);
    assetAuxiliaryBucket.grantRead(fun);
    openPipelineLambdaFunction.grantInvoke(fun);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagErrorsByGrantReadWrite(scope);

    // The workflow task waits on a callback token, so a failure in this lambda is reported back to
    // Step Functions instead of leaving the task pending until its timeout.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["states:SendTaskSuccess", "states:SendTaskFailure"],
            resources: [
                `arn:${ServiceHelper.Partition()}:states:${config.env.region}:${
                    config.env.account
                }:*`,
            ],
        })
    );

    suppressCdkNagLambda(fun);
    return fun;
}

/**
 * The Fargate render job definition whose container log stream prefix openPipeline registers, and
 * the VAMS-owned group that job definition writes its container output to. Absent when the
 * `useFargateRenderer` sub-flag is off: the pipeline then has no Batch state to register a source for.
 */
export interface OpenPipelineBatchLogProps {
    jobDefinitionName: string;
    logGroup: logs.ILogGroup;
}

export function buildOpenPipelineFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    assetAuxiliaryBucket: s3.IBucket,
    pipelineStateMachine: sfn.StateMachine,
    allowedPipelineInputExtensions: string,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    pipelineSecurityGroups: ec2.ISecurityGroup[],
    orchestrationBus: events.IEventBus,
    stateMachineLogGroup: logs.ILogGroup,
    batchLogs: OpenPipelineBatchLogProps | undefined,
    analysisFunctions: Record<string, lambda.IFunction>,
    kmsKey?: kms.IKey
): lambda.Function {
    const name = "openPipeline";
    const fun = new lambda.Function(scope, "SystemGenAiMetadataOpenPipeline", {
        code: lambda.Code.fromAsset(LAMBDA_DIR),
        handler: `${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        ...vpcPlacement(config, vpc, subnets, pipelineSecurityGroups),
        environment: {
            STATE_MACHINE_ARN: pipelineStateMachine.stateMachineArn,
            ALLOWED_INPUT_FILEEXTENSIONS: allowedPipelineInputExtensions,
            ORCHESTRATION_BUS_NAME: orchestrationBus.eventBusName,
            STATE_MACHINE_LOG_GROUP_NAME: stateMachineLogGroup.logGroupName,
            STATE_MACHINE_LOG_GROUP_ARN: stateMachineLogGroup.logGroupArn,
            // The Fargate render job's vended container log group + its job definition name,
            // registered as the FargateRenderJob state's log source (streams are
            // `<jobDefinitionName>/default/<task-id>`). Left unset without the renderer, and the
            // producer then registers no container source.
            ...(batchLogs
                ? {
                      ...vendedBatchJobLogGroupEnvironment(batchLogs.logGroup),
                      BATCH_JOB_DEFINITION_NAME: batchLogs.jobDefinitionName,
                  }
                : {}),
            // The function each Lambda state runs, keyed by the state's name; openPipeline registers
            // their /aws/lambda/<name> groups as this run's log sources (openPipeline.py
            // LAMBDA_STATE_NAMES). Names only: the ARNs are derived from the state machine's group.
            ANALYSIS_FUNCTION_NAMES: cdk.Stack.of(scope).toJsonString(
                Object.fromEntries(
                    Object.entries(analysisFunctions).map(([state, fn]) => [state, fn.functionName])
                )
            ),
        },
    });

    grantReadPermissionsToAllAssetBuckets(fun);
    assetAuxiliaryBucket.grantRead(fun);
    pipelineStateMachine.grantStartExecution(fun);
    orchestrationBus.grantPutEventsTo(fun);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagErrorsByGrantReadWrite(scope);

    // A rejected input (extension gate, missing token) is reported on the callback token here.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["states:SendTaskSuccess", "states:SendTaskFailure"],
            resources: [
                `arn:${ServiceHelper.Partition()}:states:${config.env.region}:${
                    config.env.account
                }:*`,
            ],
        })
    );

    suppressCdkNagLambda(fun);
    return fun;
}

export function buildConstructPipelineFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    assetAuxiliaryBucket: s3.IBucket,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    pipelineSecurityGroups: ec2.ISecurityGroup[],
    kmsKey?: kms.IKey
): lambda.Function {
    const name = "constructPipeline";
    const pipeline = config.app.pipelines.useSystemGenAiMetadata;
    const fun = new lambda.Function(scope, "SystemGenAiMetadataConstructPipeline", {
        code: lambda.Code.fromAsset(LAMBDA_DIR),
        handler: `${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        ...vpcPlacement(config, vpc, subnets, pipelineSecurityGroups),
        environment: {
            VECTOR_SEARCH_ENABLED: config.app.vectorSearch.enabled ? "true" : "false",
            GENAI_ANALYSIS_ENABLED: pipeline.useGenAiAnalysis ? "true" : "false",
            USE_FARGATE_RENDERER: pipeline.useFargateRenderer ? "true" : "false",
            // The Regions the Fargate renderer, in the isolated subnets, reaches Amazon S3 in through a
            // cross-Region endpoint; an over-limit file in another Region is not sent to it.
            CROSS_REGION_S3_ENDPOINT_REGIONS: Config.crossRegionS3EndpointRegions(config).join(","),
            MAX_INPUT_FILE_SIZE_MB: String(pipeline.lambdaLimits.maxInputFileSizeMb),
            MAX_POINT_CLOUD_POINTS: String(pipeline.lambdaLimits.maxPointCloudPoints),
            // Where the render images of a run are decided: none for a text-only analysis model.
            ...imageSupportEnvironment(config),
        },
    });

    grantReadWritePermissionsToAllAssetBuckets(fun, "read");
    assetAuxiliaryBucket.grantReadWrite(fun);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagErrorsByGrantReadWrite(scope);

    suppressCdkNagLambda(fun);
    return fun;
}

export function buildGenerateMetadataFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    assetAuxiliaryBucket: s3.IBucket,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    pipelineSecurityGroups: ec2.ISecurityGroup[],
    guardrail: SystemGenAiGuardrailReference | undefined,
    kmsKey?: kms.IKey
): lambda.Function {
    const name = "generateMetadata";
    const pipeline = config.app.pipelines.useSystemGenAiMetadata;
    const analysisModelId = pipeline.useGenAiAnalysis ? pipeline.bedrockModels.analysisModelId : "";
    const modelIds = analysisStepModelIds(config);

    const fun = new lambda.Function(scope, "SystemGenAiMetadataGenerateMetadata", {
        code: lambda.Code.fromAsset(LAMBDA_DIR),
        handler: `${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        ...vpcPlacement(config, vpc, subnets, pipelineSecurityGroups),
        environment: {
            BEDROCK_ANALYSIS_MODEL_ID: analysisModelId,
            GENAI_ANALYSIS_ENABLED: pipeline.useGenAiAnalysis ? "true" : "false",
            ...analysisSettingsEnvironment(config),
            ...guardrailEnvironment(guardrail),
        },
    });

    grantReadWritePermissionsToAllAssetBuckets(fun, "read");
    assetAuxiliaryBucket.grantReadWrite(fun);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagErrorsByGrantReadWrite(scope);

    // The analysis model and the text model when one is configured, each a plain id or a cross-Region
    // inference profile, and the one guardrail their prompts are sent with. An attributes-only pipeline
    // (useGenAiAnalysis false) makes no Converse call, so it holds neither grant.
    if (modelIds.length > 0) {
        grantBedrockInvokeModel(fun, config, modelIds);
        grantApplyGuardrail(fun, guardrail);
    }

    suppressCdkNagLambda(fun);
    return fun;
}

export function buildGenerateEmbeddingFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    assetAuxiliaryBucket: s3.IBucket,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    pipelineSecurityGroups: ec2.ISecurityGroup[],
    orchestrationBus: events.IEventBus,
    guardrail: SystemGenAiGuardrailReference | undefined,
    kmsKey?: kms.IKey
): lambda.Function {
    const name = "generateEmbedding";
    const models = config.app.pipelines.useSystemGenAiMetadata.bedrockModels;
    const embeddingModelId = models.embeddingModelId;

    const fun = new lambda.Function(scope, "SystemGenAiMetadataGenerateEmbedding", {
        code: lambda.Code.fromAsset(LAMBDA_DIR),
        handler: `${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        ...vpcPlacement(config, vpc, subnets, pipelineSecurityGroups),
        environment: {
            EMBEDDING_MODEL_ID: embeddingModelId,
            EMBEDDING_DIMENSIONS: String(models.embeddingDimensions),
            ORCHESTRATION_BUS_NAME: orchestrationBus.eventBusName,
            ...guardrailEnvironment(guardrail),
        },
    });

    // Reads the analysis step's .metadata.json from the run's output prefix and appends the
    // content-chunk count row to it, so the asset buckets are read-write like generateMetadata's.
    grantReadWritePermissionsToAllAssetBuckets(fun, "read");
    assetAuxiliaryBucket.grantReadWrite(fun);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagErrorsByGrantReadWrite(scope);

    // The state machine reaches GenerateEmbeddingTask only when vector search is on (VectorSearchChoice
    // reads VECTOR_SEARCH_ENABLED through constructPipeline), so the calls the step makes are granted on
    // that path alone: the embedding model (a plain id or a cross-Region inference profile), the one
    // guardrail the composed text and the content chunks are screened with (ApplyGuardrail) before the
    // model receives them, and the vector.embedding.ready event it publishes.
    if (config.app.vectorSearch.enabled) {
        if (embeddingModelId.trim() !== "") {
            grantBedrockInvokeModel(fun, config, [embeddingModelId]);
        }
        grantApplyGuardrail(fun, guardrail);
        orchestrationBus.grantPutEventsTo(fun);
    }

    suppressCdkNagLambda(fun);
    return fun;
}

export function buildPipelineEndFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    assetAuxiliaryBucket: s3.IBucket,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    pipelineSecurityGroups: ec2.ISecurityGroup[],
    kmsKey?: kms.IKey
): lambda.Function {
    const name = "pipelineEnd";
    const fun = new lambda.Function(scope, "SystemGenAiMetadataPipelineEnd", {
        code: lambda.Code.fromAsset(LAMBDA_DIR),
        handler: `${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        ...vpcPlacement(config, vpc, subnets, pipelineSecurityGroups),
        environment: {},
    });

    grantReadPermissionsToAllAssetBuckets(fun);
    assetAuxiliaryBucket.grantRead(fun);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagErrorsByGrantReadWrite(scope);

    // The only state that reports on the parent workflow's callback token.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["states:SendTaskSuccess", "states:SendTaskFailure"],
            resources: [
                `arn:${ServiceHelper.Partition()}:states:${config.env.region}:${
                    config.env.account
                }:*`,
            ],
        })
    );

    suppressCdkNagLambda(fun);
    return fun;
}

/** Common grants of the three branch-task images: asset buckets, the auxiliary bucket and the key. */
function grantImageFunction(
    scope: Construct,
    fun: lambda.DockerImageFunction,
    assetAuxiliaryBucket: s3.IBucket,
    config: Config.Config,
    kmsKey?: kms.IKey
): void {
    grantReadWritePermissionsToAllAssetBuckets(fun, "read");
    assetAuxiliaryBucket.grantReadWrite(fun);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagErrorsByGrantReadWrite(scope);
    suppressCdkNagLambda(fun);
}

export function buildBlenderRenderFunction(
    scope: Construct,
    assetAuxiliaryBucket: s3.IBucket,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    pipelineSecurityGroups: ec2.ISecurityGroup[],
    kmsKey?: kms.IKey
): lambda.DockerImageFunction {
    const fun = new lambda.DockerImageFunction(scope, "SystemGenAiMetadataBlenderRender", {
        code: lambda.DockerImageCode.fromImageAsset(path.join(CONTAINERS_DIR, "blender"), {
            file: "Dockerfile",
            platform: ecr_assets.Platform.LINUX_AMD64,
        }),
        architecture: lambda.Architecture.X86_64,
        timeout: RENDER_IMAGE_TIMEOUT,
        memorySize: RENDER_IMAGE_MEMORY_MB,
        ephemeralStorageSize: RENDER_IMAGE_EPHEMERAL_STORAGE,
        ...vpcPlacement(config, vpc, subnets, pipelineSecurityGroups),
    });
    grantImageFunction(scope, fun, assetAuxiliaryBucket, config, kmsKey);
    return fun;
}

export function buildRender3dFunction(
    scope: Construct,
    assetAuxiliaryBucket: s3.IBucket,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    pipelineSecurityGroups: ec2.ISecurityGroup[],
    kmsKey?: kms.IKey
): lambda.DockerImageFunction {
    const fun = new lambda.DockerImageFunction(scope, "SystemGenAiMetadataRender3d", {
        code: lambda.DockerImageCode.fromImageAsset(RENDER3D_IMAGE_DIR, {
            file: "Dockerfile.lambda",
            platform: ecr_assets.Platform.LINUX_AMD64,
        }),
        architecture: lambda.Architecture.X86_64,
        timeout: RENDER_IMAGE_TIMEOUT,
        memorySize: RENDER_IMAGE_MEMORY_MB,
        ephemeralStorageSize: RENDER_IMAGE_EPHEMERAL_STORAGE,
        ...vpcPlacement(config, vpc, subnets, pipelineSecurityGroups),
    });
    grantImageFunction(scope, fun, assetAuxiliaryBucket, config, kmsKey);
    return fun;
}

export function buildMediaExtractFunction(
    scope: Construct,
    assetAuxiliaryBucket: s3.IBucket,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    pipelineSecurityGroups: ec2.ISecurityGroup[],
    kmsKey?: kms.IKey
): lambda.DockerImageFunction {
    const fun = new lambda.DockerImageFunction(scope, "SystemGenAiMetadataMediaExtract", {
        code: lambda.DockerImageCode.fromImageAsset(path.join(CONTAINERS_DIR, "media"), {
            file: "Dockerfile",
            platform: ecr_assets.Platform.LINUX_AMD64,
        }),
        architecture: lambda.Architecture.X86_64,
        timeout: MEDIA_IMAGE_TIMEOUT,
        memorySize: MEDIA_IMAGE_MEMORY_MB,
        ephemeralStorageSize: MEDIA_IMAGE_EPHEMERAL_STORAGE,
        ...vpcPlacement(config, vpc, subnets, pipelineSecurityGroups),
    });
    grantImageFunction(scope, fun, assetAuxiliaryBucket, config, kmsKey);
    return fun;
}

/**
 * The media image's second function: the child of the video-segment Distributed Map. One invocation
 * analyses one time window (or one text chunk) of a file with the analysis model, embeds the result
 * with the embedding model, writes the segment's embedding document and publishes its event.
 */
export function buildSegmentAnalyzeFunction(
    scope: Construct,
    assetAuxiliaryBucket: s3.IBucket,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    pipelineSecurityGroups: ec2.ISecurityGroup[],
    orchestrationBus: events.IEventBus,
    guardrail: SystemGenAiGuardrailReference | undefined,
    kmsKey?: kms.IKey
): lambda.DockerImageFunction {
    const pipeline = config.app.pipelines.useSystemGenAiMetadata;
    const analysisModelId = pipeline.useGenAiAnalysis ? pipeline.bedrockModels.analysisModelId : "";
    const embeddingModelId = pipeline.bedrockModels.embeddingModelId;

    const fun = new lambda.DockerImageFunction(scope, "SystemGenAiMetadataSegmentAnalyze", {
        code: lambda.DockerImageCode.fromImageAsset(path.join(CONTAINERS_DIR, "media"), {
            file: "Dockerfile",
            platform: ecr_assets.Platform.LINUX_AMD64,
            cmd: ["segment_handler.lambda_handler"],
        }),
        architecture: lambda.Architecture.X86_64,
        timeout: SEGMENT_ANALYZE_TIMEOUT,
        memorySize: MEDIA_IMAGE_MEMORY_MB,
        // The whole file is downloaded when a ranged read of it is not possible.
        ephemeralStorageSize: MEDIA_IMAGE_EPHEMERAL_STORAGE,
        ...vpcPlacement(config, vpc, subnets, pipelineSecurityGroups),
        environment: {
            BEDROCK_ANALYSIS_MODEL_ID: analysisModelId,
            EMBEDDING_MODEL_ID: embeddingModelId,
            EMBEDDING_DIMENSIONS: String(pipeline.bedrockModels.embeddingDimensions),
            ORCHESTRATION_BUS_NAME: orchestrationBus.eventBusName,
            // The same inference settings as the whole-file analysis. Every window request carries
            // frames, so the text model is never called; with a text-only analysis model the media
            // branch writes no window plan and the Map does not run.
            ...inferenceSettingsEnvironment(config),
            ...guardrailEnvironment(guardrail),
        },
    });

    // Reads the file from its asset bucket and writes the segment's result there; the embedding
    // document and the frames it decodes go to the auxiliary bucket.
    grantImageFunction(scope, fun, assetAuxiliaryBucket, config, kmsKey);

    // The Map runs only after a SUCCEEDED whole-file embedding, so only when vector search is on, and a
    // window is described by the analysis model from its frames before it is embedded, so only with the
    // GenAI layer on. The models, the guardrail the per-segment prompts and embedding texts are screened
    // with, and the segment event are granted on that path alone; with vector search off, nothing.
    if (config.app.vectorSearch.enabled) {
        const segmentModels: string[] = [];
        if (analysisModelId.trim() !== "") {
            segmentModels.push(analysisModelId);
        }
        if (embeddingModelId.trim() !== "") {
            segmentModels.push(embeddingModelId);
        }
        grantBedrockInvokeModel(fun, config, segmentModels);
        if (segmentModels.length > 0) {
            grantApplyGuardrail(fun, guardrail);
        }
        orchestrationBus.grantPutEventsTo(fun);
    }
    return fun;
}
