/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";
import * as tasks from "aws-cdk-lib/aws-stepfunctions-tasks";
import { Construct } from "constructs";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { NagSuppressions } from "cdk-nag";
import { Stack } from "aws-cdk-lib";
import * as logs from "aws-cdk-lib/aws-logs";
import * as s3AssetBuckets from "../../../../../helper/s3AssetBuckets";
import * as Config from "../../../../../../config/config";
import { storageResources } from "../../../../storage/storageBuilder-nestedStack";
import * as ServiceHelper from "../../../../../helper/service-helper";
import { Service } from "../../../../../helper/service-helper";
import { BatchFargatePipelineConstruct } from "../../../constructs/batch-fargate-pipeline";
import { grantBatchStateTimeoutCleanup } from "../../../constructs/stateTimeoutBatchSubmitJob";
import {
    configureLambdaBatchJobTagging,
    pipelineJobTags,
    VAMS_PIPELINE_TAG_VALUES,
} from "../../../constructs/pipelineJobTags";
import {
    NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
    generateUniqueNameHash,
    grantExternalAssetBucketKmsKeys,
    kmsKeyPolicyStatementGenerator,
    addRoleDefaultPolicySuppressionsByPath,
    tagRuntimeBucketAccess,
} from "../../../../../helper/security";
import {
    buildConstructPipelineFunction,
    buildExecuteBatchJobFunction,
    buildOpenPipelineFunction,
    buildPipelineEndFunction,
    buildVamsExecuteCoordinateTransformFunction,
} from "../lambdaBuilder/coordinateTransformFunctions";
import { CoordinateTransformCodeBuildConstruct } from "./coordinateTransformCodeBuild-construct";
import { VamsSchemaRegistration } from "../../../constructs/vamsSchemaRegistration-construct";
import path = require("path");
import { stateMachineLogs } from "../../../../../helper/stateMachineLogging";

export interface CoordinateTransformConstructProps extends cdk.StackProps {
    config: Config.Config;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    lambdaCommonBaseLayer: LayerVersion;
    assetAuxiliaryBucket: s3.IBucket;
    storageResources: storageResources;
    kmsKey?: kms.IKey;
    importGlobalPipelineWorkflowV2FunctionName: string;
}

/**
 * Timeout chain. The registered pipeline's 14,400-second `taskTimeout` (vamsSchema/pipeline.json)
 * starts before the execution does, so the state machine ends 15 minutes inside it. The token wait
 * on CoordTransformBatchJob leaves 15 minutes for ConstructPipelineTask and PipelineEndTask
 * (5-minute Lambdas each), and the job's attempt duration equals that wait so the container does
 * not outlive the run.
 */
export const COORDINATE_TRANSFORM_STATE_MACHINE_TIMEOUT = cdk.Duration.minutes(225);
export const COORDINATE_TRANSFORM_BATCH_TIMEOUT = cdk.Duration.minutes(210);

export class CoordinateTransformConstruct extends Construct {
    public readonly pipelineVamsLambdaFunctionName: string;

    constructor(parent: Construct, name: string, props: CoordinateTransformConstructProps) {
        super(parent, name);

        const region = cdk.Stack.of(this).region;
        const account = cdk.Stack.of(this).account;

        // IAM policies for container roles
        const s3BucketActions = [
            "s3:GetObject",
            "s3:PutObject",
            "s3:ListBucket",
            "s3:GetBucketLocation",
        ];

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
                        // s3:GetObjectVersion: the container reads its input file at the S3 version the run
                        // recorded at launch.
                        actions: [...s3BucketActions, "s3:GetObjectVersion"],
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
                    actions: s3BucketActions,
                    resources: [
                        props.assetAuxiliaryBucket.bucketArn,
                        props.assetAuxiliaryBucket.bucketArn + "/*",
                    ],
                }),
            ],
        });

        //Add KMS key use if provided
        if (props.kmsKey) {
            inputBucketPolicy.addStatements(kmsKeyPolicyStatementGenerator(props.kmsKey));

            outputBucketPolicy.addStatements(kmsKeyPolicyStatementGenerator(props.kmsKey));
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

        // Container EXECUTION role: used by the ECS agent, not by the container's own process. It pulls
        // the image and writes the task's log stream, and that is all the managed policy below grants.
        const containerExecutionRole = new iam.Role(this, "CoordTransformContainerExecutionRole", {
            assumedBy: Service("ECS_TASKS").Principal,
            managedPolicies: [
                iam.ManagedPolicy.fromAwsManagedPolicyName(
                    "service-role/AmazonECSTaskExecutionRolePolicy"
                ),
                iam.ManagedPolicy.fromAwsManagedPolicyName("AWSXrayWriteOnlyAccess"),
            ],
        });

        // Container job role
        const containerJobRole = new iam.Role(this, "CoordTransformContainerJobRole", {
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

        // CodeBuild-based container build (when useCodeBuild is true)
        let codeBuildConstruct: CoordinateTransformCodeBuildConstruct | undefined;
        if (props.config.app.pipelines.useConversionCoordinateTransform?.useCodeBuild === true) {
            codeBuildConstruct = new CoordinateTransformCodeBuildConstruct(
                this,
                "CoordTransformCodeBuild",
                {
                    config: props.config,
                    vpc: props.vpc,
                    pipelineSubnets: props.pipelineSubnets,
                    pipelineSecurityGroups: props.pipelineSecurityGroups,
                    kmsKey: props.kmsKey,
                }
            );

            new cdk.CfnOutput(this, "CoordTransformCodeBuildProject", {
                value: codeBuildConstruct.codeBuildProjectName,
                description:
                    "CodeBuild project name for Coordinate Transform container. Check build status, then run the pipeline once it prints SUCCEEDED: aws codebuild batch-get-builds --ids \"$(aws codebuild list-builds-for-project --project-name <value> --no-paginate --query 'ids[0]' --output text)\" --query 'builds[0].buildStatus' --output text",
            });
        }

        // The container's stdout/stderr. A named vended group under the /aws/vendedlogs/Pipelines/
        // prefix the execution-service role is granted to read; KMS-encrypted and retained for a
        // year, unlike Batch's default group.
        const containerLogGroup = new logs.LogGroup(this, "CoordTransformBatchJobLogGroup", {
            logGroupName:
                "/aws/vendedlogs/Pipelines/CoordTransform" +
                generateUniqueNameHash(
                    props.config.env.coreStackName,
                    props.config.env.account,
                    "CoordTransformBatchJobLogGroup",
                    10
                ),
            encryptionKey: props.kmsKey,
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
        });

        // Batch Fargate pipeline
        const batchPipeline = new BatchFargatePipelineConstruct(
            this,
            "BatchFargatePipeline_CoordTransform",
            {
                // Matches the taskTimeout on the state that waits for this job. This
                // pipeline submits its own job under WAIT_FOR_TASK_TOKEN, so Step Functions
                // bounds only the token wait -- without this the container outlives the run.
                attemptDuration: COORDINATE_TRANSFORM_BATCH_TIMEOUT,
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
                    "conversion",
                    "coordinateTransform",
                    "container"
                ),
                dockerfileName: "Dockerfile",
                batchJobDefinitionName:
                    "CoordinateTransformJob_" +
                    props.config.name +
                    "_" +
                    props.config.app.baseStackName,
                // The transform spills every transformed point to this volume before writing an output,
                // so the volume holds the downloaded input, one spill copy, and every requested output
                // format at once. At ~32 bytes per spilled point an 800M-point cloud spills ~26 GB, on
                // top of an ~8 GB LAZ input and, with all four output formats requested, ~80 GB of
                // output -- which 60 GiB does not cover. Fargate permits 21-200 GiB.
                ephemeralStorageGiB: 120,
                ecrImage: codeBuildConstruct
                    ? {
                          repository: codeBuildConstruct.repository,
                          tag: codeBuildConstruct.imageTag,
                      }
                    : undefined,
            }
        );

        // Lambda functions
        const constructPipelineFunction = buildConstructPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.kmsKey
        );

        const executeBatchJobFunction = buildExecuteBatchJobFunction(
            this,
            props.lambdaCommonBaseLayer,
            batchPipeline.batchJobQueue,
            batchPipeline.batchJobDefinition,
            containerLogGroup,
            props.storageResources.eventBridge.orchestrationBus,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.kmsKey
        );
        configureLambdaBatchJobTagging(
            executeBatchJobFunction,
            pipelineJobTags(props.config, VAMS_PIPELINE_TAG_VALUES.coordinateTransform)
        );

        // Step Functions state machine
        const constructPipelineTask = new tasks.LambdaInvoke(this, "ConstructPipelineTask", {
            lambdaFunction: constructPipelineFunction,
            outputPath: "$.Payload",
        });

        const pipelineEndFunction = buildPipelineEndFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.assetAuxiliaryBucket,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.kmsKey
        );
        // After the token wait's own bound fires, pipelineEnd ends the job executeBatchJob submitted.
        grantBatchStateTimeoutCleanup(pipelineEndFunction, [
            batchPipeline.batchJobQueue.jobQueueArn,
        ]);

        const pipelineEndTask = new tasks.LambdaInvoke(this, "PipelineEndTask", {
            lambdaFunction: pipelineEndFunction,
            inputPath: "$",
            outputPath: "$.Payload",
        });

        const successState = new sfn.Succeed(this, "PipelineSuccess");
        const failState = new sfn.Fail(this, "PipelineFailed", {
            cause: "Pipeline processing failed",
            error: "See CloudWatch logs for details",
        });

        const endStatesChoice = new sfn.Choice(this, "EndStatesChoice")
            .when(sfn.Condition.isPresent("$.error"), failState)
            .otherwise(successState);

        pipelineEndTask.next(endStatesChoice);

        const handleBatchError = new sfn.Pass(this, "HandleBatchError", {
            resultPath: "$",
        }).next(pipelineEndTask);

        // ConstructPipelineTask is the first state, so a failure there ends the execution before
        // PipelineEndTask runs -- and PipelineEndTask is the only state that reports on the parent
        // workflow's callback token, which then pends for its full 14400s taskTimeout. The handler
        // reports the token for the errors it raises itself; this covers the failures where it never
        // runs at all: the function timeout, an out-of-memory kill, an import failure, or an invoke
        // fault that exhausts the task's service-exception retries.
        const handleConstructPipelineError = new sfn.Pass(this, "HandleConstructPipelineError", {
            resultPath: "$",
        }).next(pipelineEndTask);

        // resultPath keeps the state and appends the error, so pipelineEnd still finds
        // externalSfnTaskToken alongside it.
        constructPipelineTask.addCatch(handleConstructPipelineError, {
            resultPath: "$.error",
        });

        // No heartbeatTimeout: the container reports only terminal success/failure on the
        // internal token (it sends no periodic heartbeats), so a heartbeat window would fail
        // any transform outlasting it. The taskTimeout bounds the wait instead.
        const coordTransformBatchJob = new tasks.LambdaInvoke(this, "CoordTransformBatchJob", {
            lambdaFunction: executeBatchJobFunction,
            integrationPattern: sfn.IntegrationPattern.WAIT_FOR_TASK_TOKEN,
            // executeBatchJob submits a Batch job on every call, so a retry after a Lambda service
            // fault could start a second container on the same token. The fault is caught like any
            // other error and reaches pipelineEnd.
            retryOnServiceExceptions: false,
            payload: sfn.TaskInput.fromObject({
                taskToken: sfn.JsonPath.taskToken,
                "jobName.$": "$.jobName",
                "definition.$": "$.definition",
                // Lets the Lambda register the submitted Batch job as abortable. Stopping this
                // sub-state-machine does not stop the job, because WAIT_FOR_TASK_TOKEN leaves the
                // job's lifecycle with nobody.
                "orchestrationEventPrefix.$": "$.orchestrationEventPrefix",
            }),
            resultPath: "$.batchResult",
            taskTimeout: sfn.Timeout.duration(COORDINATE_TRANSFORM_BATCH_TIMEOUT),
        })
            .addCatch(handleBatchError, {
                resultPath: "$.error",
            })
            .next(pipelineEndTask);

        const definition = constructPipelineTask.next(coordTransformBatchJob);

        const stateMachineLogGroup = new logs.LogGroup(
            this,
            "CoordTransformProcessing-StateMachineLogGroup",
            {
                logGroupName:
                    "/aws/vendedlogs/VAMSStateMachine-CoordTransform" +
                    generateUniqueNameHash(
                        props.config.env.coreStackName,
                        props.config.env.account,
                        "CoordTransformProcessing-StateMachineLogGroup",
                        10
                    ),
                encryptionKey: props.kmsKey,
                retention: logs.RetentionDays.ONE_YEAR,
                removalPolicy: cdk.RemovalPolicy.DESTROY,
            }
        );

        const stateMachine = new sfn.StateMachine(this, "CoordTransformProcessing-StateMachine", {
            definitionBody: sfn.DefinitionBody.fromChainable(definition),
            // Envelopes the batch-job taskTimeout so an overrunning transform hits that task's own
            // timeout and reaches pipelineEnd — which releases the external task token — rather
            // than being cut short by an execution-level States.Timeout.
            timeout: COORDINATE_TRANSFORM_STATE_MACHINE_TIMEOUT,
            logs: stateMachineLogs(stateMachineLogGroup),
            tracingEnabled: true,
        });

        // Open pipeline Lambda
        const allowedExtensions = ".e57,.las,.laz,.ply";
        const openPipelineFunction = buildOpenPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.assetAuxiliaryBucket,
            stateMachine,
            allowedExtensions,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.storageResources.eventBridge.orchestrationBus,
            stateMachineLogGroup,
            props.kmsKey
        );

        // VAMS execute Lambda
        const vamsExecuteFunction = buildVamsExecuteCoordinateTransformFunction(
            this,
            props.lambdaCommonBaseLayer,
            openPipelineFunction,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.kmsKey
        );

        this.pipelineVamsLambdaFunctionName = vamsExecuteFunction.functionName;

        // Auto-register with VAMS (V2 vamsSchema bundle -> V2 pipeline/workflow/template tables).
        if (
            props.config.app.pipelines.useConversionCoordinateTransform?.autoRegisterWithVAMS ===
            true
        ) {
            new VamsSchemaRegistration(this, "CoordinateTransformRegistration", {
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
                    "conversion",
                    "coordinateTransform",
                    "vamsSchema"
                ),
                resourceOverrides: { lambdaName: vamsExecuteFunction.functionName },
                idOverrides: {
                    pipelineId: "conversion-coordinate-transform",
                    workflowId: "conversion-coordinate-transform",
                },
                triggerEnabled:
                    props.config.app.pipelines.useConversionCoordinateTransform
                        ?.autoRegisterAutoTriggerOnFileUpload === true,
            });
        }

        // CDK Nag suppressions
        NagSuppressions.addResourceSuppressions(
            containerExecutionRole,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "ECS Containers require wildcard access to objects in asset buckets for coordinate transformation processing.",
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
                    reason: "ECS Containers require wildcard access to objects in asset buckets for coordinate transformation processing.",
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "Pipeline Lambda functions require access to S3 asset buckets and Step Functions for coordinate transformation.",
                },
                {
                    id: "AwsSolutions-IAM4",
                    reason: "Pipeline Lambda functions use the AWS managed AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole for CloudWatch logging and VPC networking.",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                    ],
                },
            ],
            true
        );

        addRoleDefaultPolicySuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/CoordTransformProcessing-StateMachine/Role/DefaultPolicy/Resource`,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "State machine default policy requires wildcard for Batch job submission and Lambda invocation.",
                    appliesTo: [
                        "Resource::*",
                        "Action::kms:GenerateDataKey*",
                        {
                            regex: "/^Resource::arn:<AWS::Partition>:batch:(?:[a-z0-9-]+|<AWS::Region>):(?:\\d{12}|<AWS::AccountId>):job-definition\\/\\*$/g",
                        },
                        { regex: "/^Resource::<.*Function.*.Arn>:.*$/g" },
                        { regex: "/^Action::s3:.*$/g" },
                    ],
                },
            ],
            true
        );
    }
}
