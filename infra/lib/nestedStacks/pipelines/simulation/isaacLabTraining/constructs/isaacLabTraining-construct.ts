/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import * as cdk from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as ecs from "aws-cdk-lib/aws-ecs";
import * as ecr from "aws-cdk-lib/aws-ecr";
import * as batch from "aws-cdk-lib/aws-batch";
import * as efs from "aws-cdk-lib/aws-efs";
import * as iam from "aws-cdk-lib/aws-iam";
import * as logs from "aws-cdk-lib/aws-logs";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";
import * as tasks from "aws-cdk-lib/aws-stepfunctions-tasks";
import * as cr from "aws-cdk-lib/custom-resources";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { DockerImageAsset, Platform } from "aws-cdk-lib/aws-ecr-assets";
import { storageResources } from "../../../../storage/storageBuilder-nestedStack";
import { IsaacLabTrainingFunctions } from "../lambdaBuilder/isaacLabTrainingFunctions";
import * as Config from "../../../../../../config/config";
import * as s3AssetBuckets from "../../../../../helper/s3AssetBuckets";
import {
    generateUniqueNameHash,
    grantExternalAssetBucketKmsKeys,
    tagRuntimeBucketAccess,
} from "../../../../../helper/security";
import * as ServiceHelper from "../../../../../helper/service-helper";
import { VamsSchemaRegistration } from "../../../constructs/vamsSchemaRegistration-construct";
import {
    configureLambdaBatchJobTagging,
    pipelineJobTags,
    VAMS_PIPELINE_TAG_VALUES,
} from "../../../constructs/pipelineJobTags";
import { NagSuppressions } from "cdk-nag";
import {
    GPU_CONTAINER_UID,
    GPU_CONTAINER_GID,
} from "../../../genAi/nvidia/cosmos/constructs/gpuContainerUser";
import * as path from "path";
import { stateMachineLogs } from "../../../../../helper/stateMachineLogging";
import { vamsAwsCustomResource } from "../../../../../helper/customResourceRole";

export interface IsaacLabTrainingConstructProps {
    config: Config.Config;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[]; // Private subnets for compute (with NAT Gateway for internet access)
    pipelineSubnetsIsolated: ec2.ISubnet[]; // Isolated subnets for EFS (no internet needed)
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    importGlobalPipelineWorkflowV2FunctionName: string;
    // Optional: CodeBuild-built image in ECR (bypasses local Docker build). Passing the
    // repository (rather than a URI string) lets the Batch container definition auto-grant the
    // execution role ECR pull + ecr:GetAuthorizationToken permissions.
    codeBuildImage?: { repository: ecr.IRepository; tag: string };
}

export class IsaacLabTrainingConstruct extends Construct {
    public pipelineVamsLambdaFunctionName: string;

    constructor(scope: Construct, id: string, props: IsaacLabTrainingConstructProps) {
        super(scope, id);

        const account = cdk.Stack.of(this).account;
        const region = cdk.Stack.of(this).region;

        // Note: ECR pull-through cache is NOT supported for NVIDIA NGC (nvcr.io)
        // Supported upstream registries: ECR Public, Kubernetes, Quay, Docker Hub, Azure, GitHub, GitLab
        // For faster Batch job startup, consider:
        // 1. Pre-baking the image into a custom AMI
        // 2. Keeping warm instances (minvCpus > 0)
        // 3. Using larger EBS volumes with Docker layer caching

        // Container image resolution.
        // If a CodeBuild-built ECR repository is provided, use that directly,
        // which avoids slow local Docker builds of the large Isaac Lab GPU image.
        // Otherwise, fall back to building and pushing the container to ECR using CDK DockerImageAsset.
        // ACCEPT_EULA must be set to true in config.json to accept the NVIDIA Software License Agreement
        // See: https://docs.nvidia.com/ngc/gpu-cloud/ngc-catalog-user-guide/index.html#ngc-software-license
        let containerImageRef: ecs.ContainerImage;
        if (props.codeBuildImage) {
            // Use CodeBuild-built image from ECR. fromEcrRepository grants the Batch execution
            // role ECR pull + ecr:GetAuthorizationToken permissions (fromRegistry does not).
            containerImageRef = ecs.ContainerImage.fromEcrRepository(
                props.codeBuildImage.repository,
                props.codeBuildImage.tag
            );
        } else {
            const containerImage = new DockerImageAsset(this, "IsaacLabTrainingImage", {
                directory: path.join(
                    __dirname,
                    "../../../../../../../backendPipelines/simulation/isaacLabTraining/container"
                ),
                platform: Platform.LINUX_AMD64,
                buildArgs: {
                    ACCEPT_EULA: props.config.app.pipelines.useIsaacLabTraining.acceptNvidiaEula
                        ? "Y"
                        : "N",
                },
            });
            containerImageRef = ecs.ContainerImage.fromDockerImageAsset(containerImage);
        }

        // EFS for training checkpoints - use isolated subnets (no internet access needed for EFS)
        const trainingEfs = new efs.FileSystem(this, "TrainingEfs", {
            vpc: props.vpc,
            vpcSubnets:
                props.pipelineSubnetsIsolated.length > 0
                    ? { subnets: props.pipelineSubnetsIsolated }
                    : undefined,
            securityGroup: props.pipelineSecurityGroups[0],
            encrypted: true,
            kmsKey: props.storageResources.encryption.kmsKey,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            performanceMode: efs.PerformanceMode.GENERAL_PURPOSE,
            throughputMode: efs.ThroughputMode.BURSTING,
        });

        // EFS Access Point for Isaac Lab checkpoints (issue #327)
        // Enforces POSIX uid/gid 10000:10000 so non-root GPU containers can read/write checkpoints
        // without permission errors. The path is "/checkpoints" (not "/"): EFS applies createAcl only
        // when the access-point root directory does not already exist, and "/" always exists as
        // root:root 0755, so with "/" the ACL is never applied and the squashed uid 10000 cannot
        // makedirs under it. "/checkpoints" is created and owned by this uid/gid on first mount. Where it
        // already exists (a deployment that trained before the container ran as this uid), the instance
        // start-up script below hands it over instead. The
        // access point is mounted at containerPath /mnt/efs/checkpoints, so the container sees this
        // owned directory directly at the path __main__.py writes ("/mnt/efs/checkpoints/<job>").
        const trainingEfsAccessPoint = new efs.AccessPoint(this, "TrainingEfsAccessPoint", {
            fileSystem: trainingEfs,
            path: "/checkpoints",
            posixUser: {
                uid: String(GPU_CONTAINER_UID),
                gid: String(GPU_CONTAINER_GID),
            },
            createAcl: {
                ownerUid: String(GPU_CONTAINER_UID),
                ownerGid: String(GPU_CONTAINER_GID),
                permissions: "755",
            },
        });

        // Allow NFS traffic from the security group to itself for EFS access
        props.pipelineSecurityGroups[0].addIngressRule(
            props.pipelineSecurityGroups[0],
            ec2.Port.tcp(2049),
            "Allow NFS for EFS access"
        );

        // Instance start-up script: hands the checkpoint folder on the file system to the container
        // user before a job runs. EFS applies the access point's createAcl only when /checkpoints
        // does not exist yet, and a deployment that trained before the container ran as this uid
        // already has it, owned by root with mode 0755, so the container could not create its run
        // folder there. The host mounts the file system ROOT (the access point squashes every caller
        // to the container uid, which cannot chown), creates the folder if it is missing, gives it and
        // everything under it to the container uid/gid -- earlier runs' folders too, because
        // evaluation writes beside a checkpoint -- and unmounts. find changes only entries not yet
        // owned, so after the first boot a large checkpoint tree costs one walk and no writes. One
        // command per line, and the outcome goes to the serial console, which outlives the instance
        // ("Instance User Data on a Batch Compute Environment" in ../../CLAUDE.md).
        const efsRootMount = "/mnt/vams-isaaclab-efs";
        const userData = `MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="==MYBOUNDARY=="

--==MYBOUNDARY==
Content-Type: text/x-shellscript; charset="us-ascii"

#!/bin/bash
yum install -y amazon-efs-utils
mkdir -p ${efsRootMount}
if mount -t efs -o tls ${trainingEfs.fileSystemId}:/ ${efsRootMount} && mountpoint -q ${efsRootMount}; then mkdir -p ${efsRootMount}/checkpoints; handed=$(find ${efsRootMount}/checkpoints \\( ! -uid ${GPU_CONTAINER_UID} -o ! -gid ${GPU_CONTAINER_GID} \\) -print -exec chown -h ${GPU_CONTAINER_UID}:${GPU_CONTAINER_GID} {} + | wc -l); echo "vams-isaaclab-checkpoints: gave $handed entries under /checkpoints to ${GPU_CONTAINER_UID}:${GPU_CONTAINER_GID}" | tee /dev/console; umount ${efsRootMount}; else echo "vams-isaaclab-checkpoints: could not mount the checkpoint file system; /checkpoints ownership unchanged" | tee /dev/console; fi

--==MYBOUNDARY==--
`;

        // Launch template with larger EBS volume for Isaac Lab container (10GB+)
        const launchTemplate = new ec2.LaunchTemplate(this, "IsaacLabLaunchTemplate", {
            blockDevices: [
                {
                    deviceName: "/dev/xvda",
                    volume: ec2.BlockDeviceVolume.ebs(100, {
                        volumeType: ec2.EbsDeviceVolumeType.GP3,
                        encrypted: true,
                    }),
                },
            ],
            // The L2 template renders this as Fn::Base64, after token resolution.
            userData: ec2.UserData.custom(userData),
        });

        const isaacLabConfig = props.config.app.pipelines.useIsaacLabTraining;

        // Batch compute environment for GPU instances
        // Uses private subnets with NAT Gateway for internet access to download Omniverse assets
        const computeEnvironment = new batch.ManagedEc2EcsComputeEnvironment(
            this,
            "GpuComputeEnv",
            {
                vpc: props.vpc,
                vpcSubnets:
                    props.pipelineSubnets.length > 0
                        ? { subnets: props.pipelineSubnets }
                        : undefined,
                securityGroups: props.pipelineSecurityGroups,
                // Only the configured GPU instance types, so no CPU-only class is added and every type
                // can run the job (validated in getConfig()). The list is wide because AWS Batch can
                // only find EC2 capacity among the types it is given.
                useOptimalInstanceClasses: false,
                instanceTypes: isaacLabConfig.instanceTypes.map(
                    (instanceType) => new ec2.InstanceType(instanceType)
                ),
                maxvCpus: 256,
                // Keep one warm instance when enabled to avoid cold start delays. The floor is one job's
                // vCPUs: every configured type has at least that many and can run the job, so the one
                // instance Batch starts for it is able to take the job.
                minvCpus: isaacLabConfig.keepWarmInstance ? Config.ISAAC_LAB_JOB_VCPUS : 0,
                allocationStrategy: batch.AllocationStrategy.BEST_FIT_PROGRESSIVE,
                launchTemplate: launchTemplate,
                // NVIDIA-accelerated AMI for the GPU instance families above
                images: [
                    {
                        imageType: batch.EcsMachineImageType.ECS_AL2023_NVIDIA,
                    },
                ],
            }
        );

        // Pin the environment to the launch template version that carries the start-up script. The
        // L2 environment renders only the template id, and AWS Batch merges the template into its own
        // copy only when the environment is created or updated, so without a version a new template
        // version (this script, arriving on an upgrade) would reach no instance. The version change
        // is an in-place update: the environment names no serviceRole (Batch uses its service-linked
        // role), uses BEST_FIT_PROGRESSIVE and sets replaceComputeEnvironment false.
        (computeEnvironment.node.defaultChild as batch.CfnComputeEnvironment).addPropertyOverride(
            "ComputeResources.LaunchTemplate.Version",
            launchTemplate.latestVersionNumber
        );

        // Enable Container Insights on the ECS cluster created by Batch
        // First, we need to get the ECS cluster ARN from the Batch compute environment
        const getEcsClusterArn = vamsAwsCustomResource(this, "GetEcsClusterArn", {
            onCreate: {
                service: "Batch",
                action: "describeComputeEnvironments",
                parameters: {
                    computeEnvironments: [computeEnvironment.computeEnvironmentName],
                },
                physicalResourceId: cr.PhysicalResourceId.of("EcsClusterArn"),
            },
            onUpdate: {
                service: "Batch",
                action: "describeComputeEnvironments",
                parameters: {
                    computeEnvironments: [computeEnvironment.computeEnvironmentName],
                },
                physicalResourceId: cr.PhysicalResourceId.of("EcsClusterArn"),
            },
            statements: [
                new iam.PolicyStatement({
                    actions: ["batch:DescribeComputeEnvironments"],
                    // DescribeComputeEnvironments does not support resource-level permissions
                    resources: ["*"],
                }),
            ],
        });
        getEcsClusterArn.node.addDependency(computeEnvironment);

        const ecsClusterArn = getEcsClusterArn.getResponseField(
            "computeEnvironments.0.ecsClusterArn"
        );

        // Now enable Container Insights on the ECS cluster
        const enableContainerInsights = vamsAwsCustomResource(this, "EnableContainerInsights", {
            onCreate: {
                service: "ECS",
                action: "updateClusterSettings",
                parameters: {
                    cluster: ecsClusterArn,
                    settings: [
                        {
                            name: "containerInsights",
                            value: "enabled",
                        },
                    ],
                },
                physicalResourceId: cr.PhysicalResourceId.of("ContainerInsights"),
            },
            onUpdate: {
                service: "ECS",
                action: "updateClusterSettings",
                parameters: {
                    cluster: ecsClusterArn,
                    settings: [
                        {
                            name: "containerInsights",
                            value: "enabled",
                        },
                    ],
                },
                physicalResourceId: cr.PhysicalResourceId.of("ContainerInsights"),
            },
            statements: [
                new iam.PolicyStatement({
                    actions: ["ecs:UpdateClusterSettings"],
                    resources: [
                        `arn:${ServiceHelper.Partition()}:ecs:${region}:${account}:cluster/*`,
                    ],
                }),
            ],
        });
        enableContainerInsights.node.addDependency(getEcsClusterArn);

        // Batch job queue
        const jobQueue = new batch.JobQueue(this, "IsaacLabJobQueue", {
            computeEnvironments: [
                {
                    computeEnvironment: computeEnvironment,
                    order: 1,
                },
            ],
        });

        // IAM role for Batch job
        const jobRole = new iam.Role(this, "BatchJobRole", {
            assumedBy: ServiceHelper.Service("ECS_TASKS").Principal,
        });

        // Grant VAMS asset bucket read/write access for inputs and outputs
        s3AssetBuckets.getS3AssetBucketRecords().forEach((record) => {
            record.bucket.grantReadWrite(jobRole);
        });

        // Grant access to any external asset bucket customer managed KMS keys so the
        // container can read/write objects in cross-account encrypted buckets
        // (no-op when no external keys are configured)
        grantExternalAssetBucketKmsKeys(jobRole);
        tagRuntimeBucketAccess(jobRole, "read");

        // Grant VAMS auxiliary bucket read/write access (for intermediate storage if needed)
        props.storageResources.s3.assetAuxiliaryBucket.grantReadWrite(jobRole);

        // Grant Step Functions callback permissions for async task completion
        jobRole.addToPolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: [
                    "states:SendTaskSuccess",
                    "states:SendTaskFailure",
                    "states:SendTaskHeartbeat",
                ],
                resources: [`arn:${ServiceHelper.Partition()}:states:${region}:${account}:*`],
            })
        );

        // The EFS volume mounts with useJobRole (IAM auth), so jobRole needs mount/write on the
        // training file system, scoped to the checkpoint access point (issue #327). TLS is required
        // for IAM-authenticated mounts; the elasticfilesystem:AccessPointArn condition confines the
        // grant to the checkpoint access point rather than the whole file system.
        jobRole.addToPolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite"],
                resources: [
                    `arn:${ServiceHelper.Partition()}:elasticfilesystem:${region}:${account}:file-system/${
                        trainingEfs.fileSystemId
                    }`,
                ],
                conditions: {
                    StringEquals: {
                        "elasticfilesystem:AccessPointArn": `arn:${ServiceHelper.Partition()}:elasticfilesystem:${region}:${account}:access-point/${
                            trainingEfsAccessPoint.accessPointId
                        }`,
                    },
                },
            })
        );

        // Batch job definition using CDK-managed container image
        const jobDefinition = new batch.EcsJobDefinition(this, "IsaacLabJobDef", {
            container: new batch.EcsEc2ContainerDefinition(this, "Container", {
                image: containerImageRef,
                cpu: Config.ISAAC_LAB_JOB_VCPUS,
                memory: cdk.Size.mebibytes(Config.ISAAC_LAB_JOB_MEMORY_MIB),
                // Keep equal to Config.ISAAC_LAB_JOB_GPUS, which the instance types are checked
                // against; test/pipelines/isaacLabInstancePool.test.ts pins both.
                gpu: 1,
                jobRole: jobRole,
                environment: {
                    AWS_REGION: region,
                    AWS_DEFAULT_REGION: region,
                },
                volumes: [
                    batch.EcsVolume.efs({
                        name: "training-efs",
                        fileSystem: trainingEfs,
                        containerPath: "/mnt/efs/checkpoints",
                        accessPointId: trainingEfsAccessPoint.accessPointId,
                        // L2 prop names: the L1/CloudFormation names are transitEncryption /
                        // authorizationConfig. enableTransitEncryption renders TransitEncryption:
                        // ENABLED (mandatory when an access point is used); useJobRole renders
                        // AuthorizationConfig.Iam: ENABLED so the mount authenticates with jobRole.
                        enableTransitEncryption: true,
                        useJobRole: true,
                    }),
                ],
            }),
            // AWS Batch's own bound on one attempt, counted from the attempt's start. This is the
            // LARGEST mode's value: evaluation's 9 hours (its bundle taskTimeout, 32400 s). Each run
            // narrows it to its own mode's bound (training 28800 s, evaluation 32400 s) through the
            // `timeout` of the submit call (executeBatchJob.py), so this value only backstops a
            // submission that carries none. The workflow clocks (the bundle taskTimeout and the
            // batch task's TimeoutSecondsPath) start before the attempt (they include the RUNNABLE
            // wait and the image pull), so the workflow times out first and its error handler
            // terminates the registered job. Keep it no lower than the largest bundle taskTimeout: a
            // lower value would stop a job the workflow still waits for and surface it as a
            // heartbeat timeout.
            timeout: cdk.Duration.hours(9),
        });

        // Lambda functions
        const lambdaFunctions = new IsaacLabTrainingFunctions(this, "LambdaFunctions", {
            config: props.config,
            vpc: props.vpc,
            pipelineSubnets: props.pipelineSubnets,
            pipelineSecurityGroups: props.pipelineSecurityGroups,
            storageResources: props.storageResources,
            lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
            batchJobQueue: jobQueue,
            batchJobDefinition: jobDefinition,
        });
        configureLambdaBatchJobTagging(
            lambdaFunctions.executeBatchJobFunction,
            pipelineJobTags(props.config, VAMS_PIPELINE_TAG_VALUES.isaacLabTraining)
        );

        // Step Functions state machine
        const openPipelineState = new tasks.LambdaInvoke(this, "OpenPipelineState", {
            lambdaFunction: lambdaFunctions.openPipelineFunction,
            resultPath: "$.openResult",
        });

        // Pass state to merge openResult into main state for downstream access
        const prepareExecutionState = new sfn.Pass(this, "PrepareExecutionState", {
            parameters: {
                "jobName.$": "$.openResult.Payload.jobName",
                "definition.$": "$.openResult.Payload.definition",
                "inputMetadataS3Location.$": "$.openResult.Payload.inputMetadataS3Location",
                "inputConfigurationS3Location.$":
                    "$.openResult.Payload.inputConfigurationS3Location",
                "externalSfnTaskToken.$": "$.openResult.Payload.externalSfnTaskToken",
                "outputS3AssetFilesPath.$": "$.openResult.Payload.outputS3AssetFilesPath",
                "inputS3AssetFilePath.$": "$.openResult.Payload.inputS3AssetFilePath",
                // Read from the ORIGINAL state machine input, not from openResult: the open lambda
                // does not echo this field. These parameters REPLACE the state, so a field omitted
                // here is unreachable downstream — and the batch task references it by path, which
                // makes an omission a States.Runtime failure rather than a skipped registration.
                "orchestrationEventPrefix.$": "$.orchestrationEventPrefix",
                // The run's own time limit in seconds (training 28800, evaluation 32400), emitted by
                // openPipeline from the run's mode. The batch task reads it as its TimeoutSecondsPath.
                "taskTimeoutSeconds.$": "$.openResult.Payload.taskTimeoutSeconds",
            },
        });

        // Execute task uses waitForTaskToken - container calls back when Batch job completes
        // resultPath preserves original input and adds batchResult
        const executeBatchJobState = new tasks.LambdaInvoke(this, "ExecuteBatchJobState", {
            lambdaFunction: lambdaFunctions.executeBatchJobFunction,
            integrationPattern: sfn.IntegrationPattern.WAIT_FOR_TASK_TOKEN,
            payload: sfn.TaskInput.fromObject({
                taskToken: sfn.JsonPath.taskToken,
                "jobName.$": "$.jobName",
                "definition.$": "$.definition",
                "inputMetadataS3Location.$": "$.inputMetadataS3Location",
                "inputConfigurationS3Location.$": "$.inputConfigurationS3Location",
                "externalSfnTaskToken.$": "$.externalSfnTaskToken",
                "outputS3AssetFilesPath.$": "$.outputS3AssetFilesPath",
                "inputS3AssetFilePath.$": "$.inputS3AssetFilePath",
                // Needed so the lambda can register the submitted Batch job as an abortable
                // sub-process: this pipeline submits under WAIT_FOR_TASK_TOKEN rather than the
                // Batch .sync integration, so Step Functions does not stop the job on abort.
                "orchestrationEventPrefix.$": "$.orchestrationEventPrefix",
                // Becomes the Batch attempt's duration for this run's mode.
                "taskTimeoutSeconds.$": "$.taskTimeoutSeconds",
            }),
            resultPath: "$.batchResult",
            // Per mode, from openPipeline: 28800 s for training, 32400 s for evaluation, each equal to
            // that mode's bundle taskTimeout. The parent's clock starts first (at the workflow step;
            // vamsExecute, openPipeline and the Pass state run before this task is entered), so at the
            // bound the parent's step timeout fires first and is what the execution records. The
            // workflow's error handler then stops the registered sub-processes, this state machine and
            // its Batch job, so the GPU is not left running.
            taskTimeout: sfn.Timeout.at("$.taskTimeoutSeconds"),
            // The heartbeat clock starts when this task is ENTERED, but the only producer is the
            // container (first beat 5 minutes after it starts). Nothing beats while the Batch job sits
            // RUNNABLE waiting for GPU capacity or pulls its multi-gigabyte image, so this value is
            // really the tolerance for that pre-run window — at 30 minutes, ordinary capacity
            // contention failed the run.
            //
            // It must stay BELOW the parent pipeline's taskHeartbeatTimeout (3600s in both Isaac Lab
            // vamsSchema bundles), because the parent is starved by the same silence: whichever fires
            // first decides the outcome, and this one firing first is what routes through
            // executeBatchJobState's Catch and reports a diagnosable failure. If the parent won that
            // race, its error handler would still terminate the registered Batch job, but the run
            // would be recorded with the parent's generic heartbeat timeout instead.
            heartbeatTimeout: sfn.Timeout.duration(cdk.Duration.minutes(45)),
        });

        const closePipelineState = new tasks.LambdaInvoke(this, "ClosePipelineState", {
            lambdaFunction: lambdaFunctions.closePipelineFunction,
            outputPath: "$.Payload",
        });

        // Error handler state - notifies external SFN of failure
        // When catch triggers, error info goes to $.errorInfo, original state preserved
        const handleErrorState = new tasks.LambdaInvoke(this, "HandleErrorState", {
            lambdaFunction: lambdaFunctions.handleErrorFunction,
            payload: sfn.TaskInput.fromObject({
                "error.$": "$.errorInfo",
                "externalSfnTaskToken.$": "$.externalSfnTaskToken",
                "jobName.$": "$.jobName",
                "outputS3AssetFilesPath.$": "$.outputS3AssetFilesPath",
            }),
            resultPath: "$.errorHandlerResult",
        });

        // Fail state after error handling
        const failState = new sfn.Fail(this, "PipelineFailed", {
            error: "PipelineExecutionFailed",
            cause: "Batch job failed or timed out",
        });

        // Chain error handler to fail state
        handleErrorState.next(failState);

        // Add catch to executeBatchJobState - resultPath preserves original input
        executeBatchJobState.addCatch(handleErrorState, {
            errors: ["States.ALL"],
            resultPath: "$.errorInfo",
        });

        const definition = openPipelineState
            .next(prepareExecutionState)
            .next(executeBatchJobState)
            .next(closePipelineState);

        const stateMachineLogGroup = new logs.LogGroup(this, "IsaacLab-StateMachineLogGroup", {
            encryptionKey: props.storageResources.encryption.kmsKey,
            logGroupName:
                "/aws/vendedlogs/VAMSstateMachine-IsaacLabTrainingPipeline" +
                generateUniqueNameHash(
                    props.config.env.coreStackName,
                    props.config.env.account,
                    "IsaacLab-StateMachineLogGroup",
                    10
                ),
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
        });

        const stateMachine = new sfn.StateMachine(this, "IsaacLabStateMachine", {
            definitionBody: sfn.DefinitionBody.fromChainable(definition),
            // ENVELOPES the longest task timeout (evaluation, 9h) rather than matching it. openPipelineState runs before
            // executeBatchJobState, so the task's deadline always falls after the execution's when the
            // two are equal — the task-level States.Timeout becomes unreachable and the execution-level
            // one fires instead. That bypasses every Catch, so the error handler writes no record and
            // closePipelineState never runs. Same invariant the Splat Toolbox state machine states.
            timeout: cdk.Duration.hours(10),
            logs: stateMachineLogs(stateMachineLogGroup),
            tracingEnabled: true,
        });

        // Grant vamsExecuteFunction permission to start the SFN
        stateMachine.grantStartExecution(lambdaFunctions.vamsExecuteFunction);

        // Add STATE_MACHINE_ARN to vamsExecuteFunction (must be done after state machine creation)
        lambdaFunctions.vamsExecuteFunction.addEnvironment(
            "STATE_MACHINE_ARN",
            stateMachine.stateMachineArn
        );

        lambdaFunctions.vamsExecuteFunction.addEnvironment(
            "ORCHESTRATION_BUS_NAME",
            props.storageResources.eventBridge.orchestrationBus.eventBusName
        );
        props.storageResources.eventBridge.orchestrationBus.grantPutEventsTo(
            lambdaFunctions.vamsExecuteFunction
        );

        // Registered with the sub-execution so the execution log viewer can read this state
        // machine's logs
        lambdaFunctions.vamsExecuteFunction.addEnvironment(
            "STATE_MACHINE_LOG_GROUP_NAME",
            stateMachineLogGroup.logGroupName
        );
        lambdaFunctions.vamsExecuteFunction.addEnvironment(
            "STATE_MACHINE_LOG_GROUP_ARN",
            stateMachineLogGroup.logGroupArn
        );

        // Set output
        this.pipelineVamsLambdaFunctionName = lambdaFunctions.vamsExecuteFunction.functionName;

        // Register pipeline with VAMS if autoRegisterWithVAMS is enabled (V2 vamsSchema bundles ->
        // V2 pipeline/workflow/template tables). Training and Evaluation are distinct pipelines (a
        // train -> evaluate chain), each with its own bundle.
        if (props.config.app.pipelines.useIsaacLabTraining?.autoRegisterWithVAMS === true) {
            const isaacLabVamsSchemaRoot = path.join(
                __dirname,
                "..",
                "..",
                "..",
                "..",
                "..",
                "..",
                "..",
                "backendPipelines",
                "simulation",
                "isaacLabTraining",
                "vamsSchema"
            );

            new VamsSchemaRegistration(this, "IsaacLabTrainingRegistration", {
                importFunctionName: props.importGlobalPipelineWorkflowV2FunctionName,
                artefactsBucket: props.storageResources.s3.artefactsBucket,
                vamsSchemaDir: path.join(isaacLabVamsSchemaRoot, "training"),
                resourceOverrides: {
                    lambdaName: lambdaFunctions.vamsExecuteFunction.functionName,
                },
                idOverrides: {
                    pipelineId: "isaaclab-training",
                    workflowId: "isaaclab-training",
                },
            });

            new VamsSchemaRegistration(this, "IsaacLabEvaluationRegistration", {
                importFunctionName: props.importGlobalPipelineWorkflowV2FunctionName,
                artefactsBucket: props.storageResources.s3.artefactsBucket,
                vamsSchemaDir: path.join(isaacLabVamsSchemaRoot, "evaluation"),
                resourceOverrides: {
                    lambdaName: lambdaFunctions.vamsExecuteFunction.functionName,
                },
                idOverrides: {
                    pipelineId: "isaaclab-evaluation",
                    workflowId: "isaaclab-evaluation",
                },
            });
        }

        // CDK-nag suppressions for IsaacLab pipeline
        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "Wildcard permissions required: batch:DescribeComputeEnvironments does not support resource-level permissions, S3 bucket access needs object-level wildcards, Batch job operations require dynamic resource access, and the state machine's CloudWatch Logs delivery + X-Ray trace actions are not resource-scopable",
                },
                {
                    id: "AwsSolutions-IAM4",
                    reason: "AWS managed policy required for ECS/EC2 integration with Batch",
                    appliesTo: [
                        "Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AmazonEC2ContainerServiceforEC2Role",
                    ],
                },
            ],
            true
        );
    }
}
