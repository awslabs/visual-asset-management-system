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
import { IAMArn } from "../helper/service-helper";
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
import { mergeJobKindDeployments } from "../../common/jobKinds";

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
    subnets: ec2.ISubnet[],
    zipDownloadServiceFunctionName?: string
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

    // The framework checks GET on the asset of a job that has one (on create and on the shared view),
    // so it reads the live asset record. One table, one action.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:GetItem"],
            resources: [storageResources.dynamo.assetStorageTable.tableArn],
        })
    );

    // The deploy side of each registered job kind (core, add-on, custom lanes): its grants and
    // environment. Empty until a kind registers; an add-on kind's grant tests its own switch.
    for (const deployment of mergeJobKindDeployments()) {
        deployment.grant(fun, { config, storageResources });
    }
    // The core zip kind needs the zip download service's generated name, which the lane context
    // (JobKindDeploymentContext) does not carry, so its grant is applied here (#3342).
    if (zipDownloadServiceFunctionName) {
        grantJobsServiceZipKind(fun, zipDownloadServiceFunctionName);
    }

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    grantPagingTokenSecretRead(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    return fun;
}

/**
 * The core `core.ZipDownload` kind (backend common/zipJobKind.py), with app.pipelines.useZipDownloads on.
 * The jobs service creates, reconciles and cancels a zip job by invoking the zip download service
 * directly (a synchronous invoke of its job actions), so the zip service stays the only code that
 * resolves a selection, launches the run, finalizes a job and stops one, and the jobs service holds
 * no zip table, bucket or workflow permission. It needs one grant: `lambda:InvokeFunction` on that one
 * function, named exactly (no `:*`). The asset read the caller's asset GET needs is the framework's own
 * grant. The function name crosses the nested stack boundary as a plain string, as for the other
 * function-to-function invokes built in another nested stack.
 */
export function grantJobsServiceZipKind(
    jobsService: lambda.Function,
    zipDownloadServiceFunctionName: string
): void {
    jobsService.addEnvironment("ZIPDOWNLOADS_ENABLED", "true");
    jobsService.addEnvironment(
        "ZIP_DOWNLOAD_SERVICE_FUNCTION_NAME",
        zipDownloadServiceFunctionName
    );
    jobsService.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["lambda:InvokeFunction"],
            resources: [IAMArn(zipDownloadServiceFunctionName).lambda],
        })
    );
}
