/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import { NestedStack } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { Function as LambdaFunction, LayerVersion } from "aws-cdk-lib/aws-lambda";
import { NagSuppressions } from "cdk-nag";
import { storageResources } from "../storage/storageBuilder-nestedStack";
import { buildAuditLogService, AUDIT_LOG_ROUTES } from "../../lambdaBuilder/auditFunctions";
import {
    buildBucketService,
    buildBucketValidationFunction,
    BUCKET_REGISTRATION_ROUTES,
} from "../../lambdaBuilder/bucketFunctions";
import {
    buildUploadSessionCleanup,
    buildUploadSessionFinaliser,
    buildUploadSessionService,
    UPLOAD_SESSION_ROUTES,
} from "../../lambdaBuilder/uploadSessionFunctions";
import { RouteRegistry, attachFunctionToApi } from "./apiRouteRegistry";
import * as Config from "../../../config/config";
import { buildUploadSessionQueues } from "./constructs/uploadSessionQueues";

/**
 * Properties for the third API builder nested stack.
 */
export interface ApiBuilder3NestedStackProps {
    config: Config.Config;
    registry: RouteRegistry;
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    /** The subscription email function (built in ApiBuilder) the upload session finaliser invokes. */
    sendEmailFunction: LambdaFunction;
    vpc: ec2.IVpc;
    subnets: ec2.ISubnet[];
    // Which services this stack builds: audit log search (app.auditLogging.search.enabled) and the
    // run-time bucket registration routes (app.assetBuckets.runtimeRegistration.enabled). The core
    // stack builds the stack only when at least one is on.
    auditSearchEnabled: boolean;
    runtimeBucketsEnabled: boolean;
}

/**
 * ApiBuilder3NestedStack
 *
 * Third backend API nested stack. It holds the audit log search service and its five `/audit`
 * routes, and the run-time bucket registration service and its `/buckets/register` and
 * `/buckets/{bucketId}` routes, each only when its switch is on. With `useGlobalVpc.useForAllLambdas` on, every function carries a VpcConfig block and a
 * security group, so a template body grows fast, and CloudFormation refuses a change set for a body
 * over 1,000,000 bytes ("Template may not exceed 1000000 bytes"). Resource count is not the
 * constraint; the body is, and only a new template adds body budget. This stack holds the audit
 * search resources apart from ApiBuilder2, and the shared IAM suppressions are written once by
 * `addIamNagSuppressions` (#1647), which keeps ApiBuilder2 at about 0.65 MB in that cell.
 * `test/api/nestedTemplateSizeGuard.test.ts` fails the build when a template nears the limit in the
 * shipped cells, so the next stack to fill up is caught before a deploy.
 *
 * The resumable upload session service (`app.uploadSessions.enabled`, default true) and its stream
 * cleanup function are built here as well, for the same reason: they hold the `/uploads/sessions`
 * routes apart from ApiBuilder2. The stack exists when either feature is on.
 *
 * The audit service deploys when `app.auditLogging.search.enabled` is true (the default) and access is
 * decided by authorization (Tier 1 route, Tier 2 per log group). Its handle table lives in the
 * storage stack. Building the function here moves no logical id of any other function, so no other
 * function is re-keyed or replaced because of it.
 *
 * Routes register into the same RouteRegistry as every other API stack and the REST API stack
 * (built last) renders them, so the API Gateway deployment and the path-tree quota are unchanged by
 * where a function is built.
 */
export class ApiBuilder3NestedStack extends NestedStack {
    constructor(parent: Construct, name: string, props: ApiBuilder3NestedStackProps) {
        super(parent, name);

        const {
            config,
            registry,
            storageResources,
            lambdaCommonBaseLayer,
            vpc,
            subnets,
            sendEmailFunction,
        } = props;

        if (props.auditSearchEnabled) {
            const auditLogService = buildAuditLogService(
                this,
                lambdaCommonBaseLayer,
                storageResources,
                config,
                vpc,
                subnets
            );
            for (const route of AUDIT_LOG_ROUTES) {
                attachFunctionToApi(this, auditLogService, {
                    routePath: route.routePath,
                    method: route.method,
                    registry: registry,
                });
            }
        }

        if (props.runtimeBucketsEnabled) {
            // The validation function the routes start (and its canary role) sits beside them: the
            // canary's trust names this function's role.
            const { validationFunction } = buildBucketValidationFunction(
                this,
                lambdaCommonBaseLayer,
                storageResources,
                config,
                vpc,
                subnets
            );
            const bucketService = buildBucketService(
                this,
                lambdaCommonBaseLayer,
                storageResources,
                config,
                vpc,
                subnets,
                validationFunction
            );
            for (const route of BUCKET_REGISTRATION_ROUTES) {
                attachFunctionToApi(this, bucketService, {
                    routePath: route.routePath,
                    method: route.method,
                    registry: registry,
                });
            }
        }

        // The resumable upload session service, its stream cleanup function and their queues (#1528), only
        // when app.uploadSessions.enabled is true. The queues and their alarms are built here, with the
        // functions that consume them, so they cost the storage stack no Output (constructs/uploadSessionQueues.ts);
        // the files table stays in the storage stack.
        if (storageResources.uploadSessions) {
            const uploadSessionQueues = buildUploadSessionQueues(
                this,
                config,
                storageResources.encryption.kmsKey
            );
            const uploadSessionService = buildUploadSessionService(
                this,
                lambdaCommonBaseLayer,
                storageResources,
                config,
                vpc,
                subnets
            );
            for (const route of UPLOAD_SESSION_ROUTES) {
                attachFunctionToApi(this, uploadSessionService, {
                    routePath: route.routePath,
                    method: route.method,
                    registry: registry,
                });
            }
            buildUploadSessionCleanup(
                this,
                lambdaCommonBaseLayer,
                storageResources,
                uploadSessionQueues,
                config,
                vpc,
                subnets
            );
            buildUploadSessionFinaliser(
                this,
                lambdaCommonBaseLayer,
                storageResources,
                uploadSessionQueues,
                sendEmailFunction,
                config,
                vpc,
                subnets
            );
        }

        // Nag suppressions, scoped with appliesTo as in ApiBuilder2: the audit-table and log
        // group wildcards and the index ARNs of one table, not every IAM5 wildcard.
        NagSuppressions.addResourceSuppressions(
            this,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "Audit-table reads and log-group access use action wildcards on VAMS resources.",
                    appliesTo: [{ regex: "/Action::(dynamodb|logs|s3):.*/g" }],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason:
                        "Index ARNs of one named table: a table grant covers its global secondary " +
                        "indexes, and an index query is denied without them.",
                    appliesTo: [{ regex: "/^Resource::<.*Table.*\\.Arn>\\/index\\/\\*$/g" }],
                },
            ],
            true
        );
    }
}
