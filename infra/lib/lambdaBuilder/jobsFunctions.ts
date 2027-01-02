/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as iam from "aws-cdk-lib/aws-iam";
import * as apigateway from "aws-cdk-lib/aws-apigatewayv2";
import * as path from "path";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { Construct } from "constructs";
import { Duration } from "aws-cdk-lib";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { LAMBDA_PYTHON_RUNTIME } from "../../config/config";
import {
    storageResources,
    JOBS_OWNER_INDEX,
    JOBS_OWNER_OPEN_INDEX,
    JOBS_SCOPE_INDEX,
} from "../nestedStacks/storage/storageBuilder-nestedStack";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    grantPagingTokenSecretRead,
    suppressCdkNagLambda,
    setupSecurityAndLoggingEnvironmentAndPermissions,
} from "../helper/security";
import * as Config from "../../config/config";

/**
 * The routes the jobs service serves (backend common/apiRoutes.py JOB_ROUTES, one entry per route and
 * method; `routePath` is the API Gateway template). The literal routes (`/jobs/kinds`,
 * `/jobs/all-users`) are separate entries from `/jobs/{jobId}`.
 */
export const JOB_ROUTES: ReadonlyArray<{
    routePath: string;
    method: apigateway.HttpMethod;
}> = [
    { routePath: "/jobs", method: apigateway.HttpMethod.GET },
    { routePath: "/jobs", method: apigateway.HttpMethod.POST },
    { routePath: "/jobs/kinds", method: apigateway.HttpMethod.GET },
    { routePath: "/jobs/all-users", method: apigateway.HttpMethod.GET },
    { routePath: "/jobs/{jobId}", method: apigateway.HttpMethod.GET },
    { routePath: "/jobs/{jobId}/cancel", method: apigateway.HttpMethod.POST },
    { routePath: "/jobs/{jobId}/outputs/{outputId}/url", method: apigateway.HttpMethod.POST },
];

/**
 * The core Jobs framework's service (`handlers/jobs/jobsService.py`): one function for the five job
 * routes. Core VAMS, deployed in every deployment with no feature switch; it is inert until a job kind
 * registers (`common/jobKinds.py`, `common/addonJobKinds.py`, `custom/customJobKinds.py`). Access is
 * decided by authorization only. It holds read, write and query on the jobs table and its two
 * indexes, plus the grants of the kinds that are deployed (each through its own `grant...` function
 * below, called only while its feature is on).
 */
export function buildJobsService(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "jobsService";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.jobs.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.seconds(config.app.api.apiGatewayRest.apiGatewayTimeoutTime),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined, //Use VPC when flagged to use for all lambdas
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
    });

    const jobsTable = storageResources.dynamo.jobsStorageTable;
    if (!jobsTable) {
        throw new Error("buildJobsService needs the jobs table from the second storage stack.");
    }
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: [
                "dynamodb:GetItem",
                "dynamodb:PutItem",
                "dynamodb:UpdateItem",
                "dynamodb:Query",
            ],
            resources: [
                jobsTable.tableArn,
                `${jobsTable.tableArn}/index/${JOBS_OWNER_INDEX}`,
                `${jobsTable.tableArn}/index/${JOBS_SCOPE_INDEX}`,
                `${jobsTable.tableArn}/index/${JOBS_OWNER_OPEN_INDEX}`,
            ],
        })
    );

    // The framework checks the scope of a job itself (GET on the asset of an asset job, GET on the
    // database of a database job; on create, the shared view and an output link), so it reads the live
    // asset and database records. Two tables, one action.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:GetItem"],
            resources: [
                storageResources.dynamo.assetStorageTable.tableArn,
                storageResources.dynamo.databaseStorageTable.tableArn,
            ],
        })
    );

    // The deploy side of each job kind (its grants and environment) is applied by core-stack.ts with
    // applyJobKindDeployments (infra/common/jobKinds.ts) once every stack that publishes a resource for a
    // kind is built.

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    grantPagingTokenSecretRead(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    return fun;
}
