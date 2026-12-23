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
import { Duration, Stack, Names, NestedStack } from "aws-cdk-lib";
import { Construct } from "constructs";
import {
    buildConstructPipelineFunction,
    buildOpenPipelineFunction,
    buildVamsExecutePcPotreeViewerPipelineFunction,
    buildPipelineEndFunction,
} from "../lambdaBuilder/pcPotreeViewerFunctions";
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

export interface PcPotreeViewerConstructProps extends cdk.StackProps {
    config: Config.Config;
    storageResources: storageResources;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    lambdaCommonBaseLayer: LayerVersion;
    importGlobalPipelineWorkflowV2FunctionName: string;
}

/**
 * Default input properties
 */
const defaultProps: Partial<PcPotreeViewerConstructProps> = {
    //stackName: "",
    //env: {},
};

/**
 * Timeout chain. The registered pipeline's 14,400-second `taskTimeout` (vamsSchema/pipeline.json)
 * starts before the execution does, so the state machine ends 15 minutes inside it. Each Batch
 * state's own bound counts the queue wait as well as the attempt and leaves 15 minutes for
 * ConstructPipelineTask and PipelineEndTask (5-minute Lambdas each); each job's attempt duration
 * equals that bound.
 * shortcut: the PDAL path runs its two Batch states in sequence and each may take the full bound, so
 * a run whose two jobs together outlast the state machine still ends in an uncaught execution
 * timeout; split the budget between the states (or derive the second state's bound from the time
 * left) if long two-stage conversions become common.
 */
export const PC_POTREE_STATE_MACHINE_TIMEOUT = Duration.minutes(225);
export const PC_POTREE_BATCH_STATE_TIMEOUT = Duration.minutes(210);

/**
 * Deploys a specific batch to ECS workflow for a particular container image for the website visualizer files
 * Creates:
 * - SNS
 * - SFN
 * - Batch
 * - ECR Image
 * - ECS
 * - IAM Roles / Policy Documents for permissions to S3 / Lambda
 * On redeployment, will automatically invalidate the CloudFront distribution cache
 */
export class PcPotreeViewerConstruct extends NestedStack {
    public pipelineVamsLambdaFunctionName: string;

    constructor(parent: Construct, name: string, props: PcPotreeViewerConstructProps) {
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
                    // The container reports its result AND heartbeats the parent workflow's
                    // task token while PDAL/Potree run (pipelines/core.py); without the
                    // heartbeat grant every SendTaskHeartbeat is an AccessDenied in the job log.
                    actions: [
                        "states:SendTaskSuccess",
                        "states:SendTaskFailure",
                        "states:SendTaskHeartbeat",
                    ],
                    resources: [`arn:${ServiceHelper.Partition()}:states:${region}:${account}:*`],
                }),
            ],
        });

        const containerExecutionRole = new iam.Role(this, "PcPotreeViewerContainerExecutionRole", {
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

        const containerJobRole = new iam.Role(this, "PcPotreeViewerContainerJobRole", {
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

        // The containers' stdout/stderr, one group per job. Named vended groups under the
        // /aws/vendedlogs/Pipelines/ prefix the execution-service role is granted to read;
        // KMS-encrypted and retained for a year, unlike Batch's default group.
        const pdalLogGroup = new logs.LogGroup(this, "PcPotreeViewerPdalBatchJobLogGroup", {
            logGroupName:
                "/aws/vendedlogs/Pipelines/PcPotreeViewerPDAL" +
                generateUniqueNameHash(
                    props.config.env.coreStackName,
                    props.config.env.account,
                    "PcPotreeViewerPdalBatchJobLogGroup",
                    10
                ),
            encryptionKey: props.storageResources.encryption.kmsKey,
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
        });
        const potreeLogGroup = new logs.LogGroup(this, "PcPotreeViewerPotreeBatchJobLogGroup", {
            logGroupName:
                "/aws/vendedlogs/Pipelines/PcPotreeViewerPotree" +
                generateUniqueNameHash(
                    props.config.env.coreStackName,
                    props.config.env.account,
                    "PcPotreeViewerPotreeBatchJobLogGroup",
                    10
                ),
            encryptionKey: props.storageResources.encryption.kmsKey,
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
        });

        /**
         * AWS Batch Job Definition & Compute Env for PDAL Container
         */
        const pdalBatchPipeline = new BatchFargatePipelineConstruct(
            this,
            "BatchFargatePipeline_PDAL",
            {
                // The Batch state's own bound (see PC_POTREE_BATCH_STATE_TIMEOUT).
                attemptDuration: PC_POTREE_BATCH_STATE_TIMEOUT,
                config: props.config,
                vpc: props.vpc,
                subnets: props.pipelineSubnets,
                securityGroups: props.pipelineSecurityGroups,
                jobRole: containerJobRole,
                executionRole: containerExecutionRole,
                logGroup: pdalLogGroup,
                imageAssetPath: path.join(
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "backendPipelines",
                    "preview",
                    "pcPotreeViewer",
                    "container"
                ),
                dockerfileName: "Dockerfile_PDAL",
                batchJobDefinitionName:
                    "PcPotreeViewerJob_PDAL" +
                    props.config.name +
                    "_" +
                    props.config.app.baseStackName,
            }
        );

        /**
         * AWS Batch Job Definition & Compute Env for Potree Container
         */
        const potreeBatchPipeline = new BatchFargatePipelineConstruct(
            this,
            "BatchFargatePipeline_Potree",
            {
                // The Batch state's own bound (see PC_POTREE_BATCH_STATE_TIMEOUT). The Potree
                // conversion is the second Batch job in the same state machine as the PDAL one.
                attemptDuration: PC_POTREE_BATCH_STATE_TIMEOUT,
                config: props.config,
                vpc: props.vpc,
                subnets: props.pipelineSubnets,
                securityGroups: props.pipelineSecurityGroups,
                jobRole: containerJobRole,
                executionRole: containerExecutionRole,
                logGroup: potreeLogGroup,
                imageAssetPath: path.join(
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "backendPipelines",
                    "preview",
                    "pcPotreeViewer",
                    "container"
                ),
                dockerfileName: "Dockerfile_Potree",
                batchJobDefinitionName:
                    "PcPotreeViewerJob_Potree" +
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
        // After either Batch state's own bound fires, pipelineEnd ends the run's job on its queue.
        grantBatchStateTimeoutCleanup(pipelineEndFunction, [
            pdalBatchPipeline.batchJobQueue.jobQueueArn,
            potreeBatchPipeline.batchJobQueue.jobQueueArn,
        ]);

        const pipeLineEndTask = new tasks.LambdaInvoke(this, "PipelineEndTask", {
            lambdaFunction: pipelineEndFunction,
            inputPath: "$",
            outputPath: "$.Payload",
        }).next(endStatesChoice);

        // error handler passthrough - PDAL Batch
        const handlePdalError = new sfn.Pass(this, "HandlePdalError", {
            resultPath: "$",
        }).next(pipeLineEndTask);

        // error handler passthrough - Potree Batch
        const handlePotreeError = new sfn.Pass(this, "HandlePotreeError", {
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

        // Both jobs submit by the revision-less job definition ARN, which Batch resolves to the latest
        // ACTIVE revision. An E57/PLY run submits the Potree job only after PDAL finishes, so with the
        // revisioned ARN a deploy that replaced the definition mid-run (any image change) left the run
        // submitting against a deregistered revision. The state machine role's batch:SubmitJob grant
        // (job-definition/*, from BatchSubmitJob) already covers this ARN.
        const latestRevisionJobDefinitionArn = (pipeline: BatchFargatePipelineConstruct) =>
            `arn:${ServiceHelper.Partition()}:batch:${region}:${account}:job-definition/${
                pipeline.batchJobDefinitionPhysicalName
            }`;

        // batch job Potree Converter
        const potreeConverterBatchJob = new StateTimeoutBatchSubmitJob(
            this,
            "PotreeConverterBatchJob",
            {
                stateTimeout: PC_POTREE_BATCH_STATE_TIMEOUT,
                jobTags: pipelineJobTags(props.config, VAMS_PIPELINE_TAG_VALUES.pcPotreeViewer),
                jobName: sfn.JsonPath.stringAt("$.jobName"),
                jobDefinitionArn: latestRevisionJobDefinitionArn(potreeBatchPipeline),
                jobQueueArn: potreeBatchPipeline.batchJobQueue.jobQueueArn,
                containerOverrides: {
                    command: [...sfn.JsonPath.listAt("$.definition")],
                    environment: {
                        TASK_TOKEN: sfn.JsonPath.taskToken,
                        AWS_REGION: region,
                    },
                },
            }
        )
            .addCatch(handlePotreeError, {
                resultPath: "$.error",
            })
            .next(pipeLineEndTask);

        // batch job PDAL
        const pdalConverterBatchJob = new StateTimeoutBatchSubmitJob(
            this,
            "PdalConverterBatchJob",
            {
                stateTimeout: PC_POTREE_BATCH_STATE_TIMEOUT,
                jobTags: pipelineJobTags(props.config, VAMS_PIPELINE_TAG_VALUES.pcPotreeViewer),
                jobName: sfn.JsonPath.stringAt("$.jobName"),
                jobDefinitionArn: latestRevisionJobDefinitionArn(pdalBatchPipeline),
                jobQueueArn: pdalBatchPipeline.batchJobQueue.jobQueueArn,
                containerOverrides: {
                    command: [...sfn.JsonPath.listAt("$.definition")],
                    environment: {
                        TASK_TOKEN: sfn.JsonPath.taskToken,
                        AWS_REGION: region,
                    },
                },
            }
        )
            .addCatch(handlePdalError, {
                resultPath: "$.error",
            })
            .next(potreeConverterBatchJob);

        /**
         * SFN Definition
         */
        const sfnPipelineDefinition = sfn.Chain.start(
            constructPipelineTask.next(
                new sfn.Choice(this, "FilePathExtensionCheck")
                    .when(
                        sfn.Condition.stringEquals("$.currentStageType", "POTREE"),
                        potreeConverterBatchJob
                    )
                    .otherwise(pdalConverterBatchJob)
            )
        );

        /**
         * CloudWatch Log Group
         */
        const stateMachineLogGroup = new logs.LogGroup(
            this,
            "PcPotreeViewerProcessing-StateMachineLogGroup",
            {
                encryptionKey: props.storageResources.encryption.kmsKey,
                logGroupName:
                    "/aws/vendedlogs/VAMSstateMachine-PreviewPcPotreeViewerPipeline" +
                    generateUniqueNameHash(
                        props.config.env.coreStackName,
                        props.config.env.account,
                        "PcPotreeViewerProcessing-StateMachineLogGroup",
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
            "PcPotreeViewerProcessing-StateMachine",
            {
                definitionBody: sfn.DefinitionBody.fromChainable(sfnPipelineDefinition),
                timeout: PC_POTREE_STATE_MACHINE_TIMEOUT,
                logs: stateMachineLogs(stateMachineLogGroup),
                tracingEnabled: true,
            }
        );

        // The job-tagging grant's wildcard resources (pipelineJobTags.ts).
        suppressBatchJobTaggingNag(pipelineStateMachine);

        // Stopping the state machine cancels whichever .sync Batch task is running (PDAL or Potree),
        // which requires terminating the job; the BatchSubmitJob tasks grant only batch:SubmitJob.
        // DescribeJobs has no resource type; job ids are generated at submit time, so TerminateJob is
        // scoped to this account's jobs.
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
         * Lambda Resources & SNS Subscriptions
         */

        //Build Lambda Web Visualizer Pipeline Resources to Open the Pipeline through a SNS Topic Subscription
        const allowedInputFileExtensions = ".laz,.las,.e57,.ply";
        const openPipelineFunction = buildOpenPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources.s3.assetAuxiliaryBucket,
            pipelineStateMachine,
            allowedInputFileExtensions,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.storageResources.eventBridge.orchestrationBus,
            stateMachineLogGroup,
            {
                pdalJobDefinitionName: pdalBatchPipeline.batchJobDefinition.jobDefinitionName,
                pdalLogGroup: pdalLogGroup,
                potreeJobDefinitionName: potreeBatchPipeline.batchJobDefinition.jobDefinitionName,
                potreeLogGroup: potreeLogGroup,
            },
            props.storageResources.encryption.kmsKey
        );

        //Build Lambda VAMS Execution Function (as an optional pipeline execution action)
        const PcPotreeViewerPipelineVamsExecuteFunction =
            buildVamsExecutePcPotreeViewerPipelineFunction(
                this,
                props.lambdaCommonBaseLayer,
                props.storageResources.s3.assetAuxiliaryBucket,
                openPipelineFunction,
                props.config,
                props.vpc,
                props.pipelineSubnets,
                props.storageResources.encryption.kmsKey
            );

        // Auto-register with VAMS (V2 vamsSchema bundle -> V2 pipeline/workflow/template tables).
        if (props.config.app.pipelines.usePreviewPcPotreeViewer.autoRegisterWithVAMS === true) {
            new VamsSchemaRegistration(this, "PcPotreeViewerRegistration", {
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
                    "pcPotreeViewer",
                    "vamsSchema"
                ),
                resourceOverrides: {
                    lambdaName: PcPotreeViewerPipelineVamsExecuteFunction.functionName,
                },
                idOverrides: {
                    pipelineId: "preview-pc-potree-viewer-las-laz-e57-ply",
                    workflowId: "preview-pc-potree-viewer-las-laz-e57-ply",
                },
                triggerEnabled:
                    props.config.app.pipelines.usePreviewPcPotreeViewer
                        .autoRegisterAutoTriggerOnFileUpload === true,
            });
        }

        //Output VAMS Pipeline Execution Function name
        new CfnOutput(this, "PcPotreeViewerLambdaExecutionFunctionName", {
            value: PcPotreeViewerPipelineVamsExecuteFunction.functionName,
            description:
                "The Point Cloud Potree Viewer Pipeline Lambda Function Name to use in a VAMS Pipeline",
        });
        this.pipelineVamsLambdaFunctionName =
            PcPotreeViewerPipelineVamsExecuteFunction.functionName;

        //Nag Supressions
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
                            regex: "/^Resource::.*PcPotreeViewerProcessing-StateMachine/Role/.*/g",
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
                            regex: "/^Resource::.*vamsExecutePreviewPcPotreeViewerPipeline/ServiceRole/.*/g",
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
                    reason: "ECS Containers require access to objects in the DataBucket",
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
                    reason: "ECS Containers require access to objects in the DataBucket",
                },
            ],
            true
        );

        // NagSuppressions.addResourceSuppressionsByPath(
        //     Stack.of(this),
        //     `/${this.toString()}/BatchFargatePipeline_PDAL/PipelineBatchComputeEnvironment/Resource-Service-Instance-Role/Resource`,
        //     [
        //         {
        //             id: "AwsSolutions-IAM4",
        //             reason: "The IAM role for AWS Batch Compute Environment uses AWSBatchServiceRole",
        //             appliesTo: [
        //                 "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSBatchServiceRole",
        //             ],
        //         },
        //     ],
        //     true
        // );

        // NagSuppressions.addResourceSuppressionsByPath(
        //     Stack.of(this),
        //     `/${this.toString()}/BatchFargatePipeline_Potree/PipelineBatchComputeEnvironment/Resource-Service-Instance-Role/Resource`,
        //     [
        //         {
        //             id: "AwsSolutions-IAM4",
        //             reason: "The IAM role for AWS Batch Compute Environment uses AWSBatchServiceRole",
        //             appliesTo: [
        //                 "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSBatchServiceRole",
        //             ],
        //         },
        //     ],
        //     true
        // );

        addRoleDefaultPolicySuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/PcPotreeViewerProcessing-StateMachine/Role/DefaultPolicy/Resource`,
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
                    reason: "openPipeline requires AWS Managed Policies, AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "openPipeline uses default policy that contains wildcard",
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
                    reason: "constructPipeline requires AWS Managed Policies, AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "openPipeline uses default policy that contains wildcard",
                    appliesTo: ["Resource::*"],
                },
            ],
            true
        );

        addRoleDefaultPolicySuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/vamsExecutePreviewPcPotreeViewerPipeline/ServiceRole/DefaultPolicy/Resource`,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "vamsExecutePreviewPcPotreeViewerPipeline requires AWS Managed Policies, AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "vamsExecutePreviewPcPotreeViewerPipeline uses default policy that contains wildcard",
                    appliesTo: ["Resource::*"],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "vamsExecutePreviewPcPotreeViewerPipeline uses default policy that contains wildcard",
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
                    reason: "pipelineEnd requires AWS Managed Policies, AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    ],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "pipelineEnd uses default policy that contains wildcard",
                    appliesTo: ["Resource::*"],
                },
            ],
            true
        );
    }
}
