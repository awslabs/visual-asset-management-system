/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */
import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as ecr from "aws-cdk-lib/aws-ecr";
import * as codebuild from "aws-cdk-lib/aws-codebuild";
import * as s3assets from "aws-cdk-lib/aws-s3-assets";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as cr from "aws-cdk-lib/custom-resources";
import * as path from "path";
import { Stack, RemovalPolicy, Duration } from "aws-cdk-lib";
import { NagSuppressions } from "cdk-nag";
import * as Config from "../../../../../../config/config";
import { contentImageTag } from "../../../../../helper/containerImageTag";
import {
    NAG_IAM4_LAMBDA_BASIC_EXECUTION_POLICY,
    NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC,
    addIamNagSuppressions,
} from "../../../../../helper/security";
import { codeBuildTriggerCode } from "../../../constructs/codeBuildTrigger";
import { POINT_CLOUD_LABELING_CONTAINER_DIR } from "./upstreamSourceSync";

/** Parallel compiler jobs for the native extensions in the image build (nvcc memory is the limit). */
export const POINT_CLOUD_LABELING_BUILD_MAX_JOBS = "8";

/** The longest an image build may run. The first, uncached build compiles CUDA extensions. */
export const POINT_CLOUD_LABELING_BUILD_TIMEOUT = Duration.hours(5);

export interface PointCloudLabelingCodeBuildConstructProps extends cdk.StackProps {
    config: Config.Config;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    /** `storageResources.encryption.kmsKey`: the shared VAMS key, undefined when the CMK is off. */
    kmsKey?: kms.IKey;
}

export interface PointCloudLabelingEcrRepo {
    repository: ecr.Repository;
    /** Content-addressed tag the build pushes and the Batch job definition consumes. */
    imageTag: string;
    codeBuildProjectName: string;
}

/**
 * Builds the Point Cloud Labeling container image in CodeBuild and pushes it to ECR, so the large
 * CUDA image is never built on the deployer's machine.
 *
 * Creates an ECR repository, an S3 asset of the container directory, a CodeBuild project with
 * Docker layer caching, and a custom resource that starts the build on create and update.
 */
export class PointCloudLabelingCodeBuildConstruct extends Construct {
    public pointCloudLabelingRepo: PointCloudLabelingEcrRepo;

    constructor(parent: Construct, name: string, props: PointCloudLabelingCodeBuildConstructProps) {
        super(parent, name);

        const region = Stack.of(this).region;
        const account = Stack.of(this).account;

        // An explicit, short repository name. AWS Batch and Amazon ECS cap a container image
        // reference at 255 characters over the whole `<registry>/<repository>:<tag>` string, and the
        // name CDK generates from this construct's nested path is long enough to exceed it with the
        // 32-character content tag (infra/test/pipelines/containerImageReferenceLength.test.ts).
        //
        // Amazon ECR cannot change a repository's encryption after creation, and CloudFormation
        // cannot replace a custom-named resource under the same name, so the name carries `-kms` when
        // the key is used: switching the key creates the repository under the other name, the build
        // trigger re-fires on its new URI, and the old repository is deleted at cleanup.
        const repositoryName = [
            props.config.name,
            props.config.app.baseStackName,
            "pcl",
            ...(props.kmsKey ? ["kms"] : []),
        ]
            .join("-")
            .toLowerCase();

        // Imported by ARN so no grant CDK derives lands in the key policy of the storage nested
        // stack (infra/CLAUDE.md, encryption trap 2). Amazon ECR creates its own grants on the key,
        // and pushing and pulling need no permission on it.
        const encryptionKey = props.kmsKey
            ? kms.Key.fromKeyArn(this, "PointCloudLabelingEcrKmsKeyRef", props.kmsKey.keyArn)
            : undefined;
        const repository = new ecr.Repository(this, "EcrRepo-PointCloudLabeling", {
            repositoryName,
            encryption: encryptionKey
                ? ecr.RepositoryEncryption.KMS
                : ecr.RepositoryEncryption.AES_256,
            encryptionKey,
            removalPolicy: RemovalPolicy.DESTROY,
            emptyOnDelete: true,
            imageScanOnPush: true,
            lifecycleRules: [
                {
                    maxImageCount: 10,
                    description: "Keep last 10 images for point-cloud-labeling",
                },
            ],
        });

        // The parent builder syncs the pinned upstream sources into this directory before this
        // asset is created, so the upload carries the pinned-commit sources. The container tests are
        // left out so a test edit does not rebuild the image.
        const sourceAsset = new s3assets.Asset(this, "Source-PointCloudLabeling", {
            path: POINT_CLOUD_LABELING_CONTAINER_DIR,
            exclude: [
                ".git",
                "*.pyc",
                "__pycache__",
                ".venv",
                "node_modules",
                ".env",
                "tests",
                "tests/**",
            ],
        });

        // One content-addressed tag, handed to the build and to the job definition from this literal
        // so the two cannot name different images.
        const imageTag = contentImageTag(sourceAsset.assetHash);

        // The project runs in the pipeline's private subnets, which have NAT egress for pulling base
        // images and the pinned build dependencies.
        const project = new codebuild.Project(this, "CodeBuild-PointCloudLabeling", {
            description: "Build the Point Cloud Labeling container image and push it to ECR",
            environment: {
                buildImage: Config.CODEBUILD_BUILD_IMAGE,
                // X_LARGE for its disk and its cores: the CUDA base image and the compiled
                // extensions exceed what the smaller tiers provide.
                computeType: codebuild.ComputeType.X_LARGE,
                privileged: true,
                environmentVariables: {
                    ECR_REPO_URI: {
                        value: repository.repositoryUri,
                    },
                    IMAGE_TAG: {
                        value: imageTag,
                    },
                    AWS_ACCOUNT_ID: {
                        value: account,
                    },
                    AWS_DEFAULT_REGION: {
                        value: region,
                    },
                    MAX_JOBS: {
                        value: POINT_CLOUD_LABELING_BUILD_MAX_JOBS,
                    },
                },
            },
            vpc: props.vpc,
            subnetSelection: { subnets: props.pipelineSubnets },
            securityGroups: props.pipelineSecurityGroups,
            source: codebuild.Source.s3({
                bucket: sourceAsset.bucket,
                path: sourceAsset.s3ObjectKey,
            }),
            buildSpec: codebuild.BuildSpec.fromSourceFilename("buildspec.yml"),
            timeout: POINT_CLOUD_LABELING_BUILD_TIMEOUT,
            cache: codebuild.Cache.local(
                codebuild.LocalCacheMode.DOCKER_LAYER,
                codebuild.LocalCacheMode.CUSTOM
            ),
        });

        // Push and pull on this one repository, and read of the source asset.
        repository.grantPullPush(project);
        sourceAsset.grantRead(project);

        // ecr:GetAuthorizationToken is account-level and takes no repository ARN (docker login).
        project.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["ecr:GetAuthorizationToken"],
                resources: ["*"],
            })
        );

        // Custom resource: starts the build on create and update.
        const triggerFunction = new cdk.aws_lambda.Function(
            this,
            "BuildTrigger-PointCloudLabeling",
            {
                runtime: Config.LAMBDA_PYTHON_RUNTIME,
                handler: "index.handler",
                timeout: Duration.minutes(1),
                code: codeBuildTriggerCode(),
            }
        );
        triggerFunction.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["codebuild:StartBuild"],
                resources: [project.projectArn],
            })
        );

        const triggerProvider = new cr.Provider(this, "BuildProvider-PointCloudLabeling", {
            onEventHandler: triggerFunction,
        });

        // EcrRepositoryUri is a trigger input: CloudFormation calls the update handler only when a
        // property changes, and a key switch replaces the repository while ProjectName and
        // SourceHash stay the same. The new URI re-fires the build into the new, empty repository.
        new cdk.CustomResource(this, "BuildTriggerCR-PointCloudLabeling", {
            serviceToken: triggerProvider.serviceToken,
            properties: {
                ProjectName: project.projectName,
                SourceHash: sourceAsset.assetHash,
                EcrRepositoryUri: repository.repositoryUri,
            },
        });

        /**
         * CDK Nag suppressions
         */
        NagSuppressions.addResourceSuppressions(
            project,
            [
                {
                    id: "AwsSolutions-CB4",
                    reason: "The project uses the default AWS-managed encryption. Build output is a container image pushed to ECR, which has its own encryption.",
                },
                {
                    id: "AwsSolutions-CB3",
                    reason: "Privileged mode is required for container image builds in CodeBuild.",
                },
            ],
            true
        );

        // Applied with applyToChildren, so the reason covers every wildcard shape in the subtree.
        NagSuppressions.addResourceSuppressions(
            project,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "Three wildcard shapes, each required: ecr:GetAuthorizationToken is account-level and takes no repository ARN; the source-asset grant covers object keys under one bucket prefix; and CodeBuild writes to log streams and report groups whose names it generates per build.",
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            triggerProvider,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "The custom resource provider framework needs wildcard permissions for log group creation. This is CDK-managed infrastructure.",
                },
                {
                    id: "AwsSolutions-L1",
                    reason: "The custom resource provider framework Lambda runtime is managed by CDK and may not use the latest runtime version.",
                },
            ],
            true
        );
        addIamNagSuppressions(triggerProvider, [
            {
                id: "AwsSolutions-IAM4",
                reason: "The custom resource provider framework uses the AWS managed policy for basic Lambda execution. This is CDK-managed infrastructure.",
                appliesTo: [NAG_IAM4_LAMBDA_BASIC_EXECUTION_POLICY],
            },
            NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC,
        ]);

        NagSuppressions.addResourceSuppressions(
            triggerFunction,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "The build trigger Lambda role needs a wildcard for log stream creation under its log group.",
                },
            ],
            true
        );
        addIamNagSuppressions(triggerFunction, [
            {
                id: "AwsSolutions-IAM4",
                reason: "The build trigger Lambda uses the AWSLambdaBasicExecutionRole managed policy for CloudWatch logging.",
                appliesTo: [NAG_IAM4_LAMBDA_BASIC_EXECUTION_POLICY],
            },
            NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC,
        ]);

        this.pointCloudLabelingRepo = {
            repository,
            imageTag,
            codeBuildProjectName: project.projectName,
        };

        new cdk.CfnOutput(this, "PointCloudLabelingCodeBuildProject", {
            value: project.projectName,
            description:
                "CodeBuild project name for the Point Cloud Labeling container. Check build status, then run the pipeline once it prints SUCCEEDED: aws codebuild batch-get-builds --ids \"$(aws codebuild list-builds-for-project --project-name <value> --no-paginate --query 'ids[0]' --output text)\" --query 'builds[0].buildStatus' --output text",
        });
    }
}
