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
    buildConstructPipelineFunction,
    buildOpenPipelineFunction,
    buildVamsExecuteCosmos3PipelineFunction,
    buildPipelineEndFunction,
} from "../lambdaBuilder/cosmos3Functions";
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

export interface Cosmos3ConstructProps extends cdk.StackProps {
    config: Config.Config;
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
const defaultProps: Partial<Cosmos3ConstructProps> = {};

export class Cosmos3Construct extends Construct {
    public pipelineCosmos3Nano16BVamsLambdaFunctionName?: string;
    public pipelineCosmos3Super64BVamsLambdaFunctionName?: string;
    public pipelineCosmos3SuperText2Image64BVamsLambdaFunctionName?: string;
    public pipelineCosmos3SuperImage2Video64BVamsLambdaFunctionName?: string;
    public pipelineCosmos3Edge4BVamsLambdaFunctionName?: string;
    public pipelineCosmos3EdgeReason4BVamsLambdaFunctionName?: string;
    public pipelineCosmos3NanoReason16BVamsLambdaFunctionName?: string;

    constructor(parent: Construct, name: string, props: Cosmos3ConstructProps) {
        super(parent, name);

        props = { ...defaultProps, ...props };

        const region = Stack.of(this).region;
        const cosmosConfig = props.config.app.pipelines.useNvidiaCosmos3;

        /**
         * HuggingFace Token stored in Secrets Manager
         * Batch injects the secret into the container so the token is never an env var value.
         * The secret is created EMPTY and populated at deploy time from config by a custom
         * resource that carries the token in its code asset, so the token never lands in the
         * synthesized CloudFormation template.
         */
        const hfToken = requireHuggingFaceTokenSecret(this, "useNvidiaCosmos3", {
            secretId: "CosmosHfTokenSecret", // pragma: allowlist secret - constant, a CDK construct id, not a secret
            populateId: "CosmosHfTokenSecretPopulate",
            description: "HuggingFace API token for downloading NVIDIA Cosmos models",
            literalToken: cosmosConfig.huggingFaceToken,
            secretArn: cosmosConfig.huggingFaceTokenSecretArn,
            kmsKeyArn: props.storageResources.encryption.kmsKey?.keyArn,
        });
        const hfTokenSecret = hfToken.secret;

        /**
         * Shared Cosmos resources (provided by CosmosCommonConstruct)
         */
        const modelCacheBucket = props.modelCacheBucket;
        const cosmosEfs = props.efsFileSystem;
        const nfsSecurityGroup = props.efsSecurityGroup;

        /**
         * Docker Container Image from ECR
         * Only built if any model is enabled.
         * If codeBuildImageUri is provided, use that directly (CodeBuild-built image in ECR).
         * Otherwise, fall back to inline DockerImageAsset build.
         */
        const anyEnabled =
            cosmosConfig.modelsOmni.nano16B?.enabled ||
            cosmosConfig.modelsOmni.super64B?.enabled ||
            cosmosConfig.modelsOmni.superText2Image64B?.enabled ||
            cosmosConfig.modelsOmni.superImage2Video64B?.enabled ||
            cosmosConfig.modelsOmni.edge4B?.enabled ||
            cosmosConfig.modelsOmni.edgeReason4B?.enabled ||
            cosmosConfig.modelsOmni.nanoReason16B?.enabled;

        let containerImage: DockerImageAsset | null = null;
        if (anyEnabled && !props.codeBuildImageUri) {
            containerImage = new DockerImageAsset(this, "CosmosContainerImage", {
                directory: path.join(
                    __dirname,
                    "../../../../../../../../backendPipelines/genAi/nvidia/cosmos/3/container"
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

        const containerExecutionRole = new iam.Role(this, "CosmosContainerExecutionRole", {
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
                    resources: [cosmosEfs.fileSystemArn],
                }),
            ],
        });

        const containerJobRole = new iam.Role(this, "CosmosContainerJobRole", {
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
        tagRuntimeBucketAccess(containerJobRole, "read");

        /**
         * Batch Compute Environment
         * Shared across all Cosmos model types for GPU-accelerated inference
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
                "Security group for Cosmos 3 Batch compute environment with internet access",
            allowAllOutbound: true,
        });

        // Allow NFS traffic from Batch compute SG to EFS SG
        nfsSecurityGroup.addIngressRule(
            batchSecurityGroup,
            ec2.Port.tcp(2049),
            "Allow NFS from Cosmos 3 Batch compute to EFS"
        );

        // Determine small-tier instance types from the Nano model configs (or default). Every entry
        // must carry at least four GPUs: the Nano jobs reserve four so the container can shard the
        // checkpoint's parameters, and Batch cannot place them on a smaller instance.
        //
        // nano16B and nanoReason16B share this environment and its job queue, so the pool is the
        // intersection of the enabled keys' lists, as for the Super pool below; with only nano16B on it
        // is nano16B's list unchanged. With neither on it is a disabled-model fallback.
        const nanoTierKeys = [
            cosmosConfig.modelsOmni.nano16B,
            cosmosConfig.modelsOmni.nanoReason16B,
        ].filter((model) => model?.enabled);
        const instanceTypes =
            nanoTierKeys.length > 0
                ? Config.intersectInstanceTypes(nanoTierKeys.map((model) => model!.instanceTypes))
                : Config.unusedCosmosInstanceTypes(props.config.env.partition, [
                      "g6e.12xlarge",
                      "g6e.24xlarge",
                      "g6e.48xlarge",
                  ]);

        // Max vCPUs for the small (Nano) tier
        const maxVCpus = Math.max(...nanoTierKeys.map((model) => model!.maxVCpus), 48);

        // Warm instances hold GPU capacity so a job starts without waiting for an instance to launch.
        // The floor applies only when the Nano tier is ENABLED: this environment is the Nano tier's, and
        // a deployment with warm instances on and Nano off was holding GPU instances running for a tier
        // that can never receive a job. Nothing reported it, because an idle warm instance is what the
        // feature is for.
        //
        // The Super tier hardcodes minvCpus 0 below, so warm instances are a Nano-tier feature only.
        // 48 vCPUs is one g6e.12xlarge, the smallest instance type this tier accepts; an operator who
        // configures a larger type gets fewer warm instances than the count says, which is a separate
        // sizing question from whether the floor should exist at all.
        const nanoTierEnabled = nanoTierKeys.length > 0;
        const minVCpus =
            nanoTierEnabled && cosmosConfig.useWarmInstances && cosmosConfig.warmInstanceCount > 0
                ? cosmosConfig.warmInstanceCount * 48
                : 0;

        // Build user data for EFS mount on Batch instances
        const userData = `MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="==MYBOUNDARY=="

--==MYBOUNDARY==
Content-Type: text/x-shellscript; charset="us-ascii"

#!/bin/bash
yum install -y amazon-efs-utils
mkdir -p /mnt/efs/cosmos-models
mount -t efs -o tls ${cosmosEfs.fileSystemId}:/ /mnt/efs/cosmos-models
echo "${cosmosEfs.fileSystemId}:/ /mnt/efs/cosmos-models efs _netdev,tls 0 0" >> /etc/fstab
chown -R 10000:10000 /mnt/efs/cosmos-models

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
                                value: `VAMS-Cosmos3-Nano-Batch`,
                            },
                        ],
                    },
                ],
            },
        });

        const batchEnvironment = new batch.CfnComputeEnvironment(this, "Cosmos3GpuComputeEnv", {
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

        const batchJobQueue = new batch.CfnJobQueue(this, "CosmosBatchJobQueue", {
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
         * Large GPU Compute Environment for Super (64B) models (conditional)
         * Multi-GPU instances with 1024 GB EBS for larger model weights
         */
        const anySuperEnabled =
            cosmosConfig.modelsOmni.super64B?.enabled ||
            cosmosConfig.modelsOmni.superText2Image64B?.enabled ||
            cosmosConfig.modelsOmni.superImage2Video64B?.enabled;

        let batchEnvironmentSuper: batch.CfnComputeEnvironment | undefined;
        let batchJobQueueSuper: batch.CfnJobQueue | undefined;

        if (anySuperEnabled) {
            // The pool every enabled Super variant permits. These variants share this one compute
            // environment and its job queue, and Batch cannot tell which variant a job came from, so
            // an instance type only one variant allows could receive another variant's job. Taking the
            // intersection is what makes each variant's list mean what the configuration reference says
            // it means; getConfig() rejects a configuration whose enabled variants share no type.
            const instanceTypesSuper = Config.intersectInstanceTypes([
                cosmosConfig.modelsOmni.super64B?.enabled
                    ? cosmosConfig.modelsOmni.super64B.instanceTypes
                    : undefined,
                cosmosConfig.modelsOmni.superText2Image64B?.enabled
                    ? cosmosConfig.modelsOmni.superText2Image64B.instanceTypes
                    : undefined,
                cosmosConfig.modelsOmni.superImage2Video64B?.enabled
                    ? cosmosConfig.modelsOmni.superImage2Video64B.instanceTypes
                    : undefined,
            ]);

            const maxVCpusSuper = Math.max(
                cosmosConfig.modelsOmni.super64B?.enabled
                    ? cosmosConfig.modelsOmni.super64B.maxVCpus
                    : 0,
                cosmosConfig.modelsOmni.superText2Image64B?.enabled
                    ? cosmosConfig.modelsOmni.superText2Image64B.maxVCpus
                    : 0,
                cosmosConfig.modelsOmni.superImage2Video64B?.enabled
                    ? cosmosConfig.modelsOmni.superImage2Video64B.maxVCpus
                    : 0,
                96
            );

            // Build user data for EFS mount on Super Batch instances
            const userDataSuper = `MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="==MYBOUNDARY=="

--==MYBOUNDARY==
Content-Type: text/x-shellscript; charset="us-ascii"

#!/bin/bash
yum install -y amazon-efs-utils
mkdir -p /mnt/efs/cosmos-models
mount -t efs -o tls ${cosmosEfs.fileSystemId}:/ /mnt/efs/cosmos-models
echo "${cosmosEfs.fileSystemId}:/ /mnt/efs/cosmos-models efs _netdev,tls 0 0" >> /etc/fstab
chown -R 10000:10000 /mnt/efs/cosmos-models

--==MYBOUNDARY==--
`;

            const launchTemplateSuper = new ec2.CfnLaunchTemplate(
                this,
                "BatchLaunchTemplateSuper",
                {
                    launchTemplateData: {
                        blockDeviceMappings: [
                            {
                                deviceName: "/dev/xvda",
                                ebs: {
                                    volumeSize: 1024,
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
                        userData: cdk.Fn.base64(userDataSuper),
                        tagSpecifications: [
                            {
                                resourceType: "instance",
                                tags: [
                                    {
                                        key: "Name",
                                        value: `VAMS-Cosmos3-Super-Batch`,
                                    },
                                ],
                            },
                        ],
                    },
                }
            );

            batchEnvironmentSuper = new batch.CfnComputeEnvironment(
                this,
                "Cosmos3GpuComputeEnvSuper",
                {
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
                        minvCpus: 0,
                        maxvCpus: maxVCpusSuper * 2,
                        desiredvCpus: 0,
                        instanceTypes: instanceTypesSuper,
                        ec2Configuration: [
                            {
                                imageType: "ECS_AL2023_NVIDIA",
                            },
                        ],
                        subnets: props.pipelineSubnets.map((subnet) => subnet.subnetId),
                        securityGroupIds: [batchSecurityGroup.securityGroupId],
                        instanceRole: instanceProfile.attrArn,
                        launchTemplate: {
                            launchTemplateId: launchTemplateSuper.ref,
                            // Pinned to this template's own latest version, not "$Latest". Batch does not read
                            // the launch template when an instance launches: it MERGES it with its own bootstrap
                            // into a Batch-managed copy when the compute environment is created or updated.
                            // "$Latest" is a constant, so a new template version is not a change to the
                            // environment -- CloudFormation updates nothing and Batch goes on handing instances a
                            // stale merge, which is how the encoding fix above reached no instance at all.
                            version: launchTemplateSuper.attrLatestVersionNumber,
                        },
                    },
                }
            );

            batchJobQueueSuper = new batch.CfnJobQueue(this, "CosmosBatchJobQueueSuper", {
                state: "ENABLED",
                priority: 1,
                computeEnvironmentOrder: [
                    {
                        order: 1,
                        computeEnvironment: batchEnvironmentSuper.ref,
                    },
                ],
            });
        }

        /**
         * Edge GPU Compute Environment for Cosmos3-Edge (conditional)
         * One-GPU instances shared by edge4B and edgeReason4B. Built like the Nano environment above
         * (service-linked role, progressive allocation, current AMI, launch template pinned to its
         * latest version); minvCpus is 0, as for the Super tier, so warm instances stay a Nano feature.
         */
        const edgeTierKeys = [
            cosmosConfig.modelsOmni.edge4B,
            cosmosConfig.modelsOmni.edgeReason4B,
        ].filter((model) => model?.enabled);

        let batchEnvironmentEdge: batch.CfnComputeEnvironment | undefined;
        let batchJobQueueEdge: batch.CfnJobQueue | undefined;

        if (edgeTierKeys.length > 0) {
            // The pool every enabled Edge key permits (intersectInstanceTypes, as for the Super tier);
            // getConfig() rejects keys that share no type.
            const instanceTypesEdge = Config.intersectInstanceTypes(
                edgeTierKeys.map((model) => model!.instanceTypes)
            );
            const maxVCpusEdge = Math.max(...edgeTierKeys.map((model) => model!.maxVCpus), 8);

            const userDataEdge = `MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="==MYBOUNDARY=="

--==MYBOUNDARY==
Content-Type: text/x-shellscript; charset="us-ascii"

#!/bin/bash
yum install -y amazon-efs-utils
mkdir -p /mnt/efs/cosmos-models
mount -t efs -o tls ${cosmosEfs.fileSystemId}:/ /mnt/efs/cosmos-models
echo "${cosmosEfs.fileSystemId}:/ /mnt/efs/cosmos-models efs _netdev,tls 0 0" >> /etc/fstab
chown -R 10000:10000 /mnt/efs/cosmos-models

--==MYBOUNDARY==--
`;

            const launchTemplateEdge = new ec2.CfnLaunchTemplate(this, "BatchLaunchTemplateEdge", {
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
                    // Fn.base64, not Buffer.from(): the script carries the EFS id token (see the Nano
                    // launch template above).
                    userData: cdk.Fn.base64(userDataEdge),
                    tagSpecifications: [
                        {
                            resourceType: "instance",
                            tags: [
                                {
                                    key: "Name",
                                    value: `VAMS-Cosmos3-Edge-Batch`,
                                },
                            ],
                        },
                    ],
                },
            });

            batchEnvironmentEdge = new batch.CfnComputeEnvironment(
                this,
                "Cosmos3GpuComputeEnvEdge",
                {
                    type: "MANAGED",
                    state: "ENABLED",
                    // Service-linked role and replaceComputeEnvironment false, so the launch template,
                    // instance types, subnets and security groups update in place (see the Nano
                    // environment above).
                    replaceComputeEnvironment: false,
                    computeResources: {
                        type: "EC2",
                        allocationStrategy: "BEST_FIT_PROGRESSIVE",
                        updateToLatestImageVersion: true,
                        minvCpus: 0,
                        maxvCpus: maxVCpusEdge * 2,
                        desiredvCpus: 0,
                        instanceTypes: instanceTypesEdge,
                        ec2Configuration: [
                            {
                                imageType: "ECS_AL2023_NVIDIA",
                            },
                        ],
                        subnets: props.pipelineSubnets.map((subnet) => subnet.subnetId),
                        securityGroupIds: [batchSecurityGroup.securityGroupId],
                        instanceRole: instanceProfile.attrArn,
                        launchTemplate: {
                            launchTemplateId: launchTemplateEdge.ref,
                            version: launchTemplateEdge.attrLatestVersionNumber,
                        },
                    },
                }
            );

            batchJobQueueEdge = new batch.CfnJobQueue(this, "CosmosBatchJobQueueEdge", {
                state: "ENABLED",
                priority: 1,
                computeEnvironmentOrder: [
                    {
                        order: 1,
                        computeEnvironment: batchEnvironmentEdge.ref,
                    },
                ],
            });
        }

        /**
         * Container image reference for job definitions
         * If codeBuildImageUri is provided, use that directly.
         * Otherwise, resolve via DockerImageAsset + ECS temp task definition.
         */
        let containerImageName: string | undefined;
        if (props.codeBuildImageUri) {
            // Use CodeBuild-built image from ECR
            containerImageName = props.codeBuildImageUri;
        } else if (containerImage) {
            // Fall back to inline DockerImageAsset build
            const tempTaskDef = new ecs.TaskDefinition(this, "TempTaskDef", {
                compatibility: ecs.Compatibility.EC2,
            });
            const container = tempTaskDef.addContainer("Container", {
                image: ecs.ContainerImage.fromDockerImageAsset(containerImage),
                memoryLimitMiB: 1024,
                logging: ecs.LogDrivers.awsLogs({
                    streamPrefix: "batch-temp",
                }),
            });
            suppressCdkNagEcrAuthTokenWildcard(tempTaskDef);
            containerImageName = container.imageName;
        }

        /**
         * Shared Lambda Functions
         */
        const constructPipelineFunction = buildConstructPipelineFunction(
            this,
            props.lambdaCommonBaseLayer,
            props.config,
            props.vpc,
            props.pipelineSubnets,
            props.pipelineSecurityGroups,
            props.storageResources.encryption.kmsKey
        );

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

        /**
         * Helper to create per-model resources (job definition, SFN, lambdas, registration)
         */
        const createModelResources = (
            modelKey: string,
            variant: string,
            taskMode: string,
            pipelineId: string,
            pipelineDescription: string,
            isAutoRegister: boolean,
            autoTriggerExtensions: string,
            outputType: string,
            containerImageName: string,
            computeEnv: batch.CfnComputeEnvironment,
            jobQueue: batch.CfnJobQueue,
            gpuCount: number,
            memoryMb: number,
            vcpus: number
        ) => {
            // Batch Job Definition
            const jobDefName = `Cosmos3GpuJob-${modelKey}-${
                props.config.name + "_" + props.config.app.baseStackName
            }`;

            const containerProperties: any = {
                image: containerImageName,
                vcpus: vcpus,
                memory: memoryMb,
                jobRoleArn: containerJobRole.roleArn,
                executionRoleArn: containerExecutionRole.roleArn,
                command: ["python", "__main__.py"],
                // Not privileged, and no device list (#2196, as #1840 for GR00T): the GPU resource
                // requirement gives a job its cards through the ECS GPU AMI's NVIDIA runtime, which maps
                // the devices of the cards Batch assigned. A privileged container sees every card of the
                // host, and a fixed /dev/nvidia0 mapping names the first card whichever one the job was
                // given, so two jobs on a multi-GPU instance ran on the same card.
                resourceRequirements: [
                    {
                        type: "GPU",
                        value: String(gpuCount),
                    },
                ],
                linuxParameters: {
                    sharedMemorySize: 32768,
                },
                environment: [
                    { name: "MODEL_VARIANT", value: variant },
                    { name: "TASK_MODE", value: taskMode },
                    { name: "NUM_GPUS", value: String(gpuCount) },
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
                        sourceVolume: "cosmos-models",
                        containerPath: "/mnt/efs/cosmos-models",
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
                        name: "cosmos-models",
                        host: {
                            sourcePath: "/mnt/efs/cosmos-models",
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

            const batchJobDefinition = new batch.CfnJobDefinition(this, `BatchJobDef-${modelKey}`, {
                // No explicit name - let CDK auto-generate to allow CloudFormation replacements
                type: "container",
                containerProperties,
                retryStrategy: {
                    attempts: 1,
                },
                timeout: {
                    attemptDurationSeconds: NVIDIA_BATCH_ATTEMPT_DURATION.toSeconds(),
                },
            });

            /**
             * Step Functions State Machine for this model
             */

            const successState = new sfn.Succeed(this, `SuccessState-${modelKey}`, {
                comment: `Cosmos 3 ${modelKey} pipeline returned SUCCESS`,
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

            // error handler passthrough - Construct Pipeline Lambda.
            //
            // Without it a failure in the FIRST state ends the execution before PipelineEndTask runs,
            // and PipelineEndTask is the only state that resolves the parent workflow's task token.
            // The parent's waitForCallback task then stays RUNNING for its whole taskTimeout — eight
            // hours on these pipelines — for a job that failed in under a second.
            const handleConstructPipelineError = new sfn.Pass(
                this,
                `HandleConstructPipelineError-${modelKey}`,
                { resultPath: "$" }
            ).next(pipeLineEndTask);

            const constructPipelineTask = new tasks.LambdaInvoke(
                this,
                `ConstructPipelineTask-${modelKey}`,
                {
                    lambdaFunction: constructPipelineFunction,
                    outputPath: "$.Payload",
                }
            ).addCatch(handleConstructPipelineError, {
                resultPath: "$.error",
            });

            const batchJob = new TaggedBatchSubmitJob(this, `CosmosBatchJob-${modelKey}`, {
                jobTags: pipelineJobTags(props.config, VAMS_PIPELINE_TAG_VALUES.nvidiaCosmos3),
                jobName: sfn.JsonPath.stringAt("$.jobName"),
                jobDefinitionArn: batchJobDefinition.attrJobDefinitionArn,
                jobQueueArn: jobQueue.ref,
                containerOverrides: {
                    command: [...sfn.JsonPath.listAt("$.definition")],
                    environment: {
                        AWS_REGION: region,
                        // Input configuration + metadata are read by the container from S3 (their
                        // locations travel in the pipeline definition / command JSON); they are no
                        // longer injected as inline env vars.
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

            const stateMachineLogGroup = new logs.LogGroup(this, `Cosmos3-${modelKey}-LogGroup`, {
                logGroupName:
                    `/aws/vendedlogs/VAMSstateMachine-Cosmos3-${modelKey}` +
                    generateUniqueNameHash(
                        props.config.env.coreStackName,
                        props.config.env.account,
                        `Cosmos3-${modelKey}-StateMachineLogGroup`,
                        10
                    ),
                // Encrypted with the shared VAMS CMK when the deployment enables one; undefined leaves the
                // CloudWatch Logs AWS-managed key. The key policy already admits the Logs service principal.
                encryptionKey: props.storageResources.encryption.kmsKey,
                retention: logs.RetentionDays.ONE_YEAR,
                removalPolicy: RemovalPolicy.DESTROY,
            });

            const pipelineStateMachine = new sfn.StateMachine(
                this,
                `Cosmos3-${modelKey}-StateMachine`,
                {
                    definitionBody: sfn.DefinitionBody.fromChainable(sfnDefinition),
                    // ENVELOPES the Batch attempt (attemptDurationSeconds 28800) rather than matching
                    // it. An execution-level States.Timeout is not routed through any task's Catch, so
                    // an equal timeout means a job that runs the full attempt duration cuts the
                    // execution off at the same instant — pipelineEnd never runs, and the parent
                    // workflow's task token is never released. The hour of margin is what lets the Batch
                    // task fail on its own terms and reach the callback. Matches the four sibling GPU
                    // pipelines, which all use 9 hours against the same 8-hour attempt.
                    timeout: Duration.hours(9),
                    logs: stateMachineLogs(stateMachineLogGroup),
                    tracingEnabled: true,
                }
            );

            suppressBatchJobTaggingNag(pipelineStateMachine);
            // Step Functions cancels the submitted Batch job when the execution stops, which needs
            // TerminateJob. Without it an abort leaves the GPU job running to its attempt limit — eight
            // hours on a g6e or p5 instance — and the execution reports stopped while the compute is
            // still billing. DescribeJobs is granted alongside it because the `.sync` integration reads
            // the job's terminal state; this deployment's managed EventBridge rule happens to deliver
            // that today, so its absence was not visible in a successful run. Batch job ids are
            // runtime-generated with no name pattern to scope on, so both actions take a wildcard
            // resource. Matches cosmosReason, cosmosTransfer and gr00tFinetune.
            pipelineStateMachine.addToRolePolicy(
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: ["batch:DescribeJobs", "batch:TerminateJob"],
                    resources: ["*"],
                })
            );

            /**
             * Lambda: openPipeline (model-specific, bound to model's state machine)
             */
            const allowedInputFileExtensions = ".mp4,.mov,.jpg,.jpeg,.png,.webp";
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
                    jobDefinitionName: jobDefinitionNameFromRef(batchJobDefinition.ref),
                    batchStateName: batchJob.startState.stateId,
                },
                props.storageResources.encryption.kmsKey,
                modelKey // Use modelKey (unique per model, e.g., "nano16B") not variant
            );

            /**
             * Lambda: vamsExecute (model-specific)
             */
            const vamsExecuteFunction = buildVamsExecuteCosmos3PipelineFunction(
                this,
                props.lambdaCommonBaseLayer,
                openPipelineFunction,
                props.config,
                props.vpc,
                props.pipelineSubnets,
                props.storageResources.encryption.kmsKey,
                modelKey
            );

            /**
             * Auto-Registration with VAMS (V2 vamsSchema bundle -> V2 pipeline/workflow/template
             * tables). Each model variant has its own per-model bundle under vamsSchema/<variant>.
             */
            if (isAutoRegister) {
                new VamsSchemaRegistration(this, `Cosmos3-${modelKey}-Registration`, {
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
                        "cosmos",
                        "3",
                        "vamsSchema",
                        // Synth-time path built from __dirname and the deployment config's typed
                        // model selection; CDK resolves it on the operator's machine, never from
                        // request input.
                        // nosemgrep: javascript.lang.security.audit.path-traversal.path-join-resolve-traversal.path-join-resolve-traversal
                        variant
                    ),
                    resourceOverrides: {
                        lambdaName: vamsExecuteFunction.functionName,
                    },
                    idOverrides: {
                        pipelineId: pipelineId,
                        workflowId: pipelineId,
                    },
                    triggerEnabled: autoTriggerExtensions !== "",
                });
            }

            return {
                vamsExecuteFunction,
                pipelineStateMachine,
            };
        };

        /**
         * Per-Model Resources: Nano 16B (small tier)
         */
        if (cosmosConfig.modelsOmni.nano16B?.enabled) {
            const nano = createModelResources(
                "nano16B",
                "nano",
                "text2video",
                "nvidia-cosmos3-nano",
                "NVIDIA Cosmos 3 Nano (16B) omni world model",
                cosmosConfig.modelsOmni.nano16B.autoRegisterWithVAMS === true,
                cosmosConfig.modelsOmni.nano16B.autoTriggerOnFileExtensionsUpload || "",
                ".mp4",
                containerImageName!,
                batchEnvironment,
                batchJobQueue,
                // Four GPUs, so the container shards the 16B checkpoint's parameters across them.
                // On one L40S the weights leave too little of its 44.4 GiB for the activations of a
                // full-length sequence, and every g6e size carries the same 48 GB GPU — a larger
                // instance adds devices, not device memory, so the reservation is what unlocks them.
                // vCPU and memory follow the Super tier's share of its host (half the vCPUs, under
                // two thirds of the RAM) rather than the whole instance, leaving room for the ECS
                // agent. This is why the tier's instance types must all carry at least four GPUs,
                // which getConfig() validates against the same constant.
                Config.COSMOS3_NANO_GPU_COUNT,
                240000,
                32
            );

            this.pipelineCosmos3Nano16BVamsLambdaFunctionName =
                nano.vamsExecuteFunction.functionName;

            new CfnOutput(this, "Cosmos3Nano16BLambdaFunctionName", {
                value: nano.vamsExecuteFunction.functionName,
                description:
                    "The Cosmos 3 Nano 16B Pipeline Lambda Function Name to use in a VAMS Pipeline",
            });
        }

        /**
         * Per-Model Resources: Super 64B (multi-GPU tier)
         */
        if (cosmosConfig.modelsOmni.super64B?.enabled) {
            const sup = createModelResources(
                "super64B",
                "super",
                "text2video",
                "nvidia-cosmos3-super",
                "NVIDIA Cosmos 3 Super (64B) omni world model",
                cosmosConfig.modelsOmni.super64B.autoRegisterWithVAMS === true,
                cosmosConfig.modelsOmni.super64B.autoTriggerOnFileExtensionsUpload || "",
                ".mp4",
                containerImageName!,
                batchEnvironmentSuper!,
                batchJobQueueSuper!,
                8,
                480000,
                96
            );

            this.pipelineCosmos3Super64BVamsLambdaFunctionName =
                sup.vamsExecuteFunction.functionName;

            new CfnOutput(this, "Cosmos3Super64BLambdaFunctionName", {
                value: sup.vamsExecuteFunction.functionName,
                description:
                    "The Cosmos 3 Super 64B Pipeline Lambda Function Name to use in a VAMS Pipeline",
            });
        }

        /**
         * Per-Model Resources: Super Text2Image 64B (multi-GPU tier)
         */
        if (cosmosConfig.modelsOmni.superText2Image64B?.enabled) {
            const t2i = createModelResources(
                "superText2Image64B",
                "super-text2image",
                "text2image",
                "nvidia-cosmos3-super-text2image",
                "NVIDIA Cosmos 3 Super Text2Image (64B)",
                cosmosConfig.modelsOmni.superText2Image64B.autoRegisterWithVAMS === true,
                "",
                ".png",
                containerImageName!,
                batchEnvironmentSuper!,
                batchJobQueueSuper!,
                8,
                480000,
                96
            );

            this.pipelineCosmos3SuperText2Image64BVamsLambdaFunctionName =
                t2i.vamsExecuteFunction.functionName;

            // pragma: allowlist nextline secret
            new CfnOutput(this, "Cosmos3SuperText2Image64BLambdaFunctionName", {
                value: t2i.vamsExecuteFunction.functionName,
                description:
                    "The Cosmos 3 Super Text2Image 64B Pipeline Lambda Function Name to use in a VAMS Pipeline",
            });
        }

        /**
         * Per-Model Resources: Super Image2Video 64B (multi-GPU tier)
         */
        if (cosmosConfig.modelsOmni.superImage2Video64B?.enabled) {
            const i2v = createModelResources(
                "superImage2Video64B",
                "super-image2video",
                "image2video",
                "nvidia-cosmos3-super-image2video",
                "NVIDIA Cosmos 3 Super Image2Video (64B)",
                cosmosConfig.modelsOmni.superImage2Video64B.autoRegisterWithVAMS === true,
                cosmosConfig.modelsOmni.superImage2Video64B.autoTriggerOnFileExtensionsUpload || "",
                ".mp4",
                containerImageName!,
                batchEnvironmentSuper!,
                batchJobQueueSuper!,
                8,
                480000,
                96
            );

            this.pipelineCosmos3SuperImage2Video64BVamsLambdaFunctionName =
                i2v.vamsExecuteFunction.functionName;

            // pragma: allowlist nextline secret
            new CfnOutput(this, "Cosmos3SuperImage2Video64BLambdaFunctionName", {
                value: i2v.vamsExecuteFunction.functionName,
                description:
                    "The Cosmos 3 Super Image2Video 64B Pipeline Lambda Function Name to use in a VAMS Pipeline",
            });
        }

        /**
         * Per-Model Resources: Edge 4B (one-GPU tier)
         */
        if (cosmosConfig.modelsOmni.edge4B?.enabled) {
            const edge = createModelResources(
                "edge4B",
                "edge",
                "text2video",
                "nvidia-cosmos3-edge",
                "NVIDIA Cosmos 3 Edge (4B) omni world model",
                cosmosConfig.modelsOmni.edge4B.autoRegisterWithVAMS === true,
                cosmosConfig.modelsOmni.edge4B.autoTriggerOnFileExtensionsUpload || "",
                ".mp4",
                containerImageName!,
                batchEnvironmentEdge!,
                batchJobQueueEdge!,
                // One GPU, single-GPU launch (no torchrun). vCPU and memory fit the smallest
                // instance the default pool names (g6e.2xlarge: 8 vCPUs, 64 GiB), which getConfig()
                // checks against the same constants.
                Config.COSMOS3_EDGE_GPU_COUNT,
                Config.COSMOS3_EDGE_JOB_MEMORY_MIB,
                Config.COSMOS3_EDGE_JOB_VCPUS
            );

            this.pipelineCosmos3Edge4BVamsLambdaFunctionName =
                edge.vamsExecuteFunction.functionName;

            new CfnOutput(this, "Cosmos3Edge4BLambdaFunctionName", {
                value: edge.vamsExecuteFunction.functionName,
                description:
                    "The Cosmos 3 Edge 4B Pipeline Lambda Function Name to use in a VAMS Pipeline",
            });
        }

        /**
         * Per-Model Resources: Edge 4B reasoning (one-GPU tier, shares the Edge environment)
         */
        if (cosmosConfig.modelsOmni.edgeReason4B?.enabled) {
            const edgeReason = createModelResources(
                "edgeReason4B",
                "edge-reason",
                "reasoner",
                "nvidia-cosmos3-edge-reason",
                "NVIDIA Cosmos 3 Edge Reason (4B)",
                cosmosConfig.modelsOmni.edgeReason4B.autoRegisterWithVAMS === true,
                cosmosConfig.modelsOmni.edgeReason4B.autoTriggerOnFileExtensionsUpload || "",
                ".json",
                containerImageName!,
                batchEnvironmentEdge!,
                batchJobQueueEdge!,
                Config.COSMOS3_EDGE_GPU_COUNT,
                Config.COSMOS3_EDGE_JOB_MEMORY_MIB,
                Config.COSMOS3_EDGE_JOB_VCPUS
            );

            this.pipelineCosmos3EdgeReason4BVamsLambdaFunctionName =
                edgeReason.vamsExecuteFunction.functionName;

            new CfnOutput(this, "Cosmos3EdgeReason4BLambdaFunctionName", {
                value: edgeReason.vamsExecuteFunction.functionName,
                description:
                    "The Cosmos 3 Edge Reason 4B Pipeline Lambda Function Name to use in a VAMS Pipeline",
            });
        }

        /**
         * Per-Model Resources: Nano 16B reasoning (shares the Nano environment)
         */
        if (cosmosConfig.modelsOmni.nanoReason16B?.enabled) {
            const nanoReason = createModelResources(
                "nanoReason16B",
                "nano-reason",
                "reasoner",
                "nvidia-cosmos3-nano-reason",
                "NVIDIA Cosmos 3 Nano Reason (16B)",
                cosmosConfig.modelsOmni.nanoReason16B.autoRegisterWithVAMS === true,
                cosmosConfig.modelsOmni.nanoReason16B.autoTriggerOnFileExtensionsUpload || "",
                ".json",
                containerImageName!,
                batchEnvironment,
                batchJobQueue,
                // The same four-GPU reservation and share of the host as Nano generation: the
                // reasoner loads the same sharded 16B checkpoint.
                Config.COSMOS3_NANO_GPU_COUNT,
                240000,
                32
            );

            this.pipelineCosmos3NanoReason16BVamsLambdaFunctionName =
                nanoReason.vamsExecuteFunction.functionName;

            new CfnOutput(this, "Cosmos3NanoReason16BLambdaFunctionName", {
                value: nanoReason.vamsExecuteFunction.functionName,
                description:
                    "The Cosmos 3 Nano Reason 16B Pipeline Lambda Function Name to use in a VAMS Pipeline",
            });
        }

        /**
         * CDK Nag Suppressions
         */
        const reason =
            "Cosmos 3 pipeline Lambdas read asset objects whose keys are created after deployment, so the S3 resource cannot be enumerated at synthesis.";

        addIamNagSuppressions(this, [
            {
                id: "AwsSolutions-IAM5",
                reason: reason,
                appliesTo: [
                    {
                        regex: "/^Resource::.*openPipeline/ServiceRole/.*/g",
                    },
                ],
            },
            {
                id: "AwsSolutions-IAM5",
                reason: reason,
                appliesTo: [
                    {
                        regex: "/^Resource::.*Cosmos3.*StateMachine/Role/.*/g",
                    },
                ],
            },
            {
                id: "AwsSolutions-IAM5",
                reason: reason,
                appliesTo: [
                    {
                        regex: "/^Resource::.*pipelineEnd/ServiceRole/.*/g",
                    },
                ],
            },
            {
                id: "AwsSolutions-IAM5",
                reason: reason,
                appliesTo: [
                    {
                        regex: "/^Resource::.*vamsExecuteCosmos.*Pipeline/ServiceRole/.*/g",
                    },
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
                reason: "ECS Containers require access to objects in asset buckets and model cache bucket for Cosmos inference",
            },
        ]);

        addIamNagSuppressions(containerJobRole, [
            {
                id: "AwsSolutions-IAM4",
                reason: NAG_REASON_ECS_TASK_EXECUTION_MANAGED,
            },
            {
                id: "AwsSolutions-IAM5",
                reason: "ECS Containers require access to objects in asset buckets, model cache, and EFS for Cosmos model weights",
            },
        ]);

        addIamNagSuppressions(instanceRole, [
            {
                id: "AwsSolutions-IAM4",
                reason: "The ECS Instance Role for EC2 Batch Compute Environment requires AmazonEC2ContainerServiceforEC2Role managed policy",
            },
        ]);

        // State machine role suppressions for each enabled model
        const modelKeys = [];
        if (cosmosConfig.modelsOmni.nano16B?.enabled) modelKeys.push("nano16B");
        if (cosmosConfig.modelsOmni.super64B?.enabled) modelKeys.push("super64B");
        if (cosmosConfig.modelsOmni.superText2Image64B?.enabled)
            modelKeys.push("superText2Image64B");
        if (cosmosConfig.modelsOmni.superImage2Video64B?.enabled)
            modelKeys.push("superImage2Video64B");
        if (cosmosConfig.modelsOmni.edge4B?.enabled) modelKeys.push("edge4B");
        if (cosmosConfig.modelsOmni.edgeReason4B?.enabled) modelKeys.push("edgeReason4B");
        if (cosmosConfig.modelsOmni.nanoReason16B?.enabled) modelKeys.push("nanoReason16B");

        for (const modelKey of modelKeys) {
            addRoleDefaultPolicySuppressionsByPath(
                Stack.of(this),
                `/${this.toString()}/Cosmos3-${modelKey}-StateMachine/Role/DefaultPolicy/Resource`,
                [
                    {
                        id: "AwsSolutions-IAM5",
                        reason: "AWS Batch generates a job id at submit time, so the job this state machine terminates cannot be named at synthesis.",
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
        }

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
