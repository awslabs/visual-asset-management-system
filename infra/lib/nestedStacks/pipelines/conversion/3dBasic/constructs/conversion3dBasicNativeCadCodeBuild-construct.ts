/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */
import * as crypto from "crypto";
import * as path from "path";
import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import * as ecr from "aws-cdk-lib/aws-ecr";
import * as codebuild from "aws-cdk-lib/aws-codebuild";
import * as s3assets from "aws-cdk-lib/aws-s3-assets";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as cr from "aws-cdk-lib/custom-resources";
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

/** The shared isComplete handler that polls a CodeBuild build until it is terminal. */
const BUILD_WAIT_CODE_PATH = path.join(
    __dirname,
    "..",
    "..",
    "..",
    "..",
    "..",
    "..",
    "..",
    "backendPipelines",
    "genAi",
    "cadStepAgent",
    "lambda"
);

export interface Conversion3dBasicNativeCadCodeBuildProps {
    config: Config.Config;
    /** `storageResources.encryption.kmsKey`: the shared VAMS key, undefined when the CMK is off. */
    kmsKey?: kms.IKey;
}

/**
 * The AWS CodeBuild build of the 3D Basic Conversion `batch-cad` image
 * (app.pipelines.useConversion3dBasic.nvidiaCadConverter.useCodeBuild). It builds only that Dockerfile target:
 * the Lambda image and the standard `batch` image keep their own build path. The image is about 2.4 GB,
 * which is why the build runs here and not on the deploying host.
 *
 * The same pattern as the COG conversion pipeline: an Amazon ECR repository, a source asset, a
 * content-addressed image tag that the build pushes and the Batch job definition names from this one
 * literal, and a custom resource that starts the build when its inputs change.
 */
export class Conversion3dBasicNativeCadCodeBuild extends Construct {
    public readonly repository: ecr.Repository;
    /** Content-addressed tag the build pushes and the CAD job definition consumes. */
    public readonly imageTag: string;
    public readonly codeBuildProjectName: string;

    constructor(parent: Construct, name: string, props: Conversion3dBasicNativeCadCodeBuildProps) {
        super(parent, name);

        const region = Stack.of(this).region;
        const account = Stack.of(this).account;

        // An EXPLICIT, short repository name: the auto-generated one follows the nested-stack path and
        // would push the image reference past the 255 characters Batch accepts (see the COG
        // conversion construct and helper/containerImageTag.ts). The name carries `-kms` with the CMK,
        // because Amazon ECR cannot change a repository's encryption in place and CloudFormation
        // cannot replace a custom-named resource under the same name.
        const repositoryName = [
            props.config.name,
            props.config.app.baseStackName,
            "conv3dbasiccad",
            ...(props.kmsKey ? ["kms"] : []),
        ]
            .join("-")
            .toLowerCase();

        // Imported by ARN so no grant CDK derives lands in the key policy of the storage nested stack.
        const encryptionKey = props.kmsKey
            ? kms.Key.fromKeyArn(this, "NativeCadEcrKmsKeyRef", props.kmsKey.keyArn)
            : undefined;

        this.repository = new ecr.Repository(this, "EcrRepo-Conversion3dBasicNativeCad", {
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
                    description: "Keep last 10 images for the 3D Basic native CAD image",
                },
            ],
        });

        const sourceAsset = new s3assets.Asset(this, "Source-Conversion3dBasicNativeCad", {
            path: path.join(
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
                "3dBasic",
                "lambdaContainer"
            ),
            // The files .dockerignore keeps out of the image, plus local caches, so a change to a test
            // does not rebuild the image.
            exclude: [
                ".git",
                "tests",
                "**/__pycache__",
                "*.pyc",
                ".pytest_cache",
                ".venv",
                "venv",
                "*.log",
                "node_modules",
                ".env",
                // The image installs from the hashed requirements exports, never from the uv lock files
                // (.dockerignore keeps them out of the build context), so a lock-file bump that changes no
                // requirements export must not change the image tag.
                "uv.lock",
                "pyproject.toml",
                "native_cad_deps/uv.lock",
                "native_cad_deps/pyproject.toml",
            ],
        });

        // Content-addressed image tag, supplied to the build and consumed by the Batch job definition
        // from this one literal so the two sides cannot name different images.
        const imageTag = contentImageTag(sourceAsset.assetHash);

        const buildSpecObject = {
            version: "0.2",
            env: {
                // Mutable alias pushed beside the immutable IMAGE_TAG and used for the layer cache.
                // IMAGE_TAG itself comes from the project and is deliberately not defaulted here.
                variables: { CACHE_TAG: "latest" },
            },
            phases: {
                pre_build: {
                    commands: [
                        'test -n "${IMAGE_TAG}" || (echo "IMAGE_TAG was not supplied by the CodeBuild project" && exit 1)',
                        "echo Logging in to ECR...",
                        // The registry host comes from the CDK-supplied repository URI, which is
                        // partition-aware.
                        "aws ecr get-login-password --region ${AWS_DEFAULT_REGION} | docker login --username AWS --password-stdin ${ECR_REPO_URI%%/*}",
                        'IMAGE_URI="${ECR_REPO_URI}:${IMAGE_TAG}"',
                        'CACHE_URI="${ECR_REPO_URI}:${CACHE_TAG}"',
                        "docker pull ${CACHE_URI} || true",
                    ],
                },
                build: {
                    commands: [
                        "echo 'Building the native CAD image. The build installs the converter wheel from PyPI by SHA-256 and copies its license files into the image. Building it means accepting the converter vendor license terms.'",
                        "docker build --target batch-cad --cache-from ${CACHE_URI} -t ${IMAGE_URI} -t ${CACHE_URI} .",
                    ],
                },
                post_build: {
                    commands: [
                        "docker push ${IMAGE_URI}",
                        "docker push ${CACHE_URI}",
                        'echo "${IMAGE_URI}" > image_uri.txt',
                        "echo Build completed successfully",
                    ],
                },
            },
            artifacts: { files: ["image_uri.txt"] },
        };

        const project = new codebuild.Project(this, "CodeBuild-Conversion3dBasicNativeCad", {
            description: "Build the 3D Basic Conversion native CAD container image and push to ECR",
            environment: {
                buildImage: Config.CODEBUILD_BUILD_IMAGE,
                computeType: codebuild.ComputeType.LARGE,
                privileged: true,
                environmentVariables: {
                    ECR_REPO_URI: { value: this.repository.repositoryUri },
                    IMAGE_TAG: {
                        value: imageTag,
                    },
                    AWS_ACCOUNT_ID: { value: account },
                    AWS_DEFAULT_REGION: { value: region },
                },
            },
            // CodeBuild runs outside the VPC: it pulls the public base image and the converter wheel
            // (by hash) from PyPI, and reaches Amazon ECR and Amazon S3 through IAM.
            source: codebuild.Source.s3({
                bucket: sourceAsset.bucket,
                path: sourceAsset.s3ObjectKey,
            }),
            buildSpec: codebuild.BuildSpec.fromObject(buildSpecObject),
            // A build of this image takes about 10 to 20 minutes. The project stops it at 45 minutes, so
            // CodeBuild reports TIMED_OUT before the 55-minute wait below ends.
            timeout: Duration.minutes(45),
            cache: codebuild.Cache.local(
                codebuild.LocalCacheMode.DOCKER_LAYER,
                codebuild.LocalCacheMode.CUSTOM
            ),
        });

        this.repository.grantPullPush(project);
        sourceAsset.grantRead(project);
        project.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["ecr:GetAuthorizationToken"],
                resources: ["*"],
            })
        );

        // The build is synchronous from CloudFormation's point of view: the shared trigger starts it and
        // returns `Data.BuildId`, and the isComplete handler is polled until that build is terminal. A
        // failed, stopped or timed-out build fails the resource and so the deployment, and the next
        // deployment starts the build again because the failed update rolled the resource back.
        const triggerFunction = new cdk.aws_lambda.Function(
            this,
            "BuildTrigger-Conversion3dBasicNativeCad",
            {
                runtime: cdk.aws_lambda.Runtime.PYTHON_3_12,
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

        const waitFunction = new cdk.aws_lambda.Function(
            this,
            "BuildWait-Conversion3dBasicNativeCad",
            {
                runtime: cdk.aws_lambda.Runtime.PYTHON_3_12,
                handler: "imageBuildCustomResource.is_complete",
                timeout: Duration.minutes(1),
                code: cdk.aws_lambda.Code.fromAsset(BUILD_WAIT_CODE_PATH),
            }
        );
        waitFunction.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["codebuild:BatchGetBuilds"],
                resources: [project.projectArn],
            })
        );

        // CloudFormation ends a custom resource after 1 hour (the default `serviceTimeout`, and the most
        // it allows), whatever the provider's `totalTimeout` says. The wait therefore ends at 55 minutes,
        // after the project's 45-minute timeout and before CloudFormation's 60, so a TIMED_OUT build is
        // reported with its status and build id and not as a bare resource timeout. A failed Update
        // rolls back with the old properties, and that Update starts and waits for a build again; if
        // that build fails too, the stack ends in UPDATE_ROLLBACK_FAILED (continue the rollback after
        // fixing the build).
        const triggerProvider = new cr.Provider(this, "BuildProvider-Conversion3dBasicNativeCad", {
            onEventHandler: triggerFunction,
            isCompleteHandler: waitFunction,
            queryInterval: Duration.seconds(30),
            totalTimeout: Duration.minutes(55),
        });

        // EcrRepositoryUri, ImageTag and BuildSpecHash are trigger inputs, not decoration: a custom
        // resource's Update runs only when a property changes. A repository rename (the `-kms` flip)
        // replaces the repository and its images while the project name and source hash stay the same,
        // and a build-script change leaves the source hash alone.
        new cdk.CustomResource(this, "BuildTriggerCR-Conversion3dBasicNativeCad", {
            serviceToken: triggerProvider.serviceToken,
            properties: {
                ProjectName: project.projectName,
                SourceHash: sourceAsset.assetHash,
                EcrRepositoryUri: this.repository.repositoryUri,
                ImageTag: imageTag,
                BuildSpecHash: crypto
                    .createHash("sha256")
                    .update(JSON.stringify(buildSpecObject))
                    .digest("hex"),
            },
        });

        this.imageTag = imageTag;
        this.codeBuildProjectName = project.projectName;

        // CDK Nag suppressions
        NagSuppressions.addResourceSuppressions(
            project,
            [
                {
                    id: "AwsSolutions-CB4",
                    reason: "CodeBuild project uses default AWS-managed encryption. Build artifacts are transient container images pushed to ECR which has its own encryption.",
                },
                {
                    id: "AwsSolutions-CB3",
                    reason: "Privileged mode is required for Docker-in-Docker container image builds in CodeBuild.",
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason:
                        "The build project's role holds four wildcards, each bound to this build: ecr:GetAuthorizationToken " +
                        "requires resource '*' (an account-level operation, not scoped to a repository); the grant to read the " +
                        "source asset gives s3:GetBucket*, s3:GetObject* and s3:List* on the CDK assets bucket (the object " +
                        "keys of the asset are content-hashed and the grant is read only); the build log group and the " +
                        "report group carry a stream or report suffix (:* and -*) that CodeBuild generates per build. " +
                        "The role holds no write action outside this repository and the log and report groups.",
                },
            ],
            true
        );
        NagSuppressions.addResourceSuppressions(
            triggerProvider,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "Custom resource provider framework requires wildcard permissions for log group creation. This is CDK-managed infrastructure.",
                },
                {
                    id: "AwsSolutions-L1",
                    reason: "Custom resource provider framework Lambda runtime is managed by CDK and may not use the latest runtime version.",
                },
                {
                    id: "AwsSolutions-SF1",
                    reason: "The provider framework's isComplete waiter state machine is CDK-managed infrastructure; it carries no data worth logging beyond the build id.",
                },
                {
                    id: "AwsSolutions-SF2",
                    reason: "The provider framework's isComplete waiter state machine is CDK-managed infrastructure; X-Ray tracing is not exposed on it.",
                },
            ],
            true
        );
        addIamNagSuppressions(triggerProvider, [
            {
                id: "AwsSolutions-IAM4",
                reason: "Custom resource provider framework uses AWS managed policies for basic Lambda execution. This is CDK-managed infrastructure.",
                appliesTo: [NAG_IAM4_LAMBDA_BASIC_EXECUTION_POLICY],
            },
            NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC,
        ]);
        for (const handler of [triggerFunction, waitFunction]) {
            NagSuppressions.addResourceSuppressions(
                handler,
                [
                    {
                        id: "AwsSolutions-IAM5",
                        reason: "Build trigger Lambda role requires wildcard for log stream creation under its log group.",
                    },
                ],
                true
            );
            addIamNagSuppressions(handler, [
                {
                    id: "AwsSolutions-IAM4",
                    reason: "Build trigger Lambda uses AWSLambdaBasicExecutionRole managed policy for CloudWatch logging.",
                    appliesTo: [NAG_IAM4_LAMBDA_BASIC_EXECUTION_POLICY],
                },
                NAG_SUPPRESSION_LAMBDA_VPC_ACCESS_OUTSIDE_VPC,
            ]);
        }
    }
}
