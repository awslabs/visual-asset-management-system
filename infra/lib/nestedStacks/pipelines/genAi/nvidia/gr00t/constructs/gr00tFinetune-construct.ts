/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */
import { storageResources } from "../../../../../storage/storageBuilder-nestedStack";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as efs from "aws-cdk-lib/aws-efs";
import * as logs from "aws-cdk-lib/aws-logs";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";
import * as tasks from "aws-cdk-lib/aws-stepfunctions-tasks";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as ecs from "aws-cdk-lib/aws-ecs";
import * as batch from "aws-cdk-lib/aws-batch";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import * as path from "path";
import * as cdk from "aws-cdk-lib";
import { Duration, Stack, RemovalPolicy } from "aws-cdk-lib";
import { Construct } from "constructs";
import {
    buildGr00tFinetuneConstructPipelineFunction,
    buildGr00tFinetuneOpenPipelineFunction,
    buildVamsExecuteGr00tFinetunePipelineFunction,
    buildGr00tFinetunePipelineEndFunction,
} from "../lambdaBuilder/gr00tFinetuneFunctions";
import { NagSuppressions } from "cdk-nag";
import { CfnOutput } from "aws-cdk-lib";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as ServiceHelper from "../../../../../../helper/service-helper";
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

/**
 * What differs between the GR00T models the pipeline fine-tunes. One Gr00tFinetuneConstruct is created per enabled
 * `app.pipelines.useNvidiaGr00t.modelsFinetune` key, each with its own image, compute environment, job queue, job
 * definition, state machine, Lambda functions and vamsSchema registration; the model cache bucket and EFS file
 * system come from Gr00tCommonConstruct and are shared. The N1.5 profile reproduces every construct id and value
 * the construct had before profiles existed, so an N1.5 deployment's resources keep their logical ids.
 */
export interface Gr00tFinetuneModelProfile {
    /** The `modelsFinetune` key, also the suffix of the Batch job definition's construct id. */
    configKey: "gr00tN1_5_3B" | "gr00tN1_7_3B";
    /** The image's build context, under backendPipelines/genAi/nvidia/gr00t. */
    containerDir: string;
    /** The vamsSchema bundle, under backendPipelines/genAi/nvidia/gr00t. */
    schemaDir: string;
    /** The registered pipeline and workflow id. */
    pipelineId: string;
    /** `GR00T_MODEL_VERSION` of the vamsExecute function; unset for N1.5, whose function has no such variable. */
    lambdaModelVersion?: string;
    /** The state machine log group name segment (unique per model, the group is custom-named). */
    logName: string;
    /** The Name tag of the compute environment's instances. */
    instanceNameTag: string;
    /** How the model is named in descriptions. */
    displayName: string;
}

export const GR00T_FINETUNE_MODELS: Readonly<Record<string, Gr00tFinetuneModelProfile>> = {
    gr00tN1_5_3B: {
        configKey: "gr00tN1_5_3B",
        containerDir: "container",
        schemaDir: "vamsSchema",
        pipelineId: "nvidia-gr00t-finetune-n1-5-3b",
        logName: "Gr00tFinetune",
        instanceNameTag: "VAMS-Gr00t-Finetune-Batch",
        displayName: "Gr00t Finetune",
    },
    gr00tN1_7_3B: {
        configKey: "gr00tN1_7_3B",
        containerDir: "containerN1.7",
        schemaDir: "vamsSchemaN1.7",
        pipelineId: "nvidia-gr00t-finetune-n1-7-3b",
        lambdaModelVersion: "N1.7",
        logName: "Gr00tFinetuneN17",
        instanceNameTag: "VAMS-Gr00t-N1.7-Finetune-Batch",
        displayName: "Gr00t N1.7 Finetune",
    },
};

export interface Gr00tFinetuneConstructProps extends cdk.StackProps {
    config: Config.Config;
    /** The model this construct deploys (GR00T_FINETUNE_MODELS); the N1.5 profile when unset. */
    model?: Gr00tFinetuneModelProfile;
    storageResources: storageResources;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    lambdaCommonBaseLayer: LayerVersion;
    importGlobalPipelineWorkflowV2FunctionName: string;
    // From common construct:
    modelCacheBucket: s3.Bucket;
    efsFileSystem: efs.FileSystem;
    efsSecurityGroup: ec2.SecurityGroup;
    // Optional: CodeBuild-built image URI from ECR (bypasses local Docker build)
    codeBuildImageUri?: string;
}

/**
 * Default input properties
 */
const defaultProps: Partial<Gr00tFinetuneConstructProps> = {
    model: GR00T_FINETUNE_MODELS.gr00tN1_5_3B,
};

export class Gr00tFinetuneConstruct extends Construct {
    public vamsExecuteFunctionName: string;

    constructor(parent: Construct, name: string, props: Gr00tFinetuneConstructProps) {
        super(parent, name);

        props = { ...defaultProps, ...props };
        const model = props.model ?? GR00T_FINETUNE_MODELS.gr00tN1_5_3B;

        const region = Stack.of(this).region;
        const gr00tConfig = props.config.app.pipelines.useNvidiaGr00t;

        /**
         * HuggingFace Token stored in Secrets Manager
         * Batch injects the secret into the container so the token is never an env var value.
         * The secret is created EMPTY and populated at deploy time from config by a custom
         * resource that carries the token in its code asset, so the token never lands in the
         * synthesized CloudFormation template.
         */
        const hfToken = requireHuggingFaceTokenSecret(this, "useNvidiaGr00t", {
            secretId: "Gr00tHfTokenSecret", // pragma: allowlist secret - constant, a CDK construct id, not a secret
            populateId: "Gr00tHfTokenSecretPopulate",
            description: "HuggingFace API token for downloading NVIDIA Gr00t models",
            literalToken: gr00tConfig.huggingFaceToken,
            secretArn: gr00tConfig.huggingFaceTokenSecretArn,
            kmsKeyArn: props.storageResources.encryption.kmsKey?.keyArn,
        });
        const hfTokenSecret = hfToken.secret;

        /**
         * Shared Gr00t resources (provided by Gr00tCommonConstruct)
         */
        const modelCacheBucket = props.modelCacheBucket;
        const gr00tEfs = props.efsFileSystem;
        const nfsSecurityGroup = props.efsSecurityGroup;

        /**
         * Docker Container Image from ECR
         * If codeBuildImageUri is provided, use that directly (CodeBuild-built image in ECR).
         * Otherwise, fall back to inline DockerImageAsset build.
         */
        let containerImage: DockerImageAsset | null = null;
        if (!props.codeBuildImageUri) {
            containerImage = new DockerImageAsset(this, "Gr00tContainerImage", {
                // Synth-time path built from __dirname and a profile constant (GR00T_FINETUNE_MODELS), never from
                // request input.
                // nosemgrep: javascript.lang.security.audit.path-traversal.path-join-resolve-traversal.path-join-resolve-traversal
                directory: path.join(
                    __dirname,
                    "../../../../../../../../backendPipelines/genAi/nvidia/gr00t",
                    model.containerDir
                ),
                platform: Platform.LINUX_AMD64,
            });
        }

        /**
         * IAM Policies for Batch container roles
         */
        const inputBucketPolicy = new iam.PolicyDocument({
            statements: [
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
                // Model cache bucket access
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: ["s3:PutObject", "s3:GetObject", "s3:ListBucket", "s3:DeleteObject"],
                    resources: [modelCacheBucket.bucketArn, `${modelCacheBucket.bucketArn}/*`],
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

        // Add KMS key permissions if provided
        if (props.storageResources.encryption.kmsKey) {
            inputBucketPolicy.addStatements(
                kmsKeyPolicyStatementGenerator(props.storageResources.encryption.kmsKey)
            );
            outputBucketPolicy.addStatements(
                kmsKeyPolicyStatementGenerator(props.storageResources.encryption.kmsKey)
            );
        }

        const containerExecutionRole = new iam.Role(this, "Gr00tContainerExecutionRole", {
            assumedBy: Service("ECS_TASKS").Principal,
            inlinePolicies: {
                InputBucketPolicy: inputBucketPolicy,
                OutputBucketPolicy: outputBucketPolicy,
            },
            managedPolicies: [
                iam.ManagedPolicy.fromAwsManagedPolicyName(
                    "service-role/AmazonECSTaskExecutionRolePolicy"
                ),
                iam.ManagedPolicy.fromAwsManagedPolicyName("AWSXrayWriteOnlyAccess"),
            ],
        });

        // Grant execution role access to read the HF token secret (required for Batch secrets injection)
        hfToken.grantRead(containerExecutionRole);

        const efsClientPolicy = new iam.PolicyDocument({
            statements: [
                new iam.PolicyStatement({
                    actions: [
                        "elasticfilesystem:ClientMount",
                        "elasticfilesystem:ClientWrite",
                        "elasticfilesystem:ClientRootAccess",
                    ],
                    resources: [gr00tEfs.fileSystemArn],
                }),
            ],
        });

        const containerJobRole = new iam.Role(this, "Gr00tContainerJobRole", {
            assumedBy: Service("ECS_TASKS").Principal,
            inlinePolicies: {
                InputBucketPolicy: inputBucketPolicy,
                OutputBucketPolicy: outputBucketPolicy,
                EfsClientPolicy: efsClientPolicy,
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

        /**
         * Batch Compute Environment
         * GPU-accelerated compute for Gr00t fine-tuning
         */
        const instanceRole = new iam.Role(this, "BatchInstanceRole", {
            assumedBy: Service("EC2").Principal,
            managedPolicies: [
                iam.ManagedPolicy.fromAwsManagedPolicyName(
                    "service-role/AmazonEC2ContainerServiceforEC2Role"
                ),
            ],
        });

        const instanceProfile = new iam.CfnInstanceProfile(this, "BatchInstanceProfile", {
            roles: [instanceRole.roleName],
        });

        // Batch compute security group - allow outbound and NFS access to EFS
        const batchSecurityGroup = new ec2.SecurityGroup(this, "BatchSecurityGroup", {
            vpc: props.vpc,
            description:
                "Security group for Gr00t Finetune Batch compute environment with internet access",
            allowAllOutbound: true,
        });

        // Allow NFS traffic from Batch compute SG to EFS SG
        nfsSecurityGroup.addIngressRule(
            batchSecurityGroup,
            ec2.Port.tcp(2049),
            "Allow NFS from Gr00t Finetune Batch compute to EFS"
        );

        // Instance types from config
        const modelConfig = gr00tConfig.modelsFinetune[model.configKey];
        const instanceTypes = modelConfig.instanceTypes;

        // Max vCPUs from config
        const maxVCpus = Math.max(modelConfig.maxVCpus, 96);

        // Warm instances: if enabled, keep minVCpus at warmInstanceCount * 48 vCPUs
        const minVCpus =
            gr00tConfig.useWarmInstances && gr00tConfig.warmInstanceCount > 0
                ? gr00tConfig.warmInstanceCount * 48
                : 0;

        // Build user data for EFS mount on Batch instances
        const userData = `MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="==MYBOUNDARY=="

--==MYBOUNDARY==
Content-Type: text/x-shellscript; charset="us-ascii"

#!/bin/bash
yum install -y amazon-efs-utils
mkdir -p /mnt/efs/gr00t-models
mount -t efs -o tls ${gr00tEfs.fileSystemId}:/ /mnt/efs/gr00t-models
echo "${gr00tEfs.fileSystemId}:/ /mnt/efs/gr00t-models efs _netdev,tls 0 0" >> /etc/fstab
chown -R 10000:10000 /mnt/efs/gr00t-models

--==MYBOUNDARY==--
`;

        const launchTemplate = new ec2.CfnLaunchTemplate(this, "BatchLaunchTemplate", {
            launchTemplateData: {
                blockDeviceMappings: [
                    {
                        deviceName: "/dev/xvda",
                        ebs: {
                            volumeSize: 200,
                            volumeType: "gp3",
                            encrypted: true,
                            deleteOnTermination: true,
                        },
                    },
                ],
                // Encoded by CloudFormation, not here: this string carries CDK tokens -- the EFS file
                // system id among them -- and Buffer.from() freezes a token as its DEBUG TEXT, because a
                // base64 blob is opaque to the resolver that runs afterwards. The deployed template read
                // "mount -t efs -o tls ${Token[TOKEN.NNNN]}:/ /mnt/efs/cosmos-models", which bash parses as
                // an array subscript ("invalid arithmetic operator") and which aborts the whole
                // scripts-user module, skipping every later line too. So the model cache was never mounted
                // and every run restored its weights from S3 on billed GPU time. Fn.base64 emits
                // Fn::Base64, so the encoding happens after token resolution.
                userData: cdk.Fn.base64(userData),
                tagSpecifications: [
                    {
                        resourceType: "instance",
                        tags: [
                            {
                                key: "Name",
                                value: model.instanceNameTag,
                            },
                        ],
                    },
                ],
            },
        });

        const batchEnvironment = new batch.CfnComputeEnvironment(this, "Gr00tGpuComputeEnv", {
            // No explicit name - let CDK auto-generate to allow CloudFormation replacements
            // when instance types change (custom-named resources can't be replaced in-place)
            type: "MANAGED",
            state: "ENABLED",
            // No serviceRole, so this environment uses the Batch service-linked role
            // (AWSServiceRoleForBatch). Naming a role instead is what forbids an in-place update of the
            // launch template, instance types, subnets or security groups -- Batch allows those fields to
            // be updated "only for ... Compute Environment having a Batch Service Linked Role" -- which
            // left this environment unable to take a change to its instance start-up script at all.
            //
            // Safe to ship to an existing deployment only because the construct id changed in the same
            // release: that makes the upgrade a CREATE of this resource and a DELETE of the old one rather
            // than an update, so replaceComputeEnvironment does not have to permit the one replacement the
            // upgrade needs. An environment still naming a service role can be neither updated in place nor
            // migrated to the service-linked role, so this property without the rename fails the upgrade.
            replaceComputeEnvironment: false,
            computeResources: {
                type: "EC2",
                allocationStrategy: "BEST_FIT_PROGRESSIVE",
                // Each infrastructure update takes the current ECS-optimised AMI rather than staying on
                // the one that was current when this environment was created, which matters on a GPU image
                // carrying drivers. It is also the fourth condition CloudFormation names for updating a
                // compute environment in place, alongside no serviceRole, a progressive allocation strategy
                // and replaceComputeEnvironment.
                updateToLatestImageVersion: true,
                minvCpus: minVCpus,
                maxvCpus: maxVCpus * 2, // Allow headroom for concurrent jobs
                desiredvCpus: minVCpus,
                instanceTypes: instanceTypes,
                ec2Configuration: [
                    {
                        imageType: "ECS_AL2023_NVIDIA",
                    },
                ],
                subnets: props.pipelineSubnets.map((subnet) => subnet.subnetId),
                securityGroupIds: [batchSecurityGroup.securityGroupId],
                instanceRole: instanceProfile.attrArn,
                launchTemplate: {
                    launchTemplateId: launchTemplate.ref,
                    // Pinned to this template's own latest version, not "$Latest". Batch does not read
                    // the launch template when an instance launches: it MERGES it with its own bootstrap
                    // into a Batch-managed copy when the compute environment is created or updated.
                    // "$Latest" is a constant, so a new template version is not a change to the
                    // environment -- CloudFormation updates nothing and Batch goes on handing instances a
                    // stale merge, which is how the encoding fix above reached no instance at all.
                    version: launchTemplate.attrLatestVersionNumber,
                },
            },
        });

        const batchJobQueue = new batch.CfnJobQueue(this, "Gr00tBatchJobQueue", {
            // No explicit name - let CDK auto-generate to allow CloudFormation replacements
            state: "ENABLED",
            priority: 1,
            computeEnvironmentOrder: [
                {
                    order: 1,
                    computeEnvironment: batchEnvironment.ref,
                },
            ],
        });

        /**
         * Container image reference for job definition
         * If codeBuildImageUri is provided, use that directly.
         * Otherwise, resolve via DockerImageAsset + ECS temp task definition.
         */
        let containerImageName: string;
        if (props.codeBuildImageUri) {
            // Use CodeBuild-built image from ECR
            containerImageName = props.codeBuildImageUri;
        } else {
            // Fall back to inline DockerImageAsset build
            const tempTaskDef = new ecs.TaskDefinition(this, "TempTaskDef", {
                compatibility: ecs.Compatibility.EC2,
            });
            const container = tempTaskDef.addContainer("Container", {
                image: ecs.ContainerImage.fromDockerImageAsset(containerImage!),
                memoryLimitMiB: 1024,
                logging: ecs.LogDrivers.awsLogs({
                    streamPrefix: "batch-temp",
                }),
            });
            suppressCdkNagEcrAuthTokenWildcard(tempTaskDef);
            containerImageName = container.imageName;
        }

        /**
         * Batch Job Definition for this model's fine-tuning (one per GR00T_FINETUNE_MODELS profile)
         *
         * Resource requirements sized for the SMALLEST instance type in the config
         * (default: g6e.4xlarge with 16 vCPU, 64GB RAM, 1 GPU).
         * Batch BEST_FIT_PROGRESSIVE will pick larger instances when available.
         *
         * Not privileged, and no device list (#1840): the GPU resource requirement is what gives a job
         * its card, through the ECS GPU AMI's NVIDIA runtime, which maps the devices of the card(s)
         * Batch assigned. A privileged container saw every card of the host, and a fixed /dev/nvidia0
         * mapping named the first card whichever one the job was given, so two jobs on a multi-GPU
         * instance trained on the same card. The image's USER (uid 10000) is what runs. A job reserves
         * GPUS_PER_JOB GPU: the vamsExecute Lambda refuses a larger numGpus (its GPUS_PER_JOB mirrors
         * this value, pinned by a test).
         */
        const GPUS_PER_JOB = 1;
        const gpuCount = GPUS_PER_JOB;
        const memoryMb = 60000;
        const vcpus = 8;
        const sharedMemoryMb = 32768;

        const containerProperties: any = {
            image: containerImageName,
            vcpus: vcpus,
            memory: memoryMb,
            jobRoleArn: containerJobRole.roleArn,
            executionRoleArn: containerExecutionRole.roleArn,
            command: ["python", "__main__.py"],
            resourceRequirements: [
                {
                    type: "GPU",
                    value: String(gpuCount),
                },
            ],
            linuxParameters: {
                sharedMemorySize: sharedMemoryMb,
            },
            environment: [
                { name: "AWS_REGION", value: region },
                { name: "S3_MODEL_BUCKET", value: modelCacheBucket.bucketName },
            ],
            secrets: [
                {
                    name: "HF_TOKEN",
                    valueFrom: hfTokenSecret.secretArn,
                },
            ],
            mountPoints: [
                {
                    sourceVolume: "gr00t-models",
                    containerPath: "/mnt/efs/gr00t-models",
                    readOnly: false,
                },
                {
                    sourceVolume: "shm",
                    containerPath: "/dev/shm",
                    readOnly: false,
                },
            ],
            volumes: [
                {
                    name: "gr00t-models",
                    host: {
                        sourcePath: "/mnt/efs/gr00t-models",
                    },
                },
                {
                    name: "shm",
                    host: {
                        sourcePath: "/dev/shm",
                    },
                },
            ],
            ulimits: [
                {
                    name: "memlock",
                    softLimit: -1,
                    hardLimit: -1,
                },
                {
                    name: "stack",
                    softLimit: 67108864,
                    hardLimit: 67108864,
                },
            ],
        };

        // NVIDIA driver environment variables
        containerProperties.environment.push(
            {
                name: "LD_LIBRARY_PATH",
                value: "/usr/local/cuda/lib64:/usr/local/cuda/extras/CUPTI/lib64:/usr/local/nvidia/lib:/usr/local/nvidia/lib64",
            },
            {
                name: "NVIDIA_DRIVER_CAPABILITIES",
                value: "compute,utility,graphics",
            },
            NVIDIA_HF_CACHE_STALE_ENV
        );

        const batchJobDefinition = new batch.CfnJobDefinition(
            this,
            `BatchJobDef-${model.configKey}`,
            {
                // No explicit name - let CDK auto-generate to allow CloudFormation replacements
                type: "container",
                containerProperties,
                retryStrategy: {
                    attempts: 1,
                },
                timeout: {
                    attemptDurationSeconds: NVIDIA_BATCH_ATTEMPT_DURATION.toSeconds(),
                },
            }
        );

        /**
         * Shared Lambda Functions
         */
        const constructPipelineFunction = buildGr00tFinetuneConstructPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.pipelineSecurityGroups,
            props.storageResources.encryption.kmsKey
        );

        const pipelineEndFunction = buildGr00tFinetunePipelineEndFunction(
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
         * Step Functions State Machine
         */

        const successState = new sfn.Succeed(this, "SuccessState", {
            comment: "Gr00t Finetune pipeline returned SUCCESS",
        });

        const failState = new sfn.Fail(this, "FailState", {
            causePath: sfn.JsonPath.stringAt("$.error.Cause"),
            errorPath: sfn.JsonPath.stringAt("$.error.Error"),
        });

        const endStatesChoice = new sfn.Choice(this, "EndStatesChoice")
            .when(sfn.Condition.isPresent("$.error"), failState)
            .otherwise(successState);

        const pipeLineEndTask = new tasks.LambdaInvoke(this, "PipelineEndTask", {
            lambdaFunction: pipelineEndFunction,
            inputPath: "$",
            outputPath: "$.Payload",
        }).next(endStatesChoice);

        const handleBatchError = new sfn.Pass(this, "HandleBatchError", {
            resultPath: "$",
        }).next(pipeLineEndTask);

        // error handler passthrough - Construct Pipeline Lambda.
        //
        // Without it a failure in the FIRST state ends the execution before PipelineEndTask runs, and
        // PipelineEndTask is the only state that resolves the parent workflow's task token. The parent's
        // waitForCallback task then stays RUNNING for its whole taskTimeout — eight hours on these
        // pipelines — for a job that failed in under a second.
        const handleConstructPipelineError = new sfn.Pass(this, "HandleConstructPipelineError", {
            resultPath: "$",
        }).next(pipeLineEndTask);

        const constructPipelineTask = new tasks.LambdaInvoke(this, "ConstructPipelineTask", {
            lambdaFunction: constructPipelineFunction,
            outputPath: "$.Payload",
        }).addCatch(handleConstructPipelineError, {
            resultPath: "$.error",
        });

        const batchJob = new TaggedBatchSubmitJob(this, "Gr00tBatchJob", {
            jobTags: pipelineJobTags(props.config, VAMS_PIPELINE_TAG_VALUES.nvidiaGr00tFinetune),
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
            .addCatch(handleBatchError, {
                resultPath: "$.error",
            })
            .next(pipeLineEndTask);

        const sfnDefinition = sfn.Chain.start(constructPipelineTask.next(batchJob));

        const stateMachineLogGroup = new logs.LogGroup(this, "Gr00tFinetune-LogGroup", {
            encryptionKey: props.storageResources.encryption.kmsKey,
            logGroupName:
                `/aws/vendedlogs/VAMSstateMachine-${model.logName}` +
                generateUniqueNameHash(
                    props.config.env.coreStackName,
                    props.config.env.account,
                    `${model.logName}-StateMachineLogGroup`,
                    10
                ),
            retention: logs.RetentionDays.ONE_YEAR,
            removalPolicy: RemovalPolicy.DESTROY,
        });

        const pipelineStateMachine = new sfn.StateMachine(this, "Gr00tFinetune-StateMachine", {
            definitionBody: sfn.DefinitionBody.fromChainable(sfnDefinition),
            // Envelopes the Batch attempt (attemptDurationSeconds 28800) so a long-running
            // job reaches its own failure path — and the task-token callback — rather than
            // being cut short by the state machine.
            timeout: Duration.hours(9),
            logs: stateMachineLogs(stateMachineLogGroup),
            tracingEnabled: true,
        });

        suppressBatchJobTaggingNag(pipelineStateMachine);
        // The Batch `.sync` integration polls the submitted job and cancels it when the
        // execution stops. Batch job ids are runtime-generated with no name pattern to
        // scope on, so both actions take a wildcard resource.
        pipelineStateMachine.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["batch:DescribeJobs", "batch:TerminateJob"],
                resources: ["*"],
            })
        );

        /**
         * Lambda: openPipeline (bound to state machine)
         */
        const allowedInputFileExtensions = ".all";
        const openPipelineFunction = buildGr00tFinetuneOpenPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.storageResources.s3.assetAuxiliaryBucket,
            pipelineStateMachine,
            allowedInputFileExtensions,
            props.storageResources.eventBridge.orchestrationBus,
            stateMachineLogGroup,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            { jobDefinitionName: jobDefinitionNameFromRef(batchJobDefinition.ref) },
            props.storageResources.encryption.kmsKey
        );

        /**
         * Lambda: vamsExecute
         */
        const vamsExecuteFunction = buildVamsExecuteGr00tFinetunePipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            openPipelineFunction,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.storageResources.encryption.kmsKey,
            model.lambdaModelVersion
        );

        this.vamsExecuteFunctionName = vamsExecuteFunction.functionName;

        /**
         * Auto-Registration with VAMS (V2 vamsSchema bundle -> V2 pipeline/workflow/template tables)
         */
        if (modelConfig.autoRegisterWithVAMS === true) {
            new VamsSchemaRegistration(this, "Gr00tFinetuneRegistration", {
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
                    "..",
                    "backendPipelines",
                    "genAi",
                    "nvidia",
                    "gr00t",
                    model.schemaDir
                ),
                resourceOverrides: {
                    lambdaName: vamsExecuteFunction.functionName,
                },
                idOverrides: {
                    pipelineId: model.pipelineId,
                    workflowId: model.pipelineId,
                },
            });
        }

        new CfnOutput(this, "Gr00tFinetuneVamsLambdaFunctionName", {
            value: vamsExecuteFunction.functionName,
            description: `The ${model.displayName} Pipeline Lambda Function Name to use in a VAMS Pipeline`,
        });

        /**
         * CDK Nag Suppressions
         */
        const reason =
            "Intended Solution. The Gr00t Finetune pipeline lambda functions need appropriate access to S3 for reading asset files and model data.";

        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: reason,
                    appliesTo: [
                        {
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
                            regex: "/^Resource::.*Gr00tFinetune.*StateMachine/Role/.*/g",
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
                            regex: "/^Resource::.*vamsExecuteGr00t.*Pipeline/ServiceRole/.*/g",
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
                    reason: "ECS Containers require access to objects in asset buckets and model cache bucket for Gr00t fine-tuning",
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
                    reason: "ECS Containers require access to objects in asset buckets, model cache, and EFS for Gr00t model weights",
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            instanceRole,
            [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "The ECS Instance Role for EC2 Batch Compute Environment requires AmazonEC2ContainerServiceforEC2Role managed policy",
                },
            ],
            true
        );

        // State machine role suppression
        addRoleDefaultPolicySuppressionsByPath(
            Stack.of(this),
            `/${this.toString()}/Gr00tFinetune-StateMachine/Role/DefaultPolicy/Resource`,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "Gr00t Finetune pipeline state machine uses default policy that contains wildcards for batch job submission and lambda invocation",
                    appliesTo: [
                        "Resource::*",
                        "Action::kms:GenerateDataKey*",
                        {
                            regex: "/^Resource::arn:<AWS::Partition>:batch:(?:[a-z0-9-]+|<AWS::Region>):(?:\\d{12}|<AWS::AccountId>):job-definition\\/\\*$/g",
                        },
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
            `/${this.toString()}/gr00tFinetuneConstructPipeline/ServiceRole/Resource`,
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
            `/${this.toString()}/gr00tFinetunePipelineEnd/ServiceRole/Resource`,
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
