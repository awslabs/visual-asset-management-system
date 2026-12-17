/*
 * Asset Data Catalog add-on: builds the catalog pipeline's container image with AWS CodeBuild
 * (`app.addons.useAssetDataCatalog.catalog.useCodeBuild`) into an Amazon ECR repository VAMS owns.
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import { Duration, RemovalPolicy, Stack } from "aws-cdk-lib";
import * as codebuild from "aws-cdk-lib/aws-codebuild";
import * as ecr from "aws-cdk-lib/aws-ecr";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as s3assets from "aws-cdk-lib/aws-s3-assets";
import * as cr from "aws-cdk-lib/custom-resources";
import { NagSuppressions } from "cdk-nag";
import { Construct } from "constructs";
import * as Config from "../../../../../config/config";
import { contentImageTag } from "../../../../helper/containerImageTag";
import { Service } from "../../../../helper/service-helper";
import {
    NAG_IAM4_LAMBDA_BASIC_EXECUTION_POLICY,
    NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC,
    addIamNagSuppressions,
    suppressCdkNagEcrAuthTokenWildcard,
} from "../../../../helper/security";
import { codeBuildTriggerCode } from "../../../pipelines/constructs/codeBuildTrigger";
import { CATALOG_LAMBDA_DIR } from "../lambdaBuilder/assetDataCatalogFunctions";

export interface CatalogImageCodeBuildConstructProps {
    config: Config.Config;
    /** The shared VAMS key, undefined when the CMK is off. */
    kmsKey?: kms.IKey;
}

/** Files of the catalog source directory that are not part of the image build context. */
const SOURCE_EXCLUDES = [".git", "*.pyc", "__pycache__", ".venv", "node_modules", ".env", "tests"];

/**
 * The catalog image built in AWS CodeBuild from `backendPipelines/system/assetDataCatalog/lambda` (its Dockerfile
 * and `buildspec.yml`), the pattern of the core pipelines' `*CodeBuild` constructs. The build is synchronous for
 * CloudFormation (the shared build trigger starts it, `catalogImageBuildWait.is_complete` polls it), because AWS
 * Lambda validates a container image when the function is created: the image functions and the Fargate job
 * definition depend on `imageBuild`.
 */
export class CatalogImageCodeBuildConstruct extends Construct {
    public readonly repository: ecr.Repository;
    /** The repository for `DockerImageCode.fromEcr`: a reference, so the pull grant stays the conditioned one. */
    public readonly lambdaImageRepository: ecr.IRepository;
    /** Content-addressed tag the build pushes and every image consumer names. */
    public readonly imageTag: string;
    public readonly imageBuild: cdk.CustomResource;
    public readonly codeBuildProjectName: string;

    constructor(scope: Construct, id: string, props: CatalogImageCodeBuildConstructProps) {
        super(scope, id);
        const stack = Stack.of(this);

        // Named, so the image reference stays short for AWS Batch (255 characters); unique per deployment; `-kms`
        // with the CMK because Amazon ECR cannot change a repository's encryption in place.
        const repositoryName = [
            props.config.name,
            props.config.app.baseStackName,
            "datacatalog",
            ...(props.kmsKey ? ["kms"] : []),
        ]
            .join("-")
            .toLowerCase();
        const encryptionKey = props.kmsKey
            ? kms.Key.fromKeyArn(this, "CatalogEcrKmsKeyRef", props.kmsKey.keyArn)
            : undefined;
        this.repository = new ecr.Repository(this, "EcrRepo-AssetDataCatalog", {
            repositoryName,
            encryption: encryptionKey
                ? ecr.RepositoryEncryption.KMS
                : ecr.RepositoryEncryption.AES_256,
            encryptionKey,
            removalPolicy: RemovalPolicy.DESTROY,
            emptyOnDelete: true,
            imageScanOnPush: true,
            lifecycleRules: [{ maxImageCount: 10, description: "Keep the last 10 catalog images" }],
        });
        // The Lambda service pulls the image for functions of this account and Region only. CDK's own grant from
        // `DockerImageCode.fromEcr` names the service principal with no condition, so the image functions take
        // `lambdaImageRepository` (a reference, whose grant adds nothing) and this statement is the only one.
        this.repository.addToResourcePolicy(
            new iam.PolicyStatement({
                sid: "LambdaPullFromThisAccount",
                principals: [Service("LAMBDA").Principal],
                actions: ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
                conditions: {
                    StringEquals: { "aws:SourceAccount": stack.account },
                    ArnLike: {
                        "aws:SourceArn": `arn:${stack.partition}:lambda:${stack.region}:${stack.account}:function:*`,
                    },
                },
            })
        );
        this.lambdaImageRepository = ecr.Repository.fromRepositoryAttributes(
            this,
            "EcrRepoRef-AssetDataCatalog",
            {
                repositoryArn: this.repository.repositoryArn,
                repositoryName: this.repository.repositoryName,
            }
        );

        const sourceAsset = new s3assets.Asset(this, "Source-AssetDataCatalog", {
            path: CATALOG_LAMBDA_DIR,
            exclude: SOURCE_EXCLUDES,
        });
        // Content-addressed, supplied to the build and consumed by every image reference from this one literal.
        const imageTag = contentImageTag(sourceAsset.assetHash);
        this.imageTag = imageTag;

        const project = new codebuild.Project(this, "CodeBuild-AssetDataCatalog", {
            description: "Build the Asset Data Catalog pipeline container image and push to ECR",
            environment: {
                buildImage: Config.CODEBUILD_BUILD_IMAGE,
                computeType: codebuild.ComputeType.LARGE,
                privileged: true,
                environmentVariables: {
                    ECR_REPO_URI: { value: this.repository.repositoryUri },
                    IMAGE_TAG: {
                        value: imageTag,
                    },
                    AWS_ACCOUNT_ID: { value: stack.account },
                    AWS_DEFAULT_REGION: { value: stack.region },
                },
            },
            // CodeBuild runs outside the VPC to pull the public base image and the hash-locked wheels.
            source: codebuild.Source.s3({
                bucket: sourceAsset.bucket,
                path: sourceAsset.s3ObjectKey,
            }),
            buildSpec: codebuild.BuildSpec.fromSourceFilename("buildspec.yml"),
            // Inside the provider's 55 min wait, which is inside CloudFormation's 1 h custom-resource timeout.
            timeout: Duration.minutes(45),
            cache: codebuild.Cache.local(
                codebuild.LocalCacheMode.DOCKER_LAYER,
                codebuild.LocalCacheMode.CUSTOM
            ),
        });
        this.repository.grantPullPush(project);
        sourceAsset.grantRead(project);
        project.addToRolePolicy(
            new iam.PolicyStatement({ actions: ["ecr:GetAuthorizationToken"], resources: ["*"] })
        );

        const startBuildFunction = new lambda.Function(this, "BuildTrigger-AssetDataCatalog", {
            runtime: Config.LAMBDA_PYTHON_RUNTIME,
            handler: "index.handler",
            timeout: Duration.minutes(1),
            code: codeBuildTriggerCode(),
        });
        startBuildFunction.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["codebuild:StartBuild"],
                resources: [project.projectArn],
            })
        );
        const waitForBuildFunction = new lambda.Function(this, "BuildWait-AssetDataCatalog", {
            runtime: Config.LAMBDA_PYTHON_RUNTIME,
            handler: "catalogImageBuildWait.is_complete",
            timeout: Duration.minutes(1),
            code: lambda.Code.fromAsset(CATALOG_LAMBDA_DIR, {
                exclude: [
                    ...SOURCE_EXCLUDES,
                    "Dockerfile",
                    ".dockerignore",
                    "requirements.txt",
                    "uv.lock",
                ],
            }),
        });
        waitForBuildFunction.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["codebuild:BatchGetBuilds"],
                resources: [project.projectArn],
            })
        );
        // The wait (55 min) outlasts the project's own 45 min build timeout, so a timed-out build is reported by its
        // status, and ends before CloudFormation's 1 h custom-resource timeout, so the provider, not CloudFormation,
        // reports a build that never finishes.
        const provider = new cr.Provider(this, "BuildProvider-AssetDataCatalog", {
            onEventHandler: startBuildFunction,
            isCompleteHandler: waitForBuildFunction,
            queryInterval: Duration.seconds(30),
            totalTimeout: Duration.minutes(55),
        });
        // The repository URI re-fires the build when the repository is replaced (a rename or the `-kms` flip).
        this.imageBuild = new cdk.CustomResource(this, "BuildTriggerCR-AssetDataCatalog", {
            serviceToken: provider.serviceToken,
            serviceTimeout: Duration.minutes(60),
            properties: {
                ProjectName: project.projectName,
                SourceHash: sourceAsset.assetHash,
                EcrRepositoryUri: this.repository.repositoryUri,
            },
        });
        this.codeBuildProjectName = project.projectName;

        NagSuppressions.addResourceSuppressions(project, [
            {
                id: "AwsSolutions-CB4",
                reason: "The build's only artifact is a container image pushed to ECR, which encrypts it.",
            },
            {
                id: "AwsSolutions-CB3",
                reason: "Privileged mode is required for Docker image builds in CodeBuild.",
            },
        ]);
        suppressCdkNagEcrAuthTokenWildcard(project);
        addIamNagSuppressions(project, [
            {
                id: "AwsSolutions-IAM5",
                reason: "Read of the build source staged under the CDK asset bucket, as the asset grant renders it; the image push actions are scoped to the catalog image repository.",
                appliesTo: [
                    { regex: "/^Action::s3:(GetObject|GetBucket|List)\\*$/g" },
                    { regex: "/^Resource::arn:.*:s3:::cdk-.*-assets-.*/\\*$/g" },
                ],
            },
            {
                id: "AwsSolutions-IAM5",
                reason: "CodeBuild's default role writes the project's own log group; streams are created per build, so the log-stream suffix is the wildcard CodeBuild emits.",
                appliesTo: [
                    { regex: "/^Resource::arn:.*:logs:.*:log-group:/aws/codebuild/<.*>:\\*$/g" },
                ],
            },
            {
                id: "AwsSolutions-IAM5",
                reason: "CodeBuild's default role creates report groups named after the project; the suffix is the wildcard CodeBuild emits for the project's own report groups.",
                appliesTo: [{ regex: "/^Resource::arn:.*:codebuild:.*:report-group/<.*>-\\*$/g" }],
            },
        ]);
        NagSuppressions.addResourceSuppressions(
            provider,
            [
                {
                    id: "AwsSolutions-L1",
                    reason: "The custom resource provider framework's Lambda runtime is managed by CDK.",
                },
                {
                    id: "AwsSolutions-SF1",
                    reason: "The provider framework's isComplete waiter state machine is CDK-managed; it carries only the build id.",
                },
                {
                    id: "AwsSolutions-SF2",
                    reason: "The provider framework's isComplete waiter state machine is CDK-managed; X-Ray is not exposed on it.",
                },
            ],
            true
        );
        addIamNagSuppressions(provider, [
            {
                id: "AwsSolutions-IAM5",
                reason: "The provider framework invokes its own handlers and waiter state machine; the version suffix of each Lambda ARN is the wildcard the framework emits. CDK-managed.",
                appliesTo: [{ regex: "/^Resource::<.*\\.Arn>:\\*$/g" }],
            },
            {
                id: "AwsSolutions-IAM4",
                reason: "The provider framework uses the AWS managed basic execution policy for logging; CDK-managed.",
                appliesTo: [NAG_IAM4_LAMBDA_BASIC_EXECUTION_POLICY],
            },
            NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC,
        ]);
        for (const fn of [startBuildFunction, waitForBuildFunction]) {
            addIamNagSuppressions(fn, [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "The image build custom resource function uses AWSLambdaBasicExecutionRole for CloudWatch logging.",
                    appliesTo: [NAG_IAM4_LAMBDA_BASIC_EXECUTION_POLICY],
                },
                NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC,
            ]);
        }
    }
}
