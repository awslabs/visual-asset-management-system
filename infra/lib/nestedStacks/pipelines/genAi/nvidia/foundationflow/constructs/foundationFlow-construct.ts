/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */
import { storageResources } from "../../../../../storage/storageBuilder-nestedStack";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as efs from "aws-cdk-lib/aws-efs";
import * as logs from "aws-cdk-lib/aws-logs";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";
import * as tasks from "aws-cdk-lib/aws-stepfunctions-tasks";
import * as iam from "aws-cdk-lib/aws-iam";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as ecs from "aws-cdk-lib/aws-ecs";
import * as batch from "aws-cdk-lib/aws-batch";
import * as path from "path";
import * as cdk from "aws-cdk-lib";
import { Duration, Stack, RemovalPolicy } from "aws-cdk-lib";
import { Construct } from "constructs";
import {
    buildConstructFoundationFlowPipelineFunction,
    buildOpenFoundationFlowPipelineFunction,
    buildVamsExecuteFoundationFlowPipelineFunction,
    buildFoundationFlowPipelineEndFunction,
} from "../lambdaBuilder/foundationFlowFunctions";
import { NagSuppressions } from "cdk-nag";
import { CfnOutput } from "aws-cdk-lib";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { Service } from "../../../../../../helper/service-helper";
import { jobDefinitionNameFromRef } from "../../../../../../helper/batchJobLogGroup";
import * as s3AssetBuckets from "../../../../../../helper/s3AssetBuckets";
import * as Config from "../../../../../../../config/config";
import {
    NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
    generateUniqueNameHash,
    grantExternalAssetBucketKmsKeys,
    kmsKeyPolicyStatementGenerator,
    suppressCdkNagEcrAuthTokenWildcard,
    addRoleDefaultPolicySuppressionsByPath,
    addIamNagSuppressions,
    tagRuntimeBucketAccess,
} from "../../../../../../helper/security";
import { VamsSchemaRegistration } from "../../../../constructs/vamsSchemaRegistration-construct";
import {
    pipelineJobTags,
    suppressBatchJobTaggingNag,
    TaggedBatchSubmitJob,
    VAMS_PIPELINE_TAG_VALUES,
} from "../../../../constructs/pipelineJobTags";
import { requireHuggingFaceTokenSecret } from "../../customResources/huggingFaceTokenSecret";
import { NVIDIA_BATCH_ATTEMPT_DURATION, NVIDIA_HF_CACHE_STALE_ENV } from "../../hfCacheStale";
import { DockerImageAsset, Platform } from "aws-cdk-lib/aws-ecr-assets";
import { stateMachineLogs } from "../../../../../../helper/stateMachineLogging";

/** The pipeline and workflow id the bundle registers under. */
export const FOUNDATIONFLOW_PIPELINE_ID = "nvidia-foundationflow-v1";

/**
 * The input extensions openPipeline accepts: a `.zip` bundle (a frame pair or a sequence) and the
 * loose files of the five-file template (RGB images, depth images or arrays, intrinsics text or JSON).
 * Keep in step with the bundle's `inputFileFilters`, its templates and openPipeline.py's own default.
 */
export const FOUNDATIONFLOW_ALLOWED_INPUT_EXTENSIONS = ".zip,.png,.jpg,.jpeg,.npy,.txt,.json";

export interface FoundationFlowConstructProps extends cdk.StackProps {
    config: Config.Config;
    storageResources: storageResources;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    lambdaCommonBaseLayer: LayerVersion;
    importGlobalPipelineWorkflowV2FunctionName: string;
    // From the FoundationFlow common construct:
    modelCacheBucket: s3.Bucket;
    efsFileSystem: efs.FileSystem;
    efsSecurityGroup: ec2.SecurityGroup;
    // Optional: CodeBuild-built image URI from ECR (bypasses the local Docker build)
    codeBuildImageUri?: string;
}

/**
 * FoundationFlowConstruct
 *
 * Creates the resources of the NVIDIA FoundationFlow scene-flow pipeline: dense metric 3D motion
 * between two RGB-D frames, run on a frame-pair or sequence bundle stored in an asset.
 * FoundationFlow is an NVIDIA Isaac research model under the NVIDIA License (non-commercial research
 * or evaluation use only). Its nested stack (`foundationFlowBuilder-nestedStack.ts`) gives it its own
 * model cache bucket, EFS file system and image build.
 *
 * Creates its Batch compute environment (scales to zero, one GPU per job), job definition, state
 * machine and Lambda functions.
 */
export class FoundationFlowConstruct extends Construct {
    public pipelineFoundationFlowV1VamsLambdaFunctionName?: string;

    constructor(parent: Construct, name: string, props: FoundationFlowConstructProps) {
        super(parent, name);

        const region = Stack.of(this).region;
        const modelConfig = props.config.app.pipelines.useNvidiaFoundationFlow;
        const modelKey = "foundationFlowV1";

        const modelCacheBucket = props.modelCacheBucket;
        const sharedEfs = props.efsFileSystem;
        const nfsSecurityGroup = props.efsSecurityGroup;

        /**
         * Hugging Face token in Secrets Manager, injected by AWS Batch so it is never an environment
         * value or part of the template. The token's account must also have accepted the
         * nvidia/FoundationFlow licence gate on Hugging Face.
         */
        const hfToken = requireHuggingFaceTokenSecret(this, "useNvidiaFoundationFlow", {
            secretId: "FoundationFlowHfTokenSecret", // pragma: allowlist secret - constant, a CDK construct id, not a secret
            populateId: "FoundationFlowHfTokenSecretPopulate",
            description:
                "HuggingFace API token for downloading the NVIDIA FoundationFlow checkpoint",
            literalToken: modelConfig.huggingFaceToken,
            secretArn: modelConfig.huggingFaceTokenSecretArn,
            kmsKeyArn: props.storageResources.encryption.kmsKey?.keyArn,
        });
        const hfTokenSecret = hfToken.secret;

        /**
         * Container image: the CodeBuild-built image when useNvidiaFoundationFlow.useCodeBuild is on,
         * otherwise a DockerImageAsset built by the deploying host.
         */
        let containerImage: DockerImageAsset | undefined;
        if (!props.codeBuildImageUri) {
            containerImage = new DockerImageAsset(this, "FoundationFlowContainerImage", {
                directory: path.join(
                    __dirname,
                    "../../../../../../../../backendPipelines/genAi/nvidia/foundationflow/container"
                ),
                platform: Platform.LINUX_AMD64,
            });
        }

        /**
         * IAM policies of the Batch container roles. Pipelines may read every asset bucket; the
         * container writes only to the output paths of its run.
         */
        const inputBucketPolicy = new iam.PolicyDocument({
            statements: [
                ...s3AssetBuckets.getS3AssetBucketRecords().map((record) => {
                    const prefix = record.prefix || "/";
                    const normalizedPrefix = prefix.endsWith("/") ? prefix : prefix + "/";
                    const objectPrefix = normalizedPrefix.replace(/^\/+/, "");
                    return new iam.PolicyStatement({
                        effect: iam.Effect.ALLOW,
                        actions: [
                            "s3:PutObject",
                            "s3:GetObject",
                            "s3:ListBucket",
                            "s3:GetObjectVersion",
                        ],
                        resources: [
                            record.bucket.bucketArn,
                            `${record.bucket.bucketArn}/${objectPrefix}*`,
                        ],
                    });
                }),
                // Model cache bucket: the checkpoint's backup under its own prefix. The pipeline never
                // deletes from it: a cached copy whose SHA-256 does not match is overwritten.
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: ["s3:PutObject", "s3:GetObject", "s3:ListBucket"],
                    resources: [modelCacheBucket.bucketArn, `${modelCacheBucket.bucketArn}/*`],
                }),
            ],
        });

        const outputBucketPolicy = new iam.PolicyDocument({
            statements: [
                new iam.PolicyStatement({
                    actions: ["s3:GetObject", "s3:PutObject"],
                    resources: [`${props.storageResources.s3.assetAuxiliaryBucket.bucketArn}/*`],
                }),
                new iam.PolicyStatement({
                    actions: ["s3:ListBucket"],
                    resources: [props.storageResources.s3.assetAuxiliaryBucket.bucketArn],
                }),
            ],
        });

        if (props.storageResources.encryption.kmsKey) {
            inputBucketPolicy.addStatements(
                kmsKeyPolicyStatementGenerator(props.storageResources.encryption.kmsKey)
            );
            outputBucketPolicy.addStatements(
                kmsKeyPolicyStatementGenerator(props.storageResources.encryption.kmsKey)
            );
        }

        // The execution role pulls the image, writes the job's logs and reads the token secret. It
        // needs no bucket access; with the CMK on it may decrypt with the deployment key (the
        // CodeBuild image repository and the token secret are encrypted with it).
        const executionRolePolicy = new iam.PolicyDocument();
        if (props.storageResources.encryption.kmsKey) {
            executionRolePolicy.addStatements(
                kmsKeyPolicyStatementGenerator(props.storageResources.encryption.kmsKey)
            );
        }
        const containerExecutionRole = new iam.Role(this, "FoundationFlowContainerExecutionRole", {
            assumedBy: Service("ECS_TASKS").Principal,
            ...(props.storageResources.encryption.kmsKey
                ? { inlinePolicies: { KmsKeyPolicy: executionRolePolicy } }
                : {}),
            managedPolicies: [
                iam.ManagedPolicy.fromAwsManagedPolicyName(
                    "service-role/AmazonECSTaskExecutionRolePolicy"
                ),
            ],
        });
        hfToken.grantRead(containerExecutionRole);

        const efsClientPolicy = new iam.PolicyDocument({
            statements: [
                new iam.PolicyStatement({
                    actions: ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite"],
                    resources: [sharedEfs.fileSystemArn],
                }),
            ],
        });

        const containerJobRole = new iam.Role(this, "FoundationFlowContainerJobRole", {
            assumedBy: Service("ECS_TASKS").Principal,
            inlinePolicies: {
                InputBucketPolicy: inputBucketPolicy,
                OutputBucketPolicy: outputBucketPolicy,
                EfsClientPolicy: efsClientPolicy,
            },
        });

        // External asset bucket customer managed keys (no-op when none are configured)
        grantExternalAssetBucketKmsKeys(containerJobRole);
        tagRuntimeBucketAccess(containerJobRole, "read");

        /**
         * Batch compute environment: single-GPU instances, scaled to zero between jobs.
         */
        const instanceRole = new iam.Role(this, "FoundationFlowBatchInstanceRole", {
            assumedBy: Service("EC2").Principal,
            managedPolicies: [
                iam.ManagedPolicy.fromAwsManagedPolicyName(
                    "service-role/AmazonEC2ContainerServiceforEC2Role"
                ),
            ],
        });

        const instanceProfile = new iam.CfnInstanceProfile(
            this,
            "FoundationFlowBatchInstanceProfile",
            { roles: [instanceRole.roleName] }
        );

        // Egress limited to HTTPS (Amazon ECR, Amazon S3 through the gateway endpoint, Amazon
        // CloudWatch Logs, Amazon ECS, and Hugging Face through the NAT gateway on a cache miss) and NFS
        // to the shared EFS file system. The Amazon-provided DNS resolver, instance metadata and time
        // sync are not filtered by security groups.
        const batchSecurityGroup = new ec2.SecurityGroup(this, "FoundationFlowBatchSecurityGroup", {
            vpc: props.vpc,
            description:
                "Security group for the NVIDIA FoundationFlow Batch compute environment: HTTPS and NFS egress only",
            allowAllOutbound: false,
        });
        batchSecurityGroup.addEgressRule(
            ec2.Peer.anyIpv4(),
            ec2.Port.tcp(443),
            "HTTPS to AWS service endpoints and the Hugging Face checkpoint download"
        );
        batchSecurityGroup.addEgressRule(
            nfsSecurityGroup,
            ec2.Port.tcp(2049),
            "NFS to the shared model cache file system"
        );
        nfsSecurityGroup.addIngressRule(
            batchSecurityGroup,
            ec2.Port.tcp(2049),
            "Allow NFS from NVIDIA FoundationFlow Batch compute to EFS"
        );

        // Mount the shared model cache on each instance and give it to the container user (uid 10000)
        const userData = `MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="==MYBOUNDARY=="

--==MYBOUNDARY==
Content-Type: text/x-shellscript; charset="us-ascii"

#!/bin/bash
yum install -y amazon-efs-utils
mkdir -p /mnt/efs/foundationflow-models
mount -t efs -o tls ${sharedEfs.fileSystemId}:/ /mnt/efs/foundationflow-models
echo "${sharedEfs.fileSystemId}:/ /mnt/efs/foundationflow-models efs _netdev,tls 0 0" >> /etc/fstab
chown -R 10000:10000 /mnt/efs/foundationflow-models

--==MYBOUNDARY==--
`;

        const launchTemplate = new ec2.CfnLaunchTemplate(
            this,
            "FoundationFlowBatchLaunchTemplate",
            {
                launchTemplateData: {
                    blockDeviceMappings: [
                        {
                            deviceName: "/dev/xvda",
                            ebs: {
                                // The image is a few GB and the checkpoint lives on EFS and S3; the
                                // rest holds the extracted bundle (a sequence bundle may be tens of GB).
                                volumeSize: 100,
                                volumeType: "gp3",
                                encrypted: true,
                                deleteOnTermination: true,
                            },
                        },
                    ],
                    // Fn.base64, not Buffer.from(): the script carries the EFS file system id as a
                    // CDK token, which must resolve before it is encoded.
                    userData: cdk.Fn.base64(userData),
                    tagSpecifications: [
                        {
                            resourceType: "instance",
                            tags: [{ key: "Name", value: "VAMS-FoundationFlow-Batch" }],
                        },
                    ],
                },
            }
        );

        const batchEnvironment = new batch.CfnComputeEnvironment(
            this,
            "FoundationFlowGpuComputeEnv",
            {
                type: "MANAGED",
                state: "ENABLED",
                // No serviceRole (the Batch service-linked role), a progressive allocation strategy,
                // updateToLatestImageVersion and replaceComputeEnvironment false: together they let
                // CloudFormation update this environment in place, as the other GPU pipelines do.
                replaceComputeEnvironment: false,
                computeResources: {
                    type: "EC2",
                    allocationStrategy: "BEST_FIT_PROGRESSIVE",
                    updateToLatestImageVersion: true,
                    // Always scales to zero: the block has no warm-instance option.
                    minvCpus: 0,
                    maxvCpus: modelConfig.maxVCpus * 2,
                    desiredvCpus: 0,
                    instanceTypes: modelConfig.instanceTypes,
                    ec2Configuration: [{ imageType: "ECS_AL2023_NVIDIA" }],
                    subnets: props.pipelineSubnets.map((subnet) => subnet.subnetId),
                    securityGroupIds: [batchSecurityGroup.securityGroupId],
                    instanceRole: instanceProfile.attrArn,
                    launchTemplate: {
                        launchTemplateId: launchTemplate.ref,
                        // Pinned to the template's own latest version, so a new template version is a
                        // change to the environment and reaches new instances.
                        version: launchTemplate.attrLatestVersionNumber,
                    },
                },
            }
        );

        const batchJobQueue = new batch.CfnJobQueue(this, "FoundationFlowBatchJobQueue", {
            state: "ENABLED",
            priority: 1,
            computeEnvironmentOrder: [{ order: 1, computeEnvironment: batchEnvironment.ref }],
        });

        let containerImageName: string;
        if (props.codeBuildImageUri) {
            containerImageName = props.codeBuildImageUri;
        } else {
            const tempTaskDef = new ecs.TaskDefinition(this, "FoundationFlowTempTaskDef", {
                compatibility: ecs.Compatibility.EC2,
            });
            const container = tempTaskDef.addContainer("FoundationFlowContainer", {
                image: ecs.ContainerImage.fromDockerImageAsset(containerImage!),
                memoryLimitMiB: 1024,
                logging: ecs.LogDrivers.awsLogs({ streamPrefix: "batch-foundationflow-temp" }),
            });
            suppressCdkNagEcrAuthTokenWildcard(tempTaskDef);
            containerImageName = container.imageName;
        }

        /**
         * Batch job definition: one GPU from the resource requirement (not privileged, no device list),
         * the token from the secret, the shared model cache mounted from the instance.
         */
        const batchJobDefinition = new batch.CfnJobDefinition(this, `BatchJobDef-${modelKey}`, {
            type: "container",
            containerProperties: {
                image: containerImageName,
                // One pair job's reservation; getConfig() refuses an instance type too small for it.
                vcpus: Config.FOUNDATIONFLOW_JOB_VCPUS,
                memory: Config.FOUNDATIONFLOW_JOB_MEMORY_MIB,
                jobRoleArn: containerJobRole.roleArn,
                executionRoleArn: containerExecutionRole.roleArn,
                command: ["python", "__main__.py"],
                resourceRequirements: [
                    { type: "GPU", value: String(Config.FOUNDATIONFLOW_JOB_GPUS) },
                ],
                linuxParameters: { sharedMemorySize: 8192 },
                environment: [
                    { name: "MODEL_TYPE", value: "foundationflow" },
                    { name: "AWS_REGION", value: region },
                    { name: "S3_MODEL_BUCKET", value: modelCacheBucket.bucketName },
                    { name: "NVIDIA_DRIVER_CAPABILITIES", value: "compute,utility" },
                    NVIDIA_HF_CACHE_STALE_ENV,
                ],
                secrets: [{ name: "HF_TOKEN", valueFrom: hfTokenSecret.secretArn }],
                mountPoints: [
                    {
                        sourceVolume: "foundationflow-models",
                        containerPath: "/mnt/efs/foundationflow-models",
                        readOnly: false,
                    },
                ],
                volumes: [
                    {
                        name: "foundationflow-models",
                        host: { sourcePath: "/mnt/efs/foundationflow-models" },
                    },
                ],
            },
            retryStrategy: { attempts: 1 },
            timeout: { attemptDurationSeconds: NVIDIA_BATCH_ATTEMPT_DURATION.toSeconds() },
        });

        /**
         * Lambda functions shared by the state machine
         */
        const constructPipelineFunction = buildConstructFoundationFlowPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.pipelineSecurityGroups,
            props.storageResources.encryption.kmsKey
        );

        const pipelineEndFunction = buildFoundationFlowPipelineEndFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources.s3.assetAuxiliaryBucket,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.pipelineSecurityGroups,
            props.storageResources.encryption.kmsKey
        );

        /**
         * State machine: construct the job definition, run the Batch job, end. Every failure route
         * reaches PipelineEnd, the state that resolves the workflow's task token.
         */
        const successState = new sfn.Succeed(this, `SuccessState-${modelKey}`, {
            comment: "NVIDIA FoundationFlow pipeline returned SUCCESS",
        });
        const failState = new sfn.Fail(this, `FailState-${modelKey}`, {
            causePath: sfn.JsonPath.stringAt("$.error.Cause"),
            errorPath: sfn.JsonPath.stringAt("$.error.Error"),
        });
        const endStatesChoice = new sfn.Choice(this, `EndStatesChoice-${modelKey}`)
            .when(sfn.Condition.isPresent("$.error"), failState)
            .otherwise(successState);

        const pipeLineEndTask = new tasks.LambdaInvoke(this, `PipelineEndTask-${modelKey}`, {
            lambdaFunction: pipelineEndFunction,
            inputPath: "$",
            outputPath: "$.Payload",
        }).next(endStatesChoice);

        const handleBatchError = new sfn.Pass(this, `HandleBatchError-${modelKey}`, {
            resultPath: "$",
        }).next(pipeLineEndTask);

        const handleConstructPipelineError = new sfn.Pass(
            this,
            `HandleConstructPipelineError-${modelKey}`,
            { resultPath: "$" }
        ).next(pipeLineEndTask);

        const constructPipelineTask = new tasks.LambdaInvoke(
            this,
            `ConstructPipelineTask-${modelKey}`,
            { lambdaFunction: constructPipelineFunction, outputPath: "$.Payload" }
        ).addCatch(handleConstructPipelineError, { resultPath: "$.error" });

        const batchJob = new TaggedBatchSubmitJob(this, `FoundationFlowBatchJob-${modelKey}`, {
            jobTags: pipelineJobTags(props.config, VAMS_PIPELINE_TAG_VALUES.nvidiaFoundationFlow),
            jobName: sfn.JsonPath.stringAt("$.jobName"),
            jobDefinitionArn: batchJobDefinition.attrJobDefinitionArn,
            jobQueueArn: batchJobQueue.ref,
            containerOverrides: {
                command: [...sfn.JsonPath.listAt("$.definition")],
                environment: {
                    AWS_REGION: region,
                    S3_MODEL_BUCKET: modelCacheBucket.bucketName,
                },
            },
            integrationPattern: sfn.IntegrationPattern.RUN_JOB,
            resultPath: "$.batchResult",
        })
            .addCatch(handleBatchError, { resultPath: "$.error" })
            .next(pipeLineEndTask);

        const sfnDefinition = sfn.Chain.start(constructPipelineTask.next(batchJob));

        const stateMachineLogGroup = new logs.LogGroup(
            this,
            `FoundationFlow-${modelKey}-LogGroup`,
            {
                logGroupName:
                    `/aws/vendedlogs/VAMSstateMachine-FoundationFlow-${modelKey}` +
                    generateUniqueNameHash(
                        props.config.env.coreStackName,
                        props.config.env.account,
                        `FoundationFlowStack-${modelKey}-StateMachineLogGroup`,
                        10
                    ),
                encryptionKey: props.storageResources.encryption.kmsKey,
                retention: logs.RetentionDays.ONE_YEAR,
                removalPolicy: RemovalPolicy.DESTROY,
            }
        );

        const pipelineStateMachine = new sfn.StateMachine(
            this,
            `FoundationFlow-${modelKey}-StateMachine`,
            {
                definitionBody: sfn.DefinitionBody.fromChainable(sfnDefinition),
                // Envelopes the Batch attempt (NVIDIA_BATCH_ATTEMPT_DURATION) so a long job reaches its
                // own failure path and the task-token callback.
                timeout: Duration.hours(9),
                logs: stateMachineLogs(stateMachineLogGroup),
                tracingEnabled: true,
            }
        );

        suppressBatchJobTaggingNag(pipelineStateMachine);
        // The Batch `.sync` integration polls the submitted job and cancels it when the execution
        // stops. Batch job ids are generated at run time with no name pattern to scope on.
        pipelineStateMachine.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["batch:DescribeJobs", "batch:TerminateJob"],
                resources: ["*"],
            })
        );

        const openPipelineFunction = buildOpenFoundationFlowPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources.s3.assetAuxiliaryBucket,
            pipelineStateMachine,
            FOUNDATIONFLOW_ALLOWED_INPUT_EXTENSIONS,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.storageResources.eventBridge.orchestrationBus,
            stateMachineLogGroup,
            {
                jobDefinitionName: jobDefinitionNameFromRef(batchJobDefinition.ref),
                batchStateName: batchJob.startState.stateId,
            },
            props.storageResources.encryption.kmsKey
        );

        const vamsExecuteFunction = buildVamsExecuteFoundationFlowPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            openPipelineFunction,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.storageResources.encryption.kmsKey
        );

        if (modelConfig.autoRegisterWithVAMS === true) {
            new VamsSchemaRegistration(this, `FoundationFlow-${modelKey}-Registration`, {
                importFunctionName: props.importGlobalPipelineWorkflowV2FunctionName,
                artefactsBucket: props.storageResources.s3.artefactsBucket,
                vamsSchemaDir: path.join(
                    __dirname,
                    "../../../../../../../../backendPipelines/genAi/nvidia/foundationflow/vamsSchema/foundationflow-v1"
                ),
                resourceOverrides: {
                    lambdaName: vamsExecuteFunction.functionName,
                },
                idOverrides: {
                    pipelineId: FOUNDATIONFLOW_PIPELINE_ID,
                    workflowId: FOUNDATIONFLOW_PIPELINE_ID,
                },
                triggerEnabled: (modelConfig.autoTriggerOnFileExtensionsUpload || "") !== "",
            });
        }

        this.pipelineFoundationFlowV1VamsLambdaFunctionName = vamsExecuteFunction.functionName;

        new CfnOutput(this, "FoundationFlowV1LambdaFunctionName", {
            value: vamsExecuteFunction.functionName,
            description:
                "The NVIDIA FoundationFlow Pipeline Lambda Function Name to use in a VAMS Pipeline",
        });

        /**
         * CDK Nag suppressions
         */
        const nagReason =
            "Intended Solution. The NVIDIA FoundationFlow pipeline lambda functions need access to the VAMS asset buckets to read the input bundle and to the auxiliary bucket for run files.";

        addIamNagSuppressions(this, [
            {
                id: "AwsSolutions-IAM5",
                reason: nagReason,
                appliesTo: [{ regex: "/^Resource::.*openPipeline/ServiceRole/.*/g" }],
            },
            {
                id: "AwsSolutions-IAM5",
                reason: nagReason,
                appliesTo: [{ regex: "/^Resource::.*FoundationFlow.*StateMachine/Role/.*/g" }],
            },
            {
                id: "AwsSolutions-IAM5",
                reason: nagReason,
                appliesTo: [{ regex: "/^Resource::.*pipelineEnd/ServiceRole/.*/g" }],
            },
            {
                id: "AwsSolutions-IAM5",
                reason: nagReason,
                appliesTo: [
                    { regex: "/^Resource::.*vamsExecuteFoundationFlowPipeline/ServiceRole/.*/g" },
                ],
            },
        ]);

        addIamNagSuppressions(containerExecutionRole, [
            {
                id: "AwsSolutions-IAM4",
                reason: NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
            },
            {
                id: "AwsSolutions-IAM5",
                reason: "The ECS task execution role pulls the FoundationFlow image from Amazon ECR, whose authorization token action has no resource scope, and writes the job's logs",
            },
        ]);

        addIamNagSuppressions(containerJobRole, [
            {
                id: "AwsSolutions-IAM5",
                reason: "The FoundationFlow container reads its input bundle from the asset buckets (any object under each bucket's VAMS prefix, since inputs are chosen at run time), writes its outputs to the run's output paths, and keeps the checkpoint under its own prefix in the model cache bucket",
            },
        ]);

        addIamNagSuppressions(instanceRole, [
            {
                id: "AwsSolutions-IAM4",
                reason: "The ECS Instance Role for EC2 Batch Compute Environment requires AmazonEC2ContainerServiceforEC2Role managed policy",
            },
        ]);

        addRoleDefaultPolicySuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/FoundationFlow-${modelKey}-StateMachine/Role/DefaultPolicy/Resource`,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "The FoundationFlow state machine's default policy holds the wildcards the Batch .sync integration needs (job ids are generated at run time) and the Lambda invoke and KMS data-key grants CDK adds",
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
                    reason: "constructPipeline uses default policy that contains wildcard",
                    appliesTo: ["Resource::*"],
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
