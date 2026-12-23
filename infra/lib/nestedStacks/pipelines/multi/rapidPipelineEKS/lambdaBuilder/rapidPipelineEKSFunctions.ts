/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Lambda function builders for RapidPipeline EKS pipeline.
 * Follows VAMS CDK development workflow patterns.
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as path from "path";
import * as iam from "aws-cdk-lib/aws-iam";
import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import { Duration } from "aws-cdk-lib";
import { LAMBDA_PYTHON_RUNTIME } from "../../../../../../config/config";
import * as Config from "../../../../../../config/config";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as events from "aws-cdk-lib/aws-events";
import * as logs from "aws-cdk-lib/aws-logs";
import { storageResources } from "../../../../../nestedStacks/storage/storageBuilder-nestedStack";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    grantExternalAssetBucketKmsKeys,
    suppressCdkNagErrorsByGrantReadWrite,
    tagRuntimeBucketAccess,
} from "../../../../../helper/security";
import { suppressCdkNagLambda } from "../../../../../helper/security";
import * as s3AssetBuckets from "../../../../../helper/s3AssetBuckets";
import { pipelineJobLabels, VAMS_PIPELINE_TAG_VALUES } from "../../../constructs/pipelineJobTags";
import * as ServiceHelper from "../../../../../helper/service-helper";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";

/**
 * Build the VAMS Execute RapidPipeline EKS Lambda function.
 * This function is the entry point for pipeline execution from VAMS workflows.
 *
 * @param scope - CDK construct scope
 * @param lambdaCommonBaseLayer - Common Lambda layer
 * @param storageResources - Storage resources (S3, DynamoDB, KMS)
 * @param openPipelineFunction - Reference to the open pipeline Lambda function
 * @param config - VAMS configuration
 * @param vpc - VPC for Lambda function
 * @param subnets - Subnets for Lambda function
 * @param securityGroups - Security groups for Lambda function
 * @returns Lambda function
 */
export function buildVamsExecuteRapidPipelineEKSFunction(
    scope: Construct,
    lambdaCommonBaseLayer: lambda.ILayerVersion,
    storageResources: storageResources,
    openPipelineFunction: lambda.Function,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    securityGroups: ec2.ISecurityGroup[]
): lambda.Function {
    const name = "VamsExecuteHandler";

    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(
            path.join(
                __dirname,
                `../../../../../../../backendPipelines/multi/rapidPipelineEKS/lambda`
            )
        ),
        handler: `vamsExecuteRapidPipelineEKS.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(5),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined, //Use VPC when flagged to use for all lambdas
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,

        environment: {
            // Reference to open pipeline function
            OPEN_PIPELINE_FUNCTION_NAME_EKS: openPipelineFunction.functionName,

            // Allowed file extensions
            ALLOWED_INPUT_FILEEXTENSIONS: ".glb,.gltf,.fbx,.obj,.stl,.ply,.usd,.usdz,.dae,.abc",
        },
    });

    // Grant invoke permission to open pipeline function
    openPipelineFunction.grantInvoke(fun);

    // Grant S3 permissions for all asset buckets using new pattern
    const assetBucketRecords = s3AssetBuckets.getS3AssetBucketRecords();
    assetBucketRecords.forEach((record) => {
        record.bucket.grantReadWrite(fun);
    });

    // Grant auxiliary bucket access
    storageResources.s3.assetAuxiliaryBucket.grantReadWrite(fun);

    grantExternalAssetBucketKmsKeys(fun);
    tagRuntimeBucketAccess(fun.role, "read");
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);

    // Apply global environment and permissions
    globalLambdaEnvironmentsAndPermissions(fun, config);

    // The workflow task waits on a callback token, so a failure in this lambda must be reported
    // back to Step Functions instead of leaving the task pending until its timeout.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["states:SendTaskSuccess", "states:SendTaskFailure"],
            resources: [
                `arn:${ServiceHelper.Partition()}:states:${config.env.region}:${
                    config.env.account
                }:*`,
            ],
        })
    );

    // CDK Nag Suppressions
    suppressCdkNagErrorsByGrantReadWrite(scope);

    suppressCdkNagLambda(fun);
    return fun;
}

/**
 * Build the Open Pipeline EKS Lambda function.
 * This function starts the Step Functions state machine for EKS pipeline execution.
 *
 * @param scope - CDK construct scope
 * @param lambdaCommonBaseLayer - Common Lambda layer
 * @param storageResources - Storage resources (S3, DynamoDB, KMS)
 * @param stateMachineName - Name of the Step Functions state machine (ARN will be added later)
 * @param config - VAMS configuration
 * @param vpc - VPC for Lambda function
 * @param subnets - Subnets for Lambda function
 * @param securityGroups - Security groups for Lambda function
 * @returns Lambda function
 */
export function buildOpenPipelineEKSFunction(
    scope: Construct,
    lambdaCommonBaseLayer: lambda.ILayerVersion,
    storageResources: storageResources,
    stateMachine: sfn.StateMachine,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    securityGroups: ec2.ISecurityGroup[],
    orchestrationBus: events.IEventBus,
    stateMachineLogGroup: logs.ILogGroup
): lambda.Function {
    const name = "OpenPipelineHandler";

    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(
            path.join(
                __dirname,
                `../../../../../../../backendPipelines/multi/rapidPipelineEKS/lambda`
            )
        ),
        handler: `openPipeline.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(5),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined, //Use VPC when flagged to use for all lambdas
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,

        environment: {
            // Full state machine ARN with correct partition (provided by CDK)
            STATE_MACHINE_ARN: stateMachine.stateMachineArn,

            // Allowed file extensions
            ALLOWED_INPUT_FILEEXTENSIONS: ".glb,.gltf,.fbx,.obj,.stl,.ply,.usd,.usdz,.dae,.abc",

            ORCHESTRATION_BUS_NAME: orchestrationBus.eventBusName,
            STATE_MACHINE_LOG_GROUP_NAME: stateMachineLogGroup.logGroupName,
            STATE_MACHINE_LOG_GROUP_ARN: stateMachineLogGroup.logGroupArn,
        },
    });

    // Grant Step Functions permissions to start state machine execution
    stateMachine.grantStartExecution(fun);

    orchestrationBus.grantPutEventsTo(fun);

    // Grant S3 permissions for all asset buckets using new pattern
    const assetBucketRecords = s3AssetBuckets.getS3AssetBucketRecords();
    assetBucketRecords.forEach((record) => {
        record.bucket.grantReadWrite(fun);
    });

    // Grant auxiliary bucket access
    storageResources.s3.assetAuxiliaryBucket.grantReadWrite(fun);

    grantExternalAssetBucketKmsKeys(fun);
    tagRuntimeBucketAccess(fun.role, "read");
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);

    // Apply global environment and permissions
    globalLambdaEnvironmentsAndPermissions(fun, config);

    // CDK Nag Suppressions
    suppressCdkNagErrorsByGrantReadWrite(scope);

    const stateTaskPolicy = new iam.PolicyStatement({
        actions: ["states:SendTaskSuccess", "states:SendTaskFailure"],
        resources: [
            `arn:${ServiceHelper.Partition()}:states:${config.env.region}:${config.env.account}:*`,
        ],
    });
    fun.addToRolePolicy(stateTaskPolicy);

    suppressCdkNagLambda(fun);
    return fun;
}

/**
 * Build the Consolidated Handler Lambda function.
 * This function handles multiple EKS pipeline operations (construct, run, check, end).
 *
 * @param scope - CDK construct scope
 * @param lambdaCommonBaseLayer - Common Lambda layer
 * @param kubernetesLayer - Kubernetes Python client Lambda layer
 * @param storageResources - Storage resources (S3, DynamoDB, KMS)
 * @param clusterName - EKS cluster name
 * @param stateMachineName - Name of the Step Functions state machine (ARN will be added later)
 * @param config - VAMS configuration
 * @param vpc - VPC for Lambda function
 * @param subnets - Subnets for Lambda function
 * @param securityGroups - Security groups for Lambda function
 * @returns Lambda function
 */
export function buildConsolidatedHandlerFunction(
    scope: Construct,
    lambdaCommonBaseLayer: lambda.ILayerVersion,
    kubernetesLayer: lambda.ILayerVersion,
    storageResources: storageResources,
    clusterName: string,
    serviceAccountName: string,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    securityGroups: ec2.ISecurityGroup[]
): lambda.Function {
    const name = "ConsolidatedHandler";

    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(
            path.join(
                __dirname,
                `../../../../../../../backendPipelines/multi/rapidPipelineEKS/lambda`
            )
        ),
        handler: `consolidated_handler.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [kubernetesLayer, lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: vpc, //Required to be behind VPC / Subnets to communicate with EKS
        vpcSubnets: { subnets: subnets },
        securityGroups: securityGroups,

        environment: {
            // EKS cluster configuration
            EKS_CLUSTER_NAME: clusterName,
            KUBERNETES_NAMESPACE: "default",
            KUBERNETES_SERVICE_ACCOUNT: serviceAccountName,

            // Container image URI
            CONTAINER_IMAGE_URI:
                config.app.pipelines.useRapidPipeline.useEks.ecrContainerImageURI ||
                "CONTAINER_IMAGE_PLACEHOLDER",

            // The Kubernetes Job spec. This is the only function that builds one, so these belong here
            // and nowhere else — delivered to a sibling they are read by nothing and the handler falls
            // back to its own defaults with no error anywhere.
            //
            // activeDeadlineSeconds comes from the same configuration value the state machine derives
            // its poll ceiling from, so the two cannot drift: a pod allowed to run longer than the poll
            // watches for it produces a FAILED execution that then writes output.
            EKS_JOB_TIMEOUT_SECONDS: String(
                config.app.pipelines.useRapidPipeline.useEks.jobTimeout
            ),
            EKS_JOB_MEMORY: config.app.pipelines.useRapidPipeline.useEks.jobMemory,
            EKS_JOB_CPU: config.app.pipelines.useRapidPipeline.useEks.jobCpu,
            EKS_JOB_BACKOFF_LIMIT: String(
                config.app.pipelines.useRapidPipeline.useEks.jobBackoffLimit
            ),
            EKS_JOB_TTL_SECONDS_AFTER_FINISHED: String(
                config.app.pipelines.useRapidPipeline.useEks.jobTTLSecondsAfterFinished
            ),
            // Labels for the Job and its pods, naming the pipeline (vams/pipeline), as the other
            // pipelines tag their AWS Batch jobs and ECS tasks.
            PIPELINE_JOB_LABELS: JSON.stringify(
                pipelineJobLabels(VAMS_PIPELINE_TAG_VALUES.rapidPipelineEks)
            ),

            // Allowed file extensions
            ALLOWED_INPUT_FILEEXTENSIONS: ".glb,.gltf,.fbx,.obj,.stl,.ply,.usd,.usdz,.dae,.abc",

            // The bucket of the run-ended markers, which PIPELINE_END writes before it deletes the job
            // and RUN_JOB checks after it creates one, and of the run-jobs records, which
            // CONSTRUCT_PIPELINE writes and EXECUTION_END_CLEANUP reads. The handler fixes both key
            // prefixes, which the auxiliary bucket's lifecycle rules for this pipeline expire; the
            // grant below covers them.
            RUN_ENDED_MARKER_BUCKET: storageResources.s3.assetAuxiliaryBucket.bucketName,

            // Test mode
            TEST_MODE: "false",

            // Python path
            PYTHONPATH: "/opt/python:/opt:/var/task:/var/runtime/lib",
        },
    });

    // EKS permissions, scoped to this deployment's own cluster. The three actions kept are the ones
    // the handler calls (describe_cluster, list_access_entries) plus the one the Kubernetes API path
    // needs when a cluster is set to API authentication mode rather than the aws-auth ConfigMap this
    // stack configures. eks:ListClusters, eks:ListUpdates and eks:DescribeUpdate are called nowhere,
    // and eks:GetToken is not an IAM action at all — the boto3 get_token is client-side, and the
    // handler already logs that the method is absent and falls back to a presigned STS request.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["eks:DescribeCluster", "eks:AccessKubernetesApi", "eks:ListAccessEntries"],
            resources: [
                `arn:${ServiceHelper.Partition()}:eks:${config.env.region}:${
                    config.env.account
                }:cluster/${clusterName}`,
            ],
            effect: iam.Effect.ALLOW,
        })
    );

    // Grant STS permissions for EKS authentication
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["sts:GetCallerIdentity"],
            resources: ["*"], // GetCallerIdentity doesn't support resource-level permissions
        })
    );

    // Grant Step Functions callback permissions for waitForTaskToken pattern
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["states:SendTaskSuccess", "states:SendTaskFailure"],
            resources: [
                `arn:${ServiceHelper.Partition()}:states:${config.env.region}:${
                    config.env.account
                }:stateMachine:vams-*`,
                `arn:${ServiceHelper.Partition()}:states:${config.env.region}:${
                    config.env.account
                }:stateMachine:rapid-pipeline-*`,
            ],
        })
    );

    // Grant S3 permissions for all asset buckets using new pattern
    const assetBucketRecords = s3AssetBuckets.getS3AssetBucketRecords();
    assetBucketRecords.forEach((record) => {
        record.bucket.grantReadWrite(fun);
    });

    // Grant auxiliary bucket access
    storageResources.s3.assetAuxiliaryBucket.grantReadWrite(fun);

    grantExternalAssetBucketKmsKeys(fun);
    tagRuntimeBucketAccess(fun.role, "read");

    // Grant KMS permissions
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);

    // Apply global environment and permissions
    globalLambdaEnvironmentsAndPermissions(fun, config);

    // CDK Nag Suppressions
    suppressCdkNagErrorsByGrantReadWrite(scope);

    suppressCdkNagLambda(fun);
    return fun;
}
