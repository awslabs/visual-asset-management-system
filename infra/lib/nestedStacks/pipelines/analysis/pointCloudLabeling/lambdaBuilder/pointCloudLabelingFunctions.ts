/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as path from "path";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";
import * as events from "aws-cdk-lib/aws-events";
import * as logs from "aws-cdk-lib/aws-logs";
import * as kms from "aws-cdk-lib/aws-kms";
import * as iam from "aws-cdk-lib/aws-iam";
import { Construct } from "constructs";
import { Duration } from "aws-cdk-lib";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as Config from "../../../../../../config/config";
import * as ServiceHelper from "../../../../../helper/service-helper";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    suppressCdkNagLambda,
    suppressCdkNagErrorsByGrantReadWrite,
    grantReadPermissionsToAllAssetBuckets,
} from "../../../../../helper/security";
import { batchJobLogGroupEnvironment } from "../../../../../helper/batchJobLogGroup";
import { grantBatchStateTimeoutCleanup } from "../../../constructs/stateTimeoutBatchSubmitJob";

/** The folder of the pipeline's Lambda sources, relative to this file. */
const LAMBDA_SOURCE_DIR = path.join(
    __dirname,
    "../../../../../../../backendPipelines/analysis/pointCloudLabeling/lambda"
);

/**
 * The deployer settings the launch and construct functions read, as environment values. Every
 * value is fixed at synth time from the deployer's configuration; no caller input reaches them.
 */
export interface PointCloudLabelingDeployerEnvironment {
    /** JSON object keyed by architecture: bucket, key, sha256, versionId of the configured weights. */
    weightsJson: string;
    /** `"true"` only when the deployer opted in to the non-commercial pretrained checkpoints. */
    allowNonCommercial: string;
    /** Largest input file, in bytes, the launch function accepts. */
    maxInputBytes: string;
}

interface CommonFunctionProps {
    handler: string;
    scope: Construct;
    name: string;
    lambdaCommonBaseLayer: LayerVersion;
    config: Config.Config;
    vpc: ec2.IVpc;
    subnets: ec2.ISubnet[];
    pipelineSecurityGroups?: ec2.ISecurityGroup[];
    environment?: { [key: string]: string };
}

function newPipelineFunction(props: CommonFunctionProps): lambda.Function {
    const inVpc =
        props.config.app.useGlobalVpc.enabled && props.config.app.useGlobalVpc.useForAllLambdas;
    return new lambda.Function(props.scope, props.name, {
        code: lambda.Code.fromAsset(LAMBDA_SOURCE_DIR),
        handler: props.handler,
        runtime: Config.LAMBDA_PYTHON_RUNTIME,
        layers: [props.lambdaCommonBaseLayer],
        timeout: Duration.minutes(5),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? props.vpc : undefined,
        vpcSubnets: inVpc ? { subnets: props.subnets } : undefined,
        securityGroups: inVpc ? props.pipelineSecurityGroups : undefined,
        environment: props.environment,
    });
}

export function buildVamsExecutePointCloudLabelingPipelineFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    assetAuxiliaryBucket: s3.IBucket,
    openPipelineLambdaFunction: lambda.IFunction,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    deployer: PointCloudLabelingDeployerEnvironment,
    kmsKey?: kms.IKey
): lambda.Function {
    const name = "vamsExecutePointCloudLabelingPipeline";
    const fun = newPipelineFunction({
        scope,
        name,
        handler: `${name}.lambda_handler`,
        lambdaCommonBaseLayer,
        config,
        vpc,
        subnets,
        environment: {
            OPEN_PIPELINE_FUNCTION_NAME: openPipelineLambdaFunction.functionName,
            PCL_WEIGHTS_JSON: deployer.weightsJson,
            PCL_ALLOW_NONCOMMERCIAL: deployer.allowNonCommercial,
            PCL_MAX_INPUT_BYTES: deployer.maxInputBytes,
        },
    });

    // Read-only on the asset buckets: it checks the input's size and extension, never writes.
    grantReadPermissionsToAllAssetBuckets(fun);
    assetAuxiliaryBucket.grantRead(fun);
    openPipelineLambdaFunction.grantInvoke(fun);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagErrorsByGrantReadWrite(scope);

    // The workflow task waits on a callback, so a failure here must be reported back to
    // Step Functions instead of leaving the task pending until its timeout.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["states:SendTaskSuccess", "states:SendTaskFailure"],
            // Callback handles are not resource-scoped, so the statement names this account and Region only.
            resources: [
                `arn:${ServiceHelper.Partition()}:states:${config.env.region}:${
                    config.env.account
                }:*`,
            ],
        })
    );

    suppressCdkNagLambda(fun);
    return fun;
}

/** The GPU job definition whose container log stream prefix openPipeline registers. */
export interface OpenPipelineBatchLogProps {
    jobDefinitionName: string;
}

export function buildOpenPipelineFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    assetAuxiliaryBucket: s3.IBucket,
    pipelineStateMachine: sfn.StateMachine,
    allowedPipelineInputExtensions: string,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    orchestrationBus: events.IEventBus,
    stateMachineLogGroup: logs.ILogGroup,
    batchLogs: OpenPipelineBatchLogProps,
    kmsKey?: kms.IKey
): lambda.Function {
    const name = "openPipeline";
    const fun = newPipelineFunction({
        scope,
        name,
        handler: `${name}.lambda_handler`,
        lambdaCommonBaseLayer,
        config,
        vpc,
        subnets,
        environment: {
            STATE_MACHINE_ARN: pipelineStateMachine.stateMachineArn,
            ALLOWED_INPUT_FILEEXTENSIONS: allowedPipelineInputExtensions,
            ORCHESTRATION_BUS_NAME: orchestrationBus.eventBusName,
            STATE_MACHINE_LOG_GROUP_NAME: stateMachineLogGroup.logGroupName,
            STATE_MACHINE_LOG_GROUP_ARN: stateMachineLogGroup.logGroupArn,
            // Batch default container log group and this pipeline's job definition name, registered
            // as the Batch state's log source (streams are `<jobDefinitionName>/default/<task-id>`).
            ...batchJobLogGroupEnvironment(),
            BATCH_JOB_DEFINITION_NAME: batchLogs.jobDefinitionName,
        },
    });

    grantReadPermissionsToAllAssetBuckets(fun);
    assetAuxiliaryBucket.grantRead(fun);
    pipelineStateMachine.grantStartExecution(fun);
    orchestrationBus.grantPutEventsTo(fun);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagErrorsByGrantReadWrite(scope);
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["states:SendTaskSuccess", "states:SendTaskFailure"],
            // Callback handles are not resource-scoped, so the statement names this account and Region only.
            resources: [
                `arn:${ServiceHelper.Partition()}:states:${config.env.region}:${
                    config.env.account
                }:*`,
            ],
        })
    );

    suppressCdkNagLambda(fun);
    return fun;
}

export function buildConstructPipelineFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    pipelineSecurityGroups: ec2.ISecurityGroup[],
    deployer: PointCloudLabelingDeployerEnvironment,
    kmsKey?: kms.IKey
): lambda.Function {
    const name = "constructPipeline";
    const fun = newPipelineFunction({
        scope,
        name,
        handler: `${name}.lambda_handler`,
        lambdaCommonBaseLayer,
        config,
        vpc,
        subnets,
        pipelineSecurityGroups,
        environment: {
            PCL_WEIGHTS_JSON: deployer.weightsJson,
            PCL_ALLOW_NONCOMMERCIAL: deployer.allowNonCommercial,
            // Written into the container definition, so the container can refuse an oversized input.
            PCL_MAX_INPUT_BYTES: deployer.maxInputBytes,
        },
    });

    // No bucket access: it only turns the event into a container definition. A failure it catches is
    // reported on the workflow's callback.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["states:SendTaskSuccess", "states:SendTaskFailure"],
            // Callback handles are not resource-scoped, so the statement names this account and Region only.
            resources: [
                `arn:${ServiceHelper.Partition()}:states:${config.env.region}:${
                    config.env.account
                }:*`,
            ],
        })
    );
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);

    suppressCdkNagLambda(fun);
    return fun;
}

export function buildPipelineEndFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    assetAuxiliaryBucket: s3.IBucket,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[],
    pipelineSecurityGroups: ec2.ISecurityGroup[],
    jobQueueArns: string[],
    kmsKey?: kms.IKey
): lambda.Function {
    const name = "pipelineEnd";
    const fun = newPipelineFunction({
        scope,
        name,
        handler: `${name}.lambda_handler`,
        lambdaCommonBaseLayer,
        config,
        vpc,
        subnets,
        pipelineSecurityGroups,
        environment: {},
    });

    grantReadPermissionsToAllAssetBuckets(fun);
    assetAuxiliaryBucket.grantRead(fun);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagErrorsByGrantReadWrite(scope);
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["states:SendTaskSuccess", "states:SendTaskFailure"],
            // Callback handles are not resource-scoped, so the statement names this account and Region only.
            resources: [
                `arn:${ServiceHelper.Partition()}:states:${config.env.region}:${
                    config.env.account
                }:*`,
            ],
        })
    );
    // After the Batch state's own bound fires, pipelineEnd ends the run's job on the queue.
    grantBatchStateTimeoutCleanup(fun, jobQueueArns);

    suppressCdkNagLambda(fun);
    return fun;
}
