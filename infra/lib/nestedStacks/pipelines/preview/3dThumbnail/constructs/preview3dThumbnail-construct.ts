/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */
import { storageResources } from "../../../../storage/storageBuilder-nestedStack";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as logs from "aws-cdk-lib/aws-logs";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";
import * as tasks from "aws-cdk-lib/aws-stepfunctions-tasks";
import * as iam from "aws-cdk-lib/aws-iam";
import * as path from "path";
import * as cdk from "aws-cdk-lib";
import { Duration, Stack, NestedStack } from "aws-cdk-lib";
import { Construct } from "constructs";
import {
    buildConstructPipelineFunction,
    buildOpenPipelineFunction,
    buildVamsExecutePreview3dThumbnailPipelineFunction,
    buildPipelineEndFunction,
} from "../lambdaBuilder/preview3dThumbnailFunctions";
import { BatchFargatePipelineConstruct } from "../../../constructs/batch-fargate-pipeline";
import {
    StateTimeoutBatchSubmitJob,
    grantBatchStateTimeoutCleanup,
} from "../../../constructs/stateTimeoutBatchSubmitJob";
import { NagSuppressions } from "cdk-nag";
import { CfnOutput } from "aws-cdk-lib";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as ServiceHelper from "../../../../../helper/service-helper";
import * as s3AssetBuckets from "../../../../../helper/s3AssetBuckets";
import { Service } from "../../../../../helper/service-helper";
import * as Config from "../../../../../../config/config";
import {
    NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
    generateUniqueNameHash,
    addRoleDefaultPolicySuppressionsByPath,
} from "../../../../../helper/security";
import { kmsKeyPolicyStatementGenerator } from "../../../../../helper/security";
import {
    grantExternalAssetBucketKmsKeys,
    tagRuntimeBucketAccess,
} from "../../../../../helper/security";
import { VamsSchemaRegistration } from "../../../constructs/vamsSchemaRegistration-construct";
import {
    pipelineJobTags,
    suppressBatchJobTaggingNag,
    VAMS_PIPELINE_TAG_VALUES,
} from "../../../constructs/pipelineJobTags";
import { stateMachineLogs } from "../../../../../helper/stateMachineLogging";

export interface Preview3dThumbnailConstructProps extends cdk.StackProps {
    config: Config.Config;
    storageResources: storageResources;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    lambdaCommonBaseLayer: LayerVersion;
    importGlobalPipelineWorkflowV2FunctionName: string;
}

/**
 * Attempt bounds of the two compute-tier Batch jobs, the Batch states' own bound and the state
 * machine that encloses them. A tier's attempt clock starts when the job leaves the queue; the Batch
 * state's bound counts the queue wait too, and its States.Timeout reaches pipelineEnd through the
 * Catch. The state machine leaves 15 minutes past the Batch state for ConstructPipelineTask and
 * PipelineEndTask (5-minute Lambdas each), and ends 15 minutes inside the registered pipeline's
 * 14,400-second `taskTimeout` (vamsSchema/pipeline.json), which starts before the execution does.
 */
export const PREVIEW_3D_THUMBNAIL_STANDARD_TIER_TIMEOUT = Duration.hours(1);
export const PREVIEW_3D_THUMBNAIL_LARGE_TIER_TIMEOUT = Duration.hours(3);
export const PREVIEW_3D_THUMBNAIL_STATE_MACHINE_TIMEOUT = Duration.minutes(225);
export const PREVIEW_3D_THUMBNAIL_BATCH_STATE_TIMEOUT = Duration.minutes(210);

/**
 * Media previews: the image and video extensions the "Media Preview Thumbnail" workflow accepts, the
 * images the web shows as their own preview, and the size limit of a preview file. Each is a literal
 * the container's drift tests read (backendPipelines/preview/3dThumbnail/container/tests): the first
 * must equal the media vamsSchema filters and the container's handlers, the second the backend's
 * ALLOWED_PREVIEW_FILE_EXTENSIONS (less .svg) and the web's previewFileFormats, and the limit the
 * backend's PREVIEW_FILE_SIZE_LIMIT_BYTES and the web's constant. TGA and TIFF are never self-previewable.
 */
export const PREVIEW_MEDIA_INPUT_FILE_EXTENSIONS =
    ".png,.jpg,.jpeg,.gif,.webp,.bmp,.tga,.tif,.tiff,.mp4,.m4v,.mov,.mkv,.webm,.avi,.wmv,.mpg,.mpeg,.mts,.m2ts";
export const PREVIEW_SELF_PREVIEWABLE_FILE_EXTENSIONS = ".png,.jpg,.jpeg,.gif,.webp,.bmp";
export const PREVIEW_FILE_SIZE_LIMIT_BYTES = 5 * 1024 * 1024;
// The container reads this variable to decide whether to write a smaller JPEG for an image the web
// already shows as its own preview (useMediaPreviews.downscaleSelfPreviewableImages).
export const PREVIEW_DOWNSCALE_ENVIRONMENT_VARIABLE = "VAMS_DOWNSCALE_SELF_PREVIEWABLE_IMAGES";

/**
 * Default input properties
 */
const defaultProps: Partial<Preview3dThumbnailConstructProps> = {
    //stackName: "",
    //env: {},
};

/**
 * Deploys a batch-to-ECS workflow for generating 3D preview thumbnails (GIF/JPG/PNG)
 * Creates:
 * - SFN
 * - Batch
 * - ECR Image
 * - ECS
 * - IAM Roles / Policy Documents for permissions to S3 / Lambda
 */
export class Preview3dThumbnailConstruct extends NestedStack {
    public pipelineVamsLambdaFunctionName: string;

    constructor(parent: Construct, name: string, props: Preview3dThumbnailConstructProps) {
        super(parent, name);

        props = { ...defaultProps, ...props };

        const region = Stack.of(this).region;
        const account = Stack.of(this).account;

        /**
         * Batch Resources
         */
        const inputBucketPolicy = new iam.PolicyDocument({
            statements: [
                // Add permissions for all asset buckets from the global array
                ...s3AssetBuckets.getS3AssetBucketRecords().map((record) => {
                    const prefix = record.prefix || "/";
                    // Build the object-level resource as {bucketArn}/{prefix}*. Strip any
                    // leading slash from the prefix so the '/' separator after the bucket
                    // ARN is always present (root prefix yields {bucketArn}/*).
                    const normalizedPrefix = prefix.endsWith("/") ? prefix : prefix + "/";
                    const objectPrefix = normalizedPrefix.replace(/^\/+/, "");

                    return new iam.PolicyStatement({
                        effect: iam.Effect.ALLOW,
                        actions: [
                            "s3:PutObject",
                            "s3:GetObject",
                            "s3:ListBucket",
                            "s3:DeleteObject",
                            "s3:GetObjectVersion",
                        ],
                        resources: [
                            record.bucket.bucketArn,
                            `${record.bucket.bucketArn}/${objectPrefix}*`,
                        ],
                    });
                }),
            ],
        });

        const outputBucketPolicy = new iam.PolicyDocument({
            statements: [
                new iam.PolicyStatement({
                    actions: ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
                    resources: [
                        props.storageResources.s3.assetAuxiliaryBucket.bucketArn,
                        `${props.storageResources.s3.assetAuxiliaryBucket.bucketArn}/*`,
                    ],
                }),
                new iam.PolicyStatement({
                    actions: ["s3:ListBucket"],
                    resources: [props.storageResources.s3.assetAuxiliaryBucket.bucketArn],
                }),
            ],
        });

        //Add KMS key use if provided
        if (props.storageResources.encryption.kmsKey) {
            inputBucketPolicy.addStatements(
                kmsKeyPolicyStatementGenerator(props.storageResources.encryption.kmsKey)
            );

            outputBucketPolicy.addStatements(
                kmsKeyPolicyStatementGenerator(props.storageResources.encryption.kmsKey)
            );
        }

        const stateTaskPolicy = new iam.PolicyDocument({
            statements: [
                new iam.PolicyStatement({
                    actions: [
                        "states:SendTaskSuccess",
                        "states:SendTaskFailure",
                        "states:SendTaskHeartbeat",
                    ],
                    resources: [`arn:${ServiceHelper.Partition()}:states:${region}:${account}:*`],
                }),
            ],
        });

        const containerExecutionRole = new iam.Role(
            this,
            "Preview3dThumbnailContainerExecutionRole",
            {
                assumedBy: Service("ECS_TASKS").Principal,
                inlinePolicies: {
                    InputBucketPolicy: inputBucketPolicy,
                    OutputBucketPolicy: outputBucketPolicy,
                    StateTaskPolicy: stateTaskPolicy,
                },
                managedPolicies: [
                    iam.ManagedPolicy.fromAwsManagedPolicyName(
                        "service-role/AmazonECSTaskExecutionRolePolicy"
                    ),
                    iam.ManagedPolicy.fromAwsManagedPolicyName("AWSXrayWriteOnlyAccess"),
                ],
            }
        );

        const containerJobRole = new iam.Role(this, "Preview3dThumbnailContainerJobRole", {
            assumedBy: Service("ECS_TASKS").Principal,
            inlinePolicies: {
                InputBucketPolicy: inputBucketPolicy,
                OutputBucketPolicy: outputBucketPolicy,
                StateTaskPolicy: stateTaskPolicy,
            },
            managedPolicies: [
                iam.ManagedPolicy.fromAwsManagedPolicyName(
                    "service-role/AmazonECSTaskExecutionRolePolicy"
                ),
                iam.ManagedPolicy.fromAwsManagedPolicyName("AWSXrayWriteOnlyAccess"),
            ],
        });

        // Grant access to any external asset bucket customer managed KMS keys so the
        // container can read/write objects in cross-account encrypted buckets
        // (no-op when no external keys are configured)
        grantExternalAssetBucketKmsKeys(containerJobRole);
        tagRuntimeBucketAccess(containerJobRole, "read");

        // The container's stdout/stderr. A named vended group under the /aws/vendedlogs/Pipelines/
        // prefix the execution-service role is granted to read; KMS-encrypted and retained for a
        // year, unlike Batch's default group.
        // pragma: allowlist nextline secret
        const containerLogGroup = new logs.LogGroup(this, "Preview3dThumbnailBatchJobLogGroup", {
            logGroupName:
                "/aws/vendedlogs/Pipelines/Preview3dThumbnail" +
                generateUniqueNameHash(
                    props.config.env.coreStackName,
                    props.config.env.account,
                    "Preview3dThumbnailBatchJobLogGroup", // pragma: allowlist secret
                    10
                ),
            encryptionKey: props.storageResources.encryption.kmsKey,
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
        });

        /**
         * AWS Batch Job Definition & Compute Env for Preview 3D Thumbnail Container
         */
        const computeTiers = props.config.app.pipelines.usePreview3dThumbnail.computeTiers;
        // One deployment serves both workflows: the container, queue, state machine and Lambdas always
        // carry the 3D and the media paths. The two flags only choose which workflow is registered.
        const threeDEnabled = props.config.app.pipelines.usePreview3dThumbnail.enabled === true;
        const mediaPreviews = props.config.app.pipelines.useMediaPreviews;
        const mediaEnabled = mediaPreviews?.enabled === true;
        const downscaleSelfPreviewableImages =
            mediaPreviews?.downscaleSelfPreviewableImages === true;
        const batchPipeline = new BatchFargatePipelineConstruct(
            this,
            "BatchFargatePipeline_Preview3dThumbnail",
            {
                // The longest tier's bound; each tier's Batch state sets its own attempt duration.
                attemptDuration: PREVIEW_3D_THUMBNAIL_LARGE_TIER_TIMEOUT,
                // Registered sizing; each tier's Batch state overrides vCPU and memory.
                cpu: computeTiers.standard.vcpu,
                memoryMiB: Config.fargateMemoryMiB(computeTiers.standard.memoryGiB),
                config: props.config,
                vpc: props.vpc,
                subnets: props.pipelineSubnets,
                securityGroups: props.pipelineSecurityGroups,
                jobRole: containerJobRole,
                executionRole: containerExecutionRole,
                logGroup: containerLogGroup,
                imageAssetPath: path.join(
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "backendPipelines",
                    "preview",
                    "3dThumbnail",
                    "container"
                ),
                dockerfileName: "Dockerfile",
                ephemeralStorageGiB: 200,
                batchJobDefinitionName:
                    "Preview3dThumbnailJob" +
                    props.config.name +
                    "_" +
                    props.config.app.baseStackName,
            }
        );

        /**
         * SFN States
         */

        // connect pipeline lambda function
        // transforms data input for AWS Batch
        const constructPipelineFunction = buildConstructPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.pipelineSecurityGroups,
            props.storageResources.encryption.kmsKey
        );

        // creates pipeline definition based on event notification input
        const constructPipelineTask = new tasks.LambdaInvoke(this, "ConstructPipelineTask", {
            lambdaFunction: constructPipelineFunction,
            outputPath: "$.Payload",
        });

        // end state: success
        const successState = new sfn.Succeed(this, "SuccessState", {
            comment: "Pipeline returned SUCCESS",
        });

        // end state: failure
        const failState = new sfn.Fail(this, "FailState", {
            causePath: sfn.JsonPath.stringAt("$.error.Cause"),
            errorPath: sfn.JsonPath.stringAt("$.error.Error"),
        });

        // end state evaluation: success or failure
        const endStatesChoice = new sfn.Choice(this, "EndStatesChoice")
            .when(sfn.Condition.isPresent("$.error"), failState)
            .otherwise(successState);

        // final lambda called on pipeline end to close out the statemachine run
        const pipelineEndFunction = buildPipelineEndFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources.s3.assetAuxiliaryBucket,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.pipelineSecurityGroups,
            props.storageResources.encryption.kmsKey
        );
        // After a tier's Batch state bound fires, pipelineEnd ends the run's job.
        grantBatchStateTimeoutCleanup(pipelineEndFunction, [
            batchPipeline.batchJobQueue.jobQueueArn,
        ]);

        const pipeLineEndTask = new tasks.LambdaInvoke(this, "PipelineEndTask", {
            lambdaFunction: pipelineEndFunction,
            inputPath: "$",
            outputPath: "$.Payload",
        }).next(endStatesChoice);

        // error handler passthrough - Batch
        const handleBatchError = new sfn.Pass(this, "HandleBatchError", {
            resultPath: "$",
        }).next(pipeLineEndTask);

        // ConstructPipelineTask is the first state, so a failure there ends the execution before
        // PipelineEndTask runs -- and PipelineEndTask is the only state that reports on the parent
        // workflow's callback token, which then pends for its full taskTimeout. The handler reports the
        // token for the errors it raises itself; this covers the failures where it never runs at all:
        // the function timeout, an out-of-memory kill, an import failure, or an invoke fault that
        // exhausts the task's service-exception retries.
        const handleConstructPipelineError = new sfn.Pass(this, "HandleConstructPipelineError", {
            resultPath: "$",
        }).next(pipeLineEndTask);

        // resultPath keeps the state and appends the error, so pipelineEnd still finds
        // externalSfnTaskToken alongside it.
        constructPipelineTask.addCatch(handleConstructPipelineError, {
            resultPath: "$.error",
        });

        // batch jobs Preview 3D Thumbnail, one per compute tier: the same job definition with the
        // tier's vCPU, memory and attempt duration
        const tierBatchJob = (
            id: string,
            tier: "standard" | "large",
            sizing: { vcpu: number; memoryGiB: number },
            timeout: Duration
        ) =>
            new StateTimeoutBatchSubmitJob(this, id, {
                stateTimeout: PREVIEW_3D_THUMBNAIL_BATCH_STATE_TIMEOUT,
                jobTags: pipelineJobTags(props.config, VAMS_PIPELINE_TAG_VALUES.preview3dThumbnail),
                jobName: sfn.JsonPath.stringAt("$.jobName"),
                jobDefinitionArn: batchPipeline.batchJobDefinition.jobDefinitionArn,
                jobQueueArn: batchPipeline.batchJobQueue.jobQueueArn,
                taskTimeout: sfn.Timeout.duration(timeout),
                containerOverrides: {
                    command: [...sfn.JsonPath.listAt("$.definition")],
                    vcpus: sizing.vcpu,
                    memory: cdk.Size.mebibytes(Config.fargateMemoryMiB(sizing.memoryGiB)),
                    environment: {
                        TASK_TOKEN: sfn.JsonPath.taskToken,
                        AWS_REGION: region,
                        VAMS_COMPUTE_TIER: tier,
                        // the task's memory, which a Fargate container cannot read from its cgroup
                        VAMS_TASK_MEMORY_MIB: String(Config.fargateMemoryMiB(sizing.memoryGiB)),
                        // Whether a smaller JPEG is written for an image the web already shows as its
                        // own preview (useMediaPreviews.downscaleSelfPreviewableImages).
                        [PREVIEW_DOWNSCALE_ENVIRONMENT_VARIABLE]: String(
                            downscaleSelfPreviewableImages
                        ),
                    },
                },
            })
                .addCatch(handleBatchError, {
                    resultPath: "$.error",
                })
                .next(pipeLineEndTask);

        // Construct ids are the ASL state names openPipeline registers the container log source under.
        const preview3dThumbnailBatchJob = tierBatchJob(
            "Preview3dThumbnailBatchJob",
            "standard",
            computeTiers.standard,
            PREVIEW_3D_THUMBNAIL_STANDARD_TIER_TIMEOUT
        );
        const preview3dThumbnailLargeBatchJob = tierBatchJob(
            "Preview3dThumbnailLargeBatchJob",
            "large",
            computeTiers.large,
            PREVIEW_3D_THUMBNAIL_LARGE_TIER_TIMEOUT
        );

        // routes the job to the compute tier constructPipeline returns
        const computeTierChoice = new sfn.Choice(this, "ComputeTierChoice")
            .when(
                sfn.Condition.stringEquals("$.computeTier", "large"),
                preview3dThumbnailLargeBatchJob
            )
            .otherwise(preview3dThumbnailBatchJob);

        /**
         * SFN Definition
         */
        const sfnPipelineDefinition = sfn.Chain.start(
            constructPipelineTask.next(computeTierChoice)
        );

        /**
         * CloudWatch Log Group
         */
        const stateMachineLogGroup = new logs.LogGroup(
            this,
            "Preview3dThumbnailProcessing-StateMachineLogGroup", // pragma: allowlist secret
            {
                encryptionKey: props.storageResources.encryption.kmsKey,
                logGroupName:
                    "/aws/vendedlogs/VAMSstateMachine-Preview3dThumbnailPipeline" +
                    generateUniqueNameHash(
                        props.config.env.coreStackName,
                        props.config.env.account,
                        // pragma: allowlist nextline secret
                        "Preview3dThumbnailProcessing-StateMachineLogGroup",
                        10
                    ),
                retention: logs.RetentionDays.ONE_YEAR,
                removalPolicy: cdk.RemovalPolicy.DESTROY,
            }
        );

        /**
         * SFN State Machine
         */
        const pipelineStateMachine = new sfn.StateMachine(
            this,
            "Preview3dThumbnailProcessing-StateMachine",
            {
                definitionBody: sfn.DefinitionBody.fromChainable(sfnPipelineDefinition),
                timeout: PREVIEW_3D_THUMBNAIL_STATE_MACHINE_TIMEOUT,
                logs: stateMachineLogs(stateMachineLogGroup),
                tracingEnabled: true,
            }
        );

        // The job-tagging grant's wildcard resources (pipelineJobTags.ts).
        suppressBatchJobTaggingNag(pipelineStateMachine);

        // Stopping the state machine cancels the .sync Batch task, which requires terminating the
        // running job; the BatchSubmitJob task grants only batch:SubmitJob. DescribeJobs has no resource
        // type; job ids are generated at submit time, so TerminateJob is scoped to this account's jobs.
        pipelineStateMachine.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["batch:DescribeJobs"],
                resources: ["*"],
            })
        );
        pipelineStateMachine.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["batch:TerminateJob"],
                resources: [`arn:${ServiceHelper.Partition()}:batch:${region}:${account}:job/*`],
            })
        );

        /**
         * Lambda Resources
         */

        //Build Lambda Pipeline Resources to Open the Pipeline
        const allowedInputFileExtensions =
            ".ply,.stl,.obj,.glb,.gltf,.fbx,.las,.laz,.e57,.ptx,.pts,.pcd,.drc,.off,.3mf,.dae,.stp,.step,.usd,.usda,.usdc,.usdz,.spz,.sog,.splat,.ksplat,.lcc,.lcc2";
        const openPipelineFunction = buildOpenPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources.s3.assetAuxiliaryBucket,
            pipelineStateMachine,
            // The 3D and the media extensions: one deployment, both workflows
            `${allowedInputFileExtensions},${PREVIEW_MEDIA_INPUT_FILE_EXTENSIONS}`,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.storageResources.eventBridge.orchestrationBus,
            stateMachineLogGroup,
            {
                jobDefinitionName: batchPipeline.batchJobDefinition.jobDefinitionName,
                logGroup: containerLogGroup,
            },
            Math.round(
                props.config.app.pipelines.usePreview3dThumbnail.largeTierThresholdGiB * 1024 ** 3
            ),
            props.storageResources.encryption.kmsKey,
            {
                selfPreviewableFileExtensions: PREVIEW_SELF_PREVIEWABLE_FILE_EXTENSIONS,
                previewFileSizeLimitBytes: PREVIEW_FILE_SIZE_LIMIT_BYTES,
                downscaleSelfPreviewableImages,
            }
        );

        //Build Lambda VAMS Execution Function (as an optional pipeline execution action)
        const preview3dThumbnailPipelineVamsExecuteFunction =
            buildVamsExecutePreview3dThumbnailPipelineFunction(
                this,
                props.lambdaCommonBaseLayer,
                props.storageResources.s3.assetAuxiliaryBucket,
                openPipelineFunction,
                props.config,
                props.vpc,
                props.pipelineSubnets,
                props.storageResources.encryption.kmsKey
            );

        // Auto-register the 3D workflow with VAMS (V2 vamsSchema bundle -> V2 pipeline/workflow/template
        // tables), only when the 3D pipeline itself is enabled.
        if (
            threeDEnabled &&
            props.config.app.pipelines.usePreview3dThumbnail.autoRegisterWithVAMS === true
        ) {
            new VamsSchemaRegistration(this, "Preview3dThumbnailRegistration", {
                importFunctionName: props.importGlobalPipelineWorkflowV2FunctionName,
                artefactsBucket: props.storageResources.s3.artefactsBucket,
                vamsSchemaDir: path.join(
                    __dirname,
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "backendPipelines",
                    "preview",
                    "3dThumbnail",
                    "vamsSchema"
                ),
                resourceOverrides: {
                    lambdaName: preview3dThumbnailPipelineVamsExecuteFunction.functionName,
                },
                idOverrides: {
                    pipelineId: "preview-3d-thumbnail",
                    workflowId: "preview-3d-thumbnail",
                },
                triggerEnabled:
                    props.config.app.pipelines.usePreview3dThumbnail
                        .autoRegisterAutoTriggerOnFileUpload === true,
                launchRate: props.config.app.pipelines.usePreview3dThumbnail.launchRate,
            });
        }

        // The "Media Preview Thumbnail" pipeline and workflow: images, TGA/TIFF and video on this same
        // container and state machine (useMediaPreviews.enabled; a missing block is off).
        if (mediaEnabled) {
            new VamsSchemaRegistration(this, "PreviewMediaThumbnailRegistration", {
                importFunctionName: props.importGlobalPipelineWorkflowV2FunctionName,
                artefactsBucket: props.storageResources.s3.artefactsBucket,
                vamsSchemaDir: path.join(
                    __dirname,
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "backendPipelines",
                    "preview",
                    "3dThumbnail",
                    "vamsSchemaMedia"
                ),
                resourceOverrides: {
                    lambdaName: preview3dThumbnailPipelineVamsExecuteFunction.functionName,
                },
                idOverrides: {
                    pipelineId: "preview-media-thumbnail",
                    workflowId: "preview-media-thumbnail",
                },
                triggerEnabled: mediaPreviews.autoRegisterAutoTriggerOnFileUpload === true,
                launchRate: mediaPreviews.launchRate,
            });
        }

        //Output VAMS Pipeline Execution Function name
        new CfnOutput(this, "Preview3dThumbnailLambdaExecutionFunctionName", {
            value: preview3dThumbnailPipelineVamsExecuteFunction.functionName,
            description:
                "The Preview 3D Thumbnail Pipeline Lambda Function Name to use in a VAMS Pipeline",
        });
        this.pipelineVamsLambdaFunctionName =
            preview3dThumbnailPipelineVamsExecuteFunction.functionName;

        //Nag Suppressions
        const reason =
            "Intended Solution. The pipeline lambda functions need appropriate access to S3.";

        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: reason,
                    appliesTo: [
                        {
                            // https://github.com/cdklabs/cdk-nag#suppressing-a-rule
                            regex: "/^Resource::.*openPipeline/ServiceRole/.*/g",
                        },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: reason,
                    appliesTo: [
                        {
                            // https://github.com/cdklabs/cdk-nag#suppressing-a-rule
                            regex: "/^Resource::.*Preview3dThumbnailProcessing-StateMachine/Role/.*/g",
                        },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: reason,
                    appliesTo: [
                        {
                            // https://github.com/cdklabs/cdk-nag#suppressing-a-rule
                            regex: "/^Resource::.*pipelineEnd/ServiceRole/.*/g",
                        },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: reason,
                    appliesTo: [
                        {
                            // https://github.com/cdklabs/cdk-nag#suppressing-a-rule
                            regex: "/^Resource::.*vamsExecutePreview3dThumbnailPipeline/ServiceRole/.*/g",
                        },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            containerExecutionRole,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "ECS Containers require access to objects in deployment-specific VAMS asset buckets and auxiliary bucket for reading input 3D files and writing generated thumbnails",
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            containerJobRole,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "ECS Containers require access to objects in deployment-specific VAMS asset buckets and auxiliary bucket for reading input 3D files and writing generated thumbnails",
                },
            ],
            true
        );

        addRoleDefaultPolicySuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/Preview3dThumbnailProcessing-StateMachine/Role/DefaultPolicy/Resource`,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason:
                        "batch:DescribeJobs supports no resource-level permissions and Batch job ids are " +
                        "generated at submit time, so cancelling the .sync job on StopExecution needs " +
                        "DescribeJobs on * and TerminateJob on job/*; BatchSubmitJob grants SubmitJob on " +
                        "job-definition/* and LambdaInvoke grants the functions' version qualifiers, and " +
                        "the logging and X-Ray delivery actions have no resource type.",
                    appliesTo: [
                        "Resource::*",
                        "Action::kms:GenerateDataKey*",
                        {
                            regex: "/^Resource::arn:<AWS::Partition>:batch:(?:[a-z0-9-]+|<AWS::Region>):(?:\\d{12}|<AWS::AccountId>):job-definition\\/\\*$/g",
                        },
                        { regex: "/^Resource::arn:.*:batch:.*:job/\\*$/g" },
                        {
                            regex: "/^Resource::<.*Function.*.Arn>:.*$/g",
                        },
                        {
                            regex: "/^Action::s3:.*$/g",
                        },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/openPipeline/ServiceRole/Resource`,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "openPipeline requires AWS Managed Policies, AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole for CloudWatch logging and VPC network interface management",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "openPipeline uses default policy that contains wildcard for Step Functions state machine execution start permissions",
                    appliesTo: ["Resource::*"],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/constructPipeline/ServiceRole/Resource`,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "constructPipeline requires AWS Managed Policies, AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole for CloudWatch logging and VPC network interface management",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "constructPipeline uses default policy that contains wildcard for pipeline data transformation operations",
                    appliesTo: ["Resource::*"],
                },
            ],
            true
        );

        addRoleDefaultPolicySuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/vamsExecutePreview3dThumbnailPipeline/ServiceRole/DefaultPolicy/Resource`,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "vamsExecutePreview3dThumbnailPipeline requires AWS Managed Policies, AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole for CloudWatch logging and VPC network interface management",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "vamsExecutePreview3dThumbnailPipeline uses default policy that contains wildcard for invoking the openPipeline function and reading asset data",
                    appliesTo: ["Resource::*"],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "vamsExecutePreview3dThumbnailPipeline uses default policy that contains wildcard for KMS key operations on deployment-specific VAMS encryption keys",
                    appliesTo: [
                        "Action::kms:GenerateDataKey*",
                        {
                            regex: "/^Resource::<.*Function.*.Arn>:.*$/g",
                        },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/pipelineEnd/ServiceRole/Resource`,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "pipelineEnd requires AWS Managed Policies, AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole for CloudWatch logging and VPC network interface management",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "pipelineEnd uses default policy that contains wildcard for Step Functions task callback (SendTaskSuccess/SendTaskFailure) and S3 asset bucket access",
                    appliesTo: ["Resource::*"],
                },
            ],
            true
        );
    }
}
