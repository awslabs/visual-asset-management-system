/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */
import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import { Duration, RemovalPolicy, Stack } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as ecr from "aws-cdk-lib/aws-ecr";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as logs from "aws-cdk-lib/aws-logs";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";
import * as tasks from "aws-cdk-lib/aws-stepfunctions-tasks";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { NagSuppressions } from "cdk-nag";
import * as path from "path";
import { storageResources } from "../../../../storage/storageBuilder-nestedStack";
import * as Config from "../../../../../../config/config";
import * as ServiceHelper from "../../../../../helper/service-helper";
import { Service } from "../../../../../helper/service-helper";
import * as s3AssetBuckets from "../../../../../helper/s3AssetBuckets";
import {
    NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
    addRoleDefaultPolicySuppressionsByPath,
    generateUniqueNameHash,
    grantExternalAssetBucketKmsKeys,
    requireTLSAndAdditionalPolicyAddToResourcePolicy,
} from "../../../../../helper/security";
import { stateMachineLogs } from "../../../../../helper/stateMachineLogging";
import { BatchGpuPipelineConstruct } from "../../../constructs/batch-gpu-pipeline";
import { StateTimeoutBatchSubmitJob } from "../../../constructs/stateTimeoutBatchSubmitJob";
import {
    VAMS_PIPELINE_TAG_VALUES,
    pipelineJobTags,
    suppressBatchJobTaggingNag,
} from "../../../constructs/pipelineJobTags";
import { VamsSchemaRegistration } from "../../../constructs/vamsSchemaRegistration-construct";
import {
    buildConstructPipelineFunction,
    buildOpenPipelineFunction,
    buildPipelineEndFunction,
    buildVamsExecutePointCloudLabelingPipelineFunction,
} from "../lambdaBuilder/pointCloudLabelingFunctions";

/**
 * Timeout chain. The registered pipeline's 14,400-second `taskTimeout` (vamsSchema/pipeline.json)
 * starts before the execution does, so the state machine ends one hour inside it. The Batch state's
 * own bound leaves 15 minutes for ConstructPipelineTask and PipelineEndTask (5-minute Lambdas each),
 * so a `States.Timeout` on the Batch state is caught and reaches pipelineEnd. The job's attempt
 * duration is shorter than the state bound, so the container's own failure path reports first.
 */
export const POINT_CLOUD_LABELING_BATCH_ATTEMPT_DURATION = Duration.hours(2);
/** Environment variable that carries the attempt duration, in seconds, into the container. */
export const POINT_CLOUD_LABELING_ATTEMPT_SECONDS_ENV = "PCL_ATTEMPT_TIMEOUT_SECONDS";
export const POINT_CLOUD_LABELING_STATE_MACHINE_TIMEOUT = Duration.hours(3);
export const POINT_CLOUD_LABELING_BATCH_STATE_TIMEOUT =
    POINT_CLOUD_LABELING_STATE_MACHINE_TIMEOUT.minus(Duration.minutes(15));

/** Input file extensions the pipeline accepts. */
const allowedInputFileExtensions = ".e57,.las,.laz,.ply";

/** Where the workflow stages a run's output below an asset bucket's prefix. */
const RUN_OUTPUT_KEY_PATTERN = "pipelines/*/*/output/*";

/**
 * Where the container writes viewer tiles in the auxiliary bucket: one folder per input file,
 * {databaseId}/{file key}/preview/PointCloudLabels/. The folder name is declared once on each side: the
 * container's viewer_tiles.FOLDER_NAME and the web package's POINT_CLOUD_LABELS_FOLDER.
 */
const VIEWER_TILES_KEY_PATTERN = "*/preview/PointCloudLabels/*";

/** Characters that would widen an IAM resource ARN or start a policy variable. */
const IAM_RESOURCE_UNSAFE_PATTERN = /[*?$]/;

export interface PointCloudLabelingConstructProps extends cdk.StackProps {
    config: Config.Config;
    storageResources: storageResources;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    lambdaCommonBaseLayer: LayerVersion;
    importGlobalPipelineWorkflowV2FunctionName: string;
    /** CodeBuild-built image. The tag travels with the repository so both sides name one image. */
    codeBuildImage?: { repository: ecr.IRepository; tag: string };
}

export class PointCloudLabelingConstruct extends Construct {
    public pipelineVamsLambdaFunctionName: string;

    constructor(parent: Construct, name: string, props: PointCloudLabelingConstructProps) {
        super(parent, name);

        const region = Stack.of(this).region;
        const account = Stack.of(this).account;
        const pcl = props.config.app.pipelines.usePointCloudLabeling;
        const kmsKey = props.storageResources.encryption.kmsKey;

        /**
         * Weights bucket. The deployer writes the weights file with their own credentials. No role
         * of this stack is granted a write or delete action on the bucket, so the pipeline can read
         * the weights and cannot replace them.
         */
        const configuredModels = Config.PCL_ARCHITECTURES.flatMap((architecture) => {
            const model = pcl.weights.models[architecture];
            return model && model.key !== "" ? [{ architecture, model }] : [];
        });
        for (const { architecture, model } of configuredModels) {
            // Input validation at the construct too: the key is placed in an IAM resource ARN, so a
            // wildcard character would widen the grant beyond the one object the deployer named.
            if (IAM_RESOURCE_UNSAFE_PATTERN.test(model.key)) {
                throw new Error(
                    `app.pipelines.usePointCloudLabeling.weights.models.${architecture}.key must not contain '*', '?' or '$'`
                );
            }
        }

        let weightsBucket: s3.IBucket;
        if (pcl.weights.existingBucketName !== "") {
            weightsBucket = s3.Bucket.fromBucketName(
                this,
                "PointCloudLabelingWeightsBucket",
                pcl.weights.existingBucketName
            );
        } else {
            // Imported by ARN so no grant CDK derives lands in the storage stack's key policy.
            const bucketKey = kmsKey
                ? kms.Key.fromKeyArn(this, "PointCloudLabelingWeightsKmsKeyRef", kmsKey.keyArn)
                : undefined;
            const created = new s3.Bucket(this, "PointCloudLabelingWeightsBucket", {
                encryption: bucketKey ? s3.BucketEncryption.KMS : s3.BucketEncryption.S3_MANAGED,
                encryptionKey: bucketKey,
                bucketKeyEnabled: bucketKey ? true : undefined,
                blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
                versioned: true,
                removalPolicy: RemovalPolicy.RETAIN,
            });
            requireTLSAndAdditionalPolicyAddToResourcePolicy(created, props.config);
            NagSuppressions.addResourceSuppressions(created, [
                {
                    id: "AwsSolutions-S1",
                    reason: "The weights bucket holds one deployer-supplied model file and receives no application writes. Server access logging would add a second bucket to hold the log of a bucket nothing writes to.",
                },
            ]);
            weightsBucket = created;
        }

        /**
         * IAM, least privilege. The job role is the process in the container, which runs a native
         * detector over user-uploaded point clouds. It reads input files, writes only the run's
         * output area, reads the configured weights objects and reports on the workflow callback.
         */
        const s3ReadActions = [
            "s3:GetObject",
            "s3:GetObjectVersion",
            "s3:ListBucket",
            "s3:GetBucketLocation",
        ];
        const s3WriteActions = ["s3:PutObject", "s3:AbortMultipartUpload"];

        const assetBucketStatements: iam.PolicyStatement[] = [];
        for (const record of s3AssetBuckets.getS3AssetBucketRecords()) {
            const prefix = record.prefix || "/";
            // {bucketArn}/{prefix}*, with any leading slash stripped so the separator after the
            // bucket ARN is always present (the root prefix yields {bucketArn}/*).
            const normalizedPrefix = prefix.endsWith("/") ? prefix : prefix + "/";
            const objectPrefix = normalizedPrefix.replace(/^\/+/, "");
            assetBucketStatements.push(
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: s3ReadActions,
                    resources: [
                        record.bucket.bucketArn,
                        `${record.bucket.bucketArn}/${objectPrefix}*`,
                    ],
                }),
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: s3WriteActions,
                    resources: [
                        `${record.bucket.bucketArn}/${objectPrefix}${RUN_OUTPUT_KEY_PATTERN}`,
                    ],
                })
            );
        }
        const assetBucketPolicy = new iam.PolicyDocument({ statements: assetBucketStatements });
        if (kmsKey) {
            // What S3 reads and writes need under the deployment key, on that key only: no grants, no key listing.
            assetBucketPolicy.addStatements(
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: ["kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"],
                    resources: [kmsKey.keyArn],
                })
            );
        }

        // Read of the configured weights objects only. No ListBucket, no write, no delete.
        const weightsPolicy = new iam.PolicyDocument({
            statements:
                configuredModels.length === 0
                    ? []
                    : [
                          new iam.PolicyStatement({
                              effect: iam.Effect.ALLOW,
                              actions: ["s3:GetObject", "s3:GetObjectVersion"],
                              resources: configuredModels.map(
                                  ({ model }) => `${weightsBucket.bucketArn}/${model.key}`
                              ),
                          }),
                      ],
        });

        // Viewer tiles: write only, only under the viewer tile folder of an input file. No read, no list,
        // no delete. The KMS statement of the asset bucket policy covers the auxiliary bucket's key.
        const viewerTilesPolicy = new iam.PolicyDocument({
            statements: [
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: s3WriteActions,
                    resources: [
                        `${props.storageResources.s3.assetAuxiliaryBucket.bucketArn}/${VIEWER_TILES_KEY_PATTERN}`,
                    ],
                }),
            ],
        });

        const stateCallbackPolicy = new iam.PolicyDocument({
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

        // Execution role: used by the ECS agent to pull the image and write the log stream.
        const containerExecutionRole = new iam.Role(this, "PointCloudLabelingExecutionRole", {
            assumedBy: Service("ECS_TASKS").Principal,
            managedPolicies: [
                iam.ManagedPolicy.fromAwsManagedPolicyName(
                    "service-role/AmazonECSTaskExecutionRolePolicy"
                ),
            ],
        });

        // Job role: no managed policy. Image pull and log writing belong to the execution role.
        const inlinePolicies: { [name: string]: iam.PolicyDocument } = {
            AssetBucketPolicy: assetBucketPolicy,
            ViewerTilesPolicy: viewerTilesPolicy,
            StateCallbackPolicy: stateCallbackPolicy,
        };
        if (configuredModels.length > 0) {
            inlinePolicies.WeightsReadPolicy = weightsPolicy;
        }
        const containerJobRole = new iam.Role(this, "PointCloudLabelingJobRole", {
            assumedBy: Service("ECS_TASKS").Principal,
            inlinePolicies,
        });
        // Customer-managed keys of external asset buckets (no-op when none are configured).
        grantExternalAssetBucketKmsKeys(containerJobRole);
        // Decrypt of the weights object when the weights bucket is the stack's own, encrypted with
        // the VAMS key. The asset-bucket policy above already carries the key statement.

        /**
         * Batch compute and job definition: one GPU per job, no privileged container, no device
         * list, and a work volume of the job's own at /tmp.
         */
        const jobDefinitionName = `PointCloudLabelingGpuJob-${
            props.config.name + "_" + props.config.app.baseStackName
        }`;
        const batchPipeline = new BatchGpuPipelineConstruct(
            this,
            "BatchPipeline_PointCloudLabeling",
            {
                vpc: props.vpc,
                subnets: props.pipelineSubnets,
                securityGroups: props.pipelineSecurityGroups,
                jobRole: containerJobRole,
                executionRole: containerExecutionRole,
                imageAssetPath: path.join(
                    "..",
                    "..",
                    "..",
                    "..",
                    "..",
                    "backendPipelines",
                    "analysis",
                    "pointCloudLabeling",
                    "container"
                ),
                dockerfileName: "Dockerfile.gpu",
                codeBuildImage: props.codeBuildImage,
                containerExecutionCommand: [
                    "/app/.venv/bin/python",
                    "-m",
                    "vams_pointcloud_labeling",
                ],
                batchJobDefinitionName: jobDefinitionName,
                enableWorkspaceVolume: true,
                vcpus: Config.PCL_JOB_VCPUS,
                memory: Config.PCL_JOB_MEMORY_MIB,
                retryAttempts: 1,
                timeoutSeconds: POINT_CLOUD_LABELING_BATCH_ATTEMPT_DURATION.toSeconds(),
                instanceTypes: [...pcl.instanceTypes],
                maxVCpus: pcl.maxVCpus,
                // Runtime variables are passed through Step Functions containerOverrides. The attempt
                // duration is also handed to the container so a run that cannot finish in it is
                // refused early, with a message, instead of ending at the Batch timeout (exit 143).
                additionalEnvironmentVariables: [
                    {
                        name: POINT_CLOUD_LABELING_ATTEMPT_SECONDS_ENV,
                        value: POINT_CLOUD_LABELING_BATCH_ATTEMPT_DURATION.toSeconds().toString(),
                    },
                ],
            }
        );

        /**
         * Deployer settings handed to the launch and construct functions.
         */
        const weightsConfig: { [architecture: string]: object } = {};
        for (const { architecture, model } of configuredModels) {
            weightsConfig[architecture] = {
                bucket: weightsBucket.bucketName,
                key: model.key,
                sha256: model.sha256,
                versionId: model.versionId,
            };
        }
        const deployer = {
            weightsJson: Stack.of(this).toJsonString(weightsConfig),
            allowNonCommercial:
                pcl.pretrainedCheckpoints.allowNonCommercial === true &&
                pcl.pretrainedCheckpoints.acceptNonCommercialLicenseTerms === true
                    ? "true"
                    : "false",
            maxInputBytes: String(pcl.maxInputFileBytes),
        };

        /**
         * SFN states
         */
        const constructPipelineFunction = buildConstructPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.pipelineSecurityGroups,
            deployer,
            kmsKey
        );
        const constructPipelineTask = new tasks.LambdaInvoke(this, "ConstructPipelineTask", {
            lambdaFunction: constructPipelineFunction,
            outputPath: "$.Payload",
        });

        const successState = new sfn.Succeed(this, "SuccessState", {
            comment: "Pipeline returned SUCCESS",
        });
        const failState = new sfn.Fail(this, "FailState", {
            causePath: sfn.JsonPath.stringAt("$.error.Cause"),
            errorPath: sfn.JsonPath.stringAt("$.error.Error"),
        });
        const endStatesChoice = new sfn.Choice(this, "EndStatesChoice")
            .when(sfn.Condition.isPresent("$.error"), failState)
            .otherwise(successState);

        const pipelineEndFunction = buildPipelineEndFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources.s3.assetAuxiliaryBucket,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.pipelineSecurityGroups,
            [batchPipeline.batchJobQueue.ref],
            kmsKey
        );

        // pipelineEnd is the single owner of the outer workflow callback, so both the success and
        // the failure path route through it.
        const pipelineEndTask = new tasks.LambdaInvoke(this, "PipelineEndTask", {
            lambdaFunction: pipelineEndFunction,
            inputPath: "$",
            outputPath: "$.Payload",
        }).next(endStatesChoice);

        const handleBatchError = new sfn.Pass(this, "HandlePointCloudLabelingBatchError", {
            resultPath: "$",
        }).next(pipelineEndTask);

        // ConstructPipelineTask is the first state, so a failure there ends the execution before
        // PipelineEndTask runs, and PipelineEndTask is the only state that reports on the parent
        // workflow's callback, which would then pend for its full task timeout. The handler reports
        // the errors it raises itself; this covers the failures where it never runs: the function
        // timeout, an out-of-memory kill, an import failure, or an invoke fault that exhausts the
        // task's service-exception retries. resultPath keeps the state and appends the error.
        const handleConstructPipelineError = new sfn.Pass(this, "HandleConstructPipelineError", {
            resultPath: "$",
        }).next(pipelineEndTask);
        constructPipelineTask.addCatch(handleConstructPipelineError, {
            resultPath: "$.error",
        });

        const batchJob = new StateTimeoutBatchSubmitJob(this, "PointCloudLabelingBatchJob", {
            stateTimeout: POINT_CLOUD_LABELING_BATCH_STATE_TIMEOUT,
            jobTags: pipelineJobTags(props.config, VAMS_PIPELINE_TAG_VALUES.pointCloudLabeling),
            jobName: sfn.JsonPath.stringAt("$.jobName"),
            jobDefinitionArn: batchPipeline.batchJobDefinition.attrJobDefinitionArn,
            jobQueueArn: batchPipeline.batchJobQueue.ref,
            containerOverrides: {
                command: [...sfn.JsonPath.listAt("$.definition")],
                environment: {
                    EXTERNAL_SFN_TASK_TOKEN: sfn.JsonPath.stringAt("$.externalSfnTaskToken"),
                    AWS_REGION: region,
                },
            },
            integrationPattern: sfn.IntegrationPattern.RUN_JOB,
            resultPath: "$.batchResult",
        })
            .addCatch(handleBatchError, { resultPath: "$.error" })
            .next(pipelineEndTask);

        const sfnPipelineDefinition = sfn.Chain.start(constructPipelineTask.next(batchJob));

        const stateMachineLogGroup = new logs.LogGroup(
            this,
            "PointCloudLabelingProcessing-StateMachineLogGroup",
            {
                logGroupName:
                    "/aws/vendedlogs/VAMSstateMachine-PointCloudLabelingPipeline" +
                    generateUniqueNameHash(
                        props.config.env.coreStackName,
                        props.config.env.account,
                        "PointCloudLabelingProcessing-StateMachineLogGroup",
                        10
                    ),
                encryptionKey: kmsKey,
                retention: logs.RetentionDays.ONE_YEAR,
                removalPolicy: RemovalPolicy.DESTROY,
            }
        );

        const pipelineStateMachine = new sfn.StateMachine(
            this,
            "PointCloudLabelingProcessing-StateMachine",
            {
                definitionBody: sfn.DefinitionBody.fromChainable(sfnPipelineDefinition),
                timeout: POINT_CLOUD_LABELING_STATE_MACHINE_TIMEOUT,
                logs: stateMachineLogs(stateMachineLogGroup),
                tracingEnabled: true,
            }
        );

        suppressBatchJobTaggingNag(pipelineStateMachine);
        // Stopping the state machine cancels the .sync Batch task, which needs TerminateJob. A job
        // id is generated at submit, so TerminateJob is scoped to jobs in this account and Region
        // (job/*, the narrowest ARN); DescribeJobs supports no resource-level permission.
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
         * Lambda functions
         */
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
            { jobDefinitionName },
            kmsKey
        );

        const vamsExecuteFunction = buildVamsExecutePointCloudLabelingPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources.s3.assetAuxiliaryBucket,
            openPipelineFunction,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            deployer,
            kmsKey
        );

        if (pcl.autoRegisterWithVAMS === true) {
            new VamsSchemaRegistration(this, "PointCloudLabelingRegistration", {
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
                    "analysis",
                    "pointCloudLabeling",
                    "vamsSchema"
                ),
                resourceOverrides: {
                    lambdaName: vamsExecuteFunction.functionName,
                },
                idOverrides: {
                    pipelineId: "analysis-point-cloud-labeling",
                    workflowId: "analysis-point-cloud-labeling",
                },
                triggerEnabled: pcl.autoRegisterAutoTriggerOnFileUpload === true,
            });
        }

        // The function name is published for the pipeline list. No export name: a cross-stack
        // export would block a later change to the function.
        new cdk.CfnOutput(this, "PointCloudLabelingLambdaExecutionFunctionName", {
            value: vamsExecuteFunction.functionName,
            description:
                "The Point Cloud Labeling pipeline Lambda function name to use in a VAMS pipeline",
        });
        this.pipelineVamsLambdaFunctionName = vamsExecuteFunction.functionName;

        /**
         * CDK Nag suppressions
         */
        NagSuppressions.addResourceSuppressions(
            containerExecutionRole,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "The execution role carries the AWS managed ECS task execution policy (image pull, log writing), whose resource wildcards AWS defines.",
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            containerJobRole,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "The container reads the input file of any asset in the registered asset buckets (the object is chosen per run, so the key is a wildcard under each bucket's asset prefix) and writes only under the output folders of the run area (pipelines/*/*/output/*) and, in the auxiliary bucket, only under an input file's viewer tile folder (*/preview/PointCloudLabels/*, put and abort-multipart only; the grant is bucket-wide over that one folder name by design, because IAM cannot name the per-run key, and the launch Lambda and the container bind the folder to the run's own input file); it has no write permission on asset files and no read, list or delete permission on the auxiliary bucket. The states:SendTask* actions are scoped to this account and Region because the callback handle is the run's own and its state machine ARN is not known when the role is created.",
                },
            ],
            true
        );

        const lambdaWildcardReason =
            "The pipeline Lambda functions read the asset buckets, whose object keys are chosen per run, and their default policies carry the KMS data-key wildcard and the Lambda version suffix the CDK grants add. Each function has the narrowest resource its action supports.";
        for (const functionName of [
            "openPipeline",
            "constructPipeline",
            "pipelineEnd",
            "vamsExecutePointCloudLabelingPipeline",
        ]) {
            NagSuppressions.addResourceSuppressionsByPath(
                Stack.of(this),
                `/${this.toString()}/${functionName}/ServiceRole/Resource`,
                [
                    {
                        id: "AwsSolutions-IAM4",
                        reason: `${functionName} uses the AWS managed AWSLambdaBasicExecutionRole and AWSLambdaVPCAccessExecutionRole for CloudWatch logging and VPC networking.`,
                        appliesTo: [
                            "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole",
                            "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                        ],
                    },
                    {
                        id: "AwsSolutions-IAM5",
                        reason: lambdaWildcardReason,
                        appliesTo: ["Resource::*"],
                    },
                ],
                true
            );
        }
        for (const functionName of [
            "openPipeline",
            "pipelineEnd",
            "vamsExecutePointCloudLabelingPipeline",
        ]) {
            addRoleDefaultPolicySuppressionsByPath(
                Stack.of(this),
                `/${this.toString()}/${functionName}/ServiceRole/DefaultPolicy/Resource`,
                [
                    {
                        id: "AwsSolutions-IAM5",
                        reason: lambdaWildcardReason,
                        appliesTo: [
                            "Resource::*",
                            "Action::kms:GenerateDataKey*",
                            { regex: "/^Resource::<.*Function.*.Arn>:.*$/g" },
                            { regex: "/^Action::s3:.*$/g" },
                        ],
                    },
                ],
                true
            );
        }

        addRoleDefaultPolicySuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/PointCloudLabelingProcessing-StateMachine/Role/DefaultPolicy/Resource`,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "A Batch job id is generated at submit time, so the job this state machine terminates cannot be named at synthesis: TerminateJob is scoped to job/* in this account and Region, and batch:DescribeJobs supports no resource-level permission. The default policy also carries the KMS data-key wildcard, the Lambda version suffix and the job-definition wildcard the CDK integration grants add.",
                    appliesTo: [
                        "Resource::*",
                        "Action::kms:GenerateDataKey*",
                        {
                            regex: "/^Resource::arn:<AWS::Partition>:batch:(?:[a-z0-9-]+|<AWS::Region>):(?:\\d{12}|<AWS::AccountId>):job-definition\\/\\*$/g",
                        },
                        { regex: "/^Resource::arn:.*:batch:.*:job/\\*$/g" },
                        { regex: "/^Resource::<.*Function.*.Arn>:.*$/g" },
                        { regex: "/^Action::s3:.*$/g" },
                    ],
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/BatchPipeline_PointCloudLabeling/BatchInstanceRole/Resource`,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "The ECS instance role of an EC2 Batch compute environment requires the AmazonEC2ContainerServiceforEC2Role managed policy.",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AmazonEC2ContainerServiceforEC2Role",
                    ],
                },
            ],
            true
        );
    }
}
