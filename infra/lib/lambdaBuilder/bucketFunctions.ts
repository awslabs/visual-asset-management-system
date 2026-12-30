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
import * as ssm from "aws-cdk-lib/aws-ssm";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    suppressCdkNagLambda,
    setupSecurityAndLoggingEnvironmentAndPermissions,
    tagRuntimeBucketAccess,
} from "../helper/security";
import * as Config from "../../config/config";
import { RESOURCE_PARAM_KEYS } from "../../common/resourceParamKeys";
import { enabledRuntimeBucketContributions } from "../../common/addonRuntimeBucketAccess";
import { recordTrustedRole } from "../helper/iamRoleBundle";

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
    { routePath: "/buckets/{bucketId}/accessPolicy", method: apigateway.HttpMethod.GET },
];

/** The variable that carries the deployment values of the generated bucket access (backend
 * common/bucketAccessPolicy.ENV_ACCESS_POLICY_CONTEXT). */
export const RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT_ENV = "RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT";
/** The longest additional bucket policy statement (compact JSON) the context carries; a longer one is left
 * out and the generated answer says so (Lambda's environment holds 4 KB in total). Backend
 * common/bucketAccessPolicy.ADDITIONAL_STATEMENT_MAX_CHARS. */
export const RUNTIME_BUCKET_ADDITIONAL_STATEMENT_MAX_CHARS = 1500;

/** The name of the top-level stack that holds `scope`: the value of every role's `vams:stackname` tag. */
function coreStackName(scope: Construct): string {
    let stack = Stack.of(scope);
    while (stack.nestedStackParent) stack = stack.nestedStackParent;
    return stack.stackName;
}

/** The keys of the additional statement the generated access replaces (backend `bucketAccessPolicy.py`). */
const ADDITIONAL_STATEMENT_REPLACED_KEYS = ["Sid", "Resource", "NotResource"];

/**
 * `infra/config/policy/s3AdditionalBucketPolicyConfig.json`'s statement as configured, as JSON text ("" without
 * one): without `Sid`, `Resource` and `NotResource`, which the generated access replaces. The config object is
 * shared: `requireTLSAndAdditionalPolicyAddToResourcePolicy` (helper/security.ts) sets its `Resource` to each
 * storage bucket it is applied to, so by the time the API is built it holds another stack's bucket ARN tokens.
 * Copying the other keys keeps that reference out of the API's template and measures the cap on the text the
 * function receives.
 */
export function configuredAdditionalStatement(config: Config.Config): string {
    const statement = config.s3AdditionalBucketPolicyJSON;
    if (!statement || typeof statement !== "object") return "";
    return JSON.stringify(
        Object.fromEntries(
            Object.entries(statement).filter(
                ([key]) => !ADDITIONAL_STATEMENT_REPLACED_KEYS.includes(key)
            )
        )
    );
}

/**
 * The deployment values the generated access of a run-time bucket uses (backend
 * `common/bucketAccessPolicy.py`), as one JSON environment value of the bucket service (which answers
 * `GET /buckets/{bucketId}/accessPolicy`) and the validation function (which compares a bucket's policy with
 * it): the partition and account, the core stack's name (the `vams:stackname` tag), the validation and rules
 * reconcile roles (their bucket settings statements), `environments.aws.IamRoleNamePrefix` of the CDK context
 * (left out with pre-created roles, whose names the owner chooses), the presigned-URL network restrictions,
 * and `infra/config/policy/s3AdditionalBucketPolicyConfig.json`'s statement as configured
 * (`configuredAdditionalStatement`; VAMS puts both on the buckets it owns).
 */
export function runtimeBucketAccessPolicyContext(
    scope: Construct,
    config: Config.Config,
    validationRole: iam.IRole | undefined,
    rulesRole: iam.IRole | undefined
): string {
    const precreated = config.app.iamRoleConfig?.useCustomVamsStackRoles === true;
    const awsEnv = Stack.of(scope).node.tryGetContext("environments")?.aws;
    const prefix =
        !precreated && awsEnv && typeof awsEnv.IamRoleNamePrefix === "string"
            ? awsEnv.IamRoleNamePrefix
            : "";
    const restrictions = config.app.assetBuckets.presignedUrlNetworkRestrictions;
    const addonContributions = enabledRuntimeBucketContributions(config);
    const additional = configuredAdditionalStatement(config);
    const additionalFits =
        additional.length > 0 && additional.length <= RUNTIME_BUCKET_ADDITIONAL_STATEMENT_MAX_CHARS;
    return Stack.of(scope).toJsonString({
        partition: Stack.of(scope).partition,
        accountId: Stack.of(scope).account,
        stackName: coreStackName(scope),
        validationRoleArn: validationRole ? validationRole.roleArn : "",
        rulesRoleArn: rulesRole ? rulesRole.roleArn : "",
        roleNamePrefix: prefix,
        precreatedRoles: precreated,
        presignedAllowedIpRanges: restrictions?.allowedIpRanges ?? [],
        presignedAllowedVpceIds: restrictions?.allowedVpceIds ?? [],
        ...(additionalFits ? { additionalStatement: JSON.parse(additional) } : {}),
        ...(additional.length > 0 && !additionalFits ? { additionalStatementOmitted: true } : {}),
        // The add-on lane (common/addonRuntimeBucketAccess.ts): only the contributions of add-ons this
        // configuration builds; the member is absent when there are none, so the value is as it was.
        ...(addonContributions.length > 0 ? { addonContributions } : {}),
    });
}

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
    subnets: ec2.ISubnet[],
    validationFunction?: lambda.IFunction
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

    // The register route refuses the deployment's access-log bucket (its name; the auxiliary,
    // artefacts and web buckets are resolved from the resource names at run time).
    fun.addEnvironment(
        VAMS_ACCESS_LOGS_BUCKET_ENV,
        storageResources.s3.accessLogsBucket.bucketName
    );

    // GET /buckets/{bucketId}/accessPolicy and the register answer generate the bucket's access from
    // these deployment values; the web origin of its CORS rule is read at run time.
    fun.addEnvironment(
        RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT_ENV,
        runtimeBucketAccessPolicyContext(
            scope,
            config,
            validationFunction?.role,
            rulesFunction?.role
        )
    );

    // A validation request starts the validation function: an asynchronous invoke of that one function.
    if (validationFunction) {
        fun.addEnvironment(BUCKET_VALIDATION_FUNCTION_ENV, validationFunction.functionName);
        fun.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["lambda:InvokeFunction"],
                resources: [validationFunction.functionArn],
            })
        );
    }

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    return fun;
}

/** The variable that names the validation function to the bucket routes (backend
 * common/runtimeBucketEvents.ENV_VALIDATION_FUNCTION_NAME). */
export const BUCKET_VALIDATION_FUNCTION_ENV = "BUCKET_VALIDATION_FUNCTION_NAME";
/** The variable that names the deployment's access-log bucket (backend
 * common/runtimeBucketEvents.ENV_ACCESS_LOGS_BUCKET_NAME). */
export const VAMS_ACCESS_LOGS_BUCKET_ENV = "VAMS_ACCESS_LOGS_BUCKET_NAME";
/** The variable that names the canary role to the validation function. */
export const BUCKET_VALIDATION_CANARY_ROLE_ENV = "BUCKET_VALIDATION_CANARY_ROLE_ARN";

/**
 * The S3 asset buckets table read actions of the validation function: the registration and the rows of
 * its bucket (the bucket name index included). Its one write is a separate statement limited to the
 * attributes a run sets.
 */
export const BUCKET_VALIDATION_TABLE_READ_ACTIONS = ["dynamodb:GetItem", "dynamodb:Query"];
/** The attributes the validation function's UpdateItem may name: the table key and what a run writes. */
export const BUCKET_VALIDATION_WRITE_ATTRIBUTES = [
    "bucketId",
    "bucketName:baseAssetsPrefix",
    "validation",
    "isVersioningEnabled",
];

/** The most validation runs at a time (an internally invoked function). */
export const BUCKET_VALIDATION_CONCURRENCY = 2;

export interface BucketValidationResources {
    validationFunction: lambda.Function;
    canaryRole: iam.Role;
}

/**
 * The validation function of buckets registered at run time (`handlers/buckets/bucketValidation.py`,
 * ApiBuilder3, next to the bucket routes that start it; built only when
 * app.assetBuckets.runtimeRegistration.enabled is true), and its canary role.
 *
 * - 15-minute timeout (the run waits up to 90 seconds for the test object's event); reserved concurrency
 *   2; an asynchronous invoke is not retried (a run that fails is written `failed` and the user requests
 *   another) and a queued one is dropped after 15 minutes (the routes allow a new request by then).
 * - No Amazon S3 statement: the function reaches a bucket only through the bucket policy that admits the
 *   deployment's access tags (read and write, on its role) and its role ARN (the bucket inspect actions).
 * - The canary role has no permission policy and none of the access tags, and only this function's role
 *   may assume it (`sts:AssumeRole` on that one role ARN). An allow for it can only come from a bucket or
 *   key policy that admits every principal of the account, which the `canaryDenied` check reports.
 * - The table: `GetItem` and `Query` (the table and its indexes), and `UpdateItem` limited by
 *   `dynamodb:Attributes` to the key and the attributes a run writes.
 * - In the VPC under the Lambda builder rule (`useGlobalVpc.enabled && useForAllLambdas`), like the
 *   bucket sync functions whose access it checks, so a bucket policy scoped to the VPC or its endpoints,
 *   or a missing cross-Region Amazon S3 endpoint, fails the run instead of every later ingest. It calls
 *   AWS STS in the deployment Region, DynamoDB, and Amazon S3 in the bucket's Region; the VPC builder's
 *   cross-Region S3 endpoints include app.assetBuckets.runtimeRegistration.regions.
 * - Its name is published under the resource-name prefix (`lambdaFunctions/bucketValidation`); the
 *   bucket routes also get it as an environment variable.
 */
export function buildBucketValidationFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): BucketValidationResources {
    const fun = new lambda.Function(scope, "bucketValidation", {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: "handlers.buckets.bucketValidation.lambda_handler",
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        reservedConcurrentExecutions: BUCKET_VALIDATION_CONCURRENCY,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined, //Use VPC when flagged to use for all lambdas
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            DEPLOYMENT_ACCOUNT_ID: Stack.of(scope).account,
            [VAMS_ACCESS_LOGS_BUCKET_ENV]: storageResources.s3.accessLogsBucket.bucketName,
        },
    });
    fun.configureAsyncInvoke({ retryAttempts: 0, maxEventAge: Duration.minutes(15) });
    // The advisory bucket policy check compares the bucket's policy with the generated statements.
    fun.addEnvironment(
        RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT_ENV,
        runtimeBucketAccessPolicyContext(
            scope,
            config,
            fun.role,
            storageResources.runtimeBucketIngest?.rulesFunction?.role
        )
    );

    const canaryRole = new iam.Role(scope, "bucketValidationCanaryRole", {
        assumedBy: new iam.ArnPrincipal(fun.role!.roleArn),
        description:
            "VAMS bucket validation canary: no permissions and no access tags; a read it is allowed " +
            "shows a bucket or key policy that admits every principal of the account",
    });
    // With pre-created roles the bundle names the trusted role, so `vams-iam-roles` writes the
    // validation role's planned name into the canary's trust (one exact same-account role ARN).
    recordTrustedRole(canaryRole, fun.role);
    fun.addEnvironment(BUCKET_VALIDATION_CANARY_ROLE_ENV, canaryRole.roleArn);
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["sts:AssumeRole"],
            resources: [canaryRole.roleArn],
        })
    );

    const table = storageResources.dynamo.s3AssetBucketsStorageTable;
    table.grant(fun, ...BUCKET_VALIDATION_TABLE_READ_ACTIONS);
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["dynamodb:UpdateItem"],
            resources: [table.tableArn],
            conditions: {
                "ForAllValues:StringEquals": {
                    "dynamodb:Attributes": BUCKET_VALIDATION_WRITE_ATTRIBUTES,
                },
                StringEqualsIfExists: { "dynamodb:ReturnValues": "NONE" },
            },
        })
    );

    // The test object and every bucket check go through the bucket policy that admits these tags (and
    // the role ARN for the inspect actions).
    tagRuntimeBucketAccess(fun.role, "readWrite", config);

    new ssm.StringParameter(scope, "ResourceNameParamBucketValidation", {
        parameterName: `${config.resourceNamesSSMParamPrefix}/${RESOURCE_PARAM_KEYS.lambdaFunctions.bucketValidation}`,
        stringValue: fun.functionName,
    });

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    return { validationFunction: fun, canaryRole };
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
 * - `events:DescribeRule` and `events:PutRule` on the deployment's rules of every Region only (one ARN per
 *   Region whose rule-name pattern matches exactly those rule names, so the grant does not grow with
 *   maxBuckets); `dynamodb:Scan`
 *   on the bucket table only. No grant on any bucket and no access tag: it reads a bucket's notification
 *   configuration through the generated bucket policy's `VamsRulesInspect` statement, which names this
 *   role by its ARN, and reads no object.
 * - `RUNTIME_BUCKET_RULES` carries the inputs of the rule names and the Regions
 *   (`runtimeBucketRulesEnvironment`), not the names: the function rebuilds them.
 * - Outside the VPC whatever useForAllLambdas says (an exception to the Lambda builder rule, listed in
 *   infra/CLAUDE.md): it calls the EventBridge API in every Region of
 *   app.assetBuckets.runtimeRegistration.regions, and the VPC builder creates an EventBridge interface
 *   endpoint in the deployment Region only, so from the VPC there is no path to another Region's API.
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
