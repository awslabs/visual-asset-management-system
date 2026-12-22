/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as apigateway from "aws-cdk-lib/aws-apigatewayv2";
import * as path from "path";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { Construct } from "constructs";
import * as iam from "aws-cdk-lib/aws-iam";
import { Duration, Stack } from "aws-cdk-lib";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { LAMBDA_PYTHON_RUNTIME } from "../../config/config";
import { storageResources } from "../nestedStacks/storage/storageBuilder-nestedStack";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    suppressCdkNagLambda,
    setupSecurityAndLoggingEnvironmentAndPermissions,
} from "../helper/security";
import * as Config from "../../config/config";

/**
 * The routes the bucket registration service serves (backend common/apiRoutes.py BUCKET_ROUTES, one
 * entry per route and method; `routePath` is the API Gateway template). GET /buckets stays on the
 * database service.
 */
export const BUCKET_REGISTRATION_ROUTES: ReadonlyArray<{
    routePath: string;
    method: apigateway.HttpMethod;
}> = [
    { routePath: "/buckets/register", method: apigateway.HttpMethod.POST },
    { routePath: "/buckets/{bucketId}", method: apigateway.HttpMethod.GET },
    { routePath: "/buckets/{bucketId}", method: apigateway.HttpMethod.PUT },
    { routePath: "/buckets/{bucketId}", method: apigateway.HttpMethod.DELETE },
    { routePath: "/buckets/{bucketId}/validate", method: apigateway.HttpMethod.POST },
];

/** The S3 asset buckets table actions the service uses: read a location, count, and write its own rows. */
export const BUCKET_REGISTRATION_TABLE_ACTIONS = [
    "dynamodb:GetItem",
    "dynamodb:Query",
    "dynamodb:Scan",
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
];

/**
 * The environment of the bucket registration service: the deployment's account and partition (the
 * KMS key and account checks of a registration) and app.assetBuckets.runtimeRegistration (the Regions
 * beyond the deployment Region, and the most registrations).
 */
export function bucketRegistrationEnvironment(
    scope: Construct,
    config: Config.Config
): Record<string, string> {
    const registration = config.app.assetBuckets.runtimeRegistration;
    return {
        DEPLOYMENT_ACCOUNT_ID: Stack.of(scope).account,
        DEPLOYMENT_PARTITION: Stack.of(scope).partition,
        RUNTIME_BUCKET_REGIONS: (registration?.regions ?? []).join(","),
        RUNTIME_BUCKET_MAX_COUNT: String(
            registration?.maxBuckets ?? Config.RUNTIME_BUCKETS_DEFAULT_MAX
        ),
    };
}

/**
 * The bucket registration service (`handlers/buckets/bucketService.py`): one function for the
 * run-time bucket routes. Built only when app.assetBuckets.runtimeRegistration.enabled is true.
 * It writes registration rows and reads the database it is given as fallback; it calls no S3 API
 * (validation runs in its own function).
 */
export function buildBucketService(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "bucketService";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.buckets.${name}.lambda_handler`,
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
        environment: bucketRegistrationEnvironment(scope, config),
    });

    storageResources.dynamo.s3AssetBucketsStorageTable.grant(
        fun,
        ...BUCKET_REGISTRATION_TABLE_ACTIONS
    );
    storageResources.dynamo.databaseStorageTable.grant(fun, "dynamodb:GetItem");

    // A status change asks the rules reconcile (storage stack) to rebuild the run-time ingest's event
    // patterns: an asynchronous invoke of that one function. Its ARN serves as the function name
    // (Lambda accepts either), so the API stack takes one value from storage for both.
    const rulesFunction = storageResources.runtimeBucketIngest?.rulesFunction;
    if (rulesFunction) {
        fun.addEnvironment(RUNTIME_BUCKET_RULES_FUNCTION_ENV, rulesFunction.functionArn);
        fun.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["lambda:InvokeFunction"],
                resources: [rulesFunction.functionArn],
            })
        );
    }

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    return fun;
}

/** The variable that names the rules reconcile function to its callers (backend
 * common/runtimeBucketEvents.ENV_RULES_FUNCTION_NAME). */
export const RUNTIME_BUCKET_RULES_FUNCTION_ENV = "RUNTIME_BUCKET_RULES_FUNCTION_NAME";

/**
 * The rules reconcile of the run-time ingest (`handlers/buckets/runtimeBucketRules.py`, storage stack;
 * built only when app.assetBuckets.runtimeRegistration.enabled is true). It rewrites the pattern of every
 * run-time ingest rule from the bucket table and, hourly, reports active run-time buckets whose EventBridge
 * setting is off.
 *
 * - Reserved concurrency 1: runs are serialized, so two rebuilds never interleave (each reads the table
 *   again, so the last one wins), and an invoke storm cannot take the account's concurrency.
 * - `events:DescribeRule` and `events:PutRule` on the fixed rule ARNs of every Region only; `dynamodb:Scan`
 *   on the bucket table only. No grant on any bucket: it reads a bucket's notification configuration
 *   through the bucket policy that admits the deployment's read tag (the caller tags the role).
 * - Outside the VPC, as the bucket table populator: it calls EventBridge and Amazon S3 in every Region of
 *   app.assetBuckets.runtimeRegistration.regions.
 * - The bucket table's name is given in its environment: the populator requests a run at the end of the
 *   storage deploy, before the resource-name parameters are published.
 */
export function buildRuntimeBucketRulesFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    rulesEnvironment: string,
    ruleArns: string[]
): lambda.Function {
    const fun = new lambda.Function(scope, "runtimeBucketRules", {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: "handlers.buckets.runtimeBucketRules.lambda_handler",
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(5),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        reservedConcurrentExecutions: 1,
        environment: {
            RUNTIME_BUCKET_RULES: rulesEnvironment,
            DEPLOYMENT_ACCOUNT_ID: Stack.of(scope).account,
            S3_ASSET_BUCKETS_STORAGE_TABLE_NAME:
                storageResources.dynamo.s3AssetBucketsStorageTable.tableName,
        },
    });

    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["dynamodb:Scan"],
            resources: [storageResources.dynamo.s3AssetBucketsStorageTable.tableArn],
        })
    );
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["events:DescribeRule", "events:PutRule"],
            resources: ruleArns,
        })
    );

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    return fun;
}
