/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import { NestedStack } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as apigateway from "aws-cdk-lib/aws-apigatewayv2";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { NagSuppressions } from "cdk-nag";
import { storageResources } from "../storage/storageBuilder-nestedStack";
import { buildAuditLogService, AUDIT_LOG_ROUTES } from "../../lambdaBuilder/auditFunctions";
import { buildUsageMetricsServiceFunction } from "../../lambdaBuilder/usageMetricsFunctions";
import {
    buildFavoritesServiceFunction,
    buildFavoritesCleanupFunction,
    FAVORITES_ROUTES,
} from "../../lambdaBuilder/favoritesFunctions";
import {
    buildBucketService,
    buildBucketValidationFunction,
    BUCKET_REGISTRATION_ROUTES,
} from "../../lambdaBuilder/bucketFunctions";
import { RouteRegistry, attachFunctionToApi } from "./apiRouteRegistry";
import * as Config from "../../../config/config";

/**
 * Properties for the third API builder nested stack.
 */
export interface ApiBuilder3NestedStackProps {
    config: Config.Config;
    registry: RouteRegistry;
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    vpc: ec2.IVpc;
    subnets: ec2.ISubnet[];
    // Which optional services this stack builds: audit log search (app.auditLogging.search.enabled)
    // and the run-time bucket registration routes (app.assetBuckets.runtimeRegistration.enabled).
    // The stack itself is always built, because it holds the usage metrics read service.
    auditSearchEnabled: boolean;
    runtimeBucketsEnabled: boolean;
}

/**
 * ApiBuilder3NestedStack
 *
 * Third backend API nested stack, always built. It holds the usage metrics read service and its two
 * `/metrics` routes, and, each only when its switch is on, the audit log search service and its five
 * `/audit` routes and the run-time bucket registration service and its `/buckets/register` and
 * `/buckets/{bucketId}` routes. With `useGlobalVpc.useForAllLambdas` on, every function carries a VpcConfig block and a
 * security group, so a template body grows fast, and CloudFormation refuses a change set for a body
 * over 1,000,000 bytes ("Template may not exceed 1000000 bytes"). Resource count is not the
 * constraint; the body is, and only a new template adds body budget. This stack holds the audit
 * search resources apart from ApiBuilder2, and the shared IAM suppressions are written once by
 * `addIamNagSuppressions` (#1647), which keeps ApiBuilder2 at about 0.65 MB in that cell.
 * `test/api/nestedTemplateSizeGuard.test.ts` fails the build when a template nears the limit in the
 * shipped cells, so the next stack to fill up is caught before a deploy.
 *
 * The audit service (not the stack) deploys when `app.auditLogging.search.enabled` is true (the default) and access is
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

        const { config, registry, storageResources, lambdaCommonBaseLayer, vpc, subnets } = props;

        // Usage metrics read API (#3103): the counters of one asset and of its files. Read only. Built
        // here and not in ApiBuilder2 to keep that template's worst-case cell under the budget.
        const usageMetricsService = buildUsageMetricsServiceFunction(
            this,
            lambdaCommonBaseLayer,
            storageResources,
            config,
            vpc,
            subnets
        );
        attachFunctionToApi(this, usageMetricsService, {
            routePath: "/database/{databaseId}/assets/{assetId}/metrics",
            method: apigateway.HttpMethod.GET,
            registry: registry,
        });
        attachFunctionToApi(this, usageMetricsService, {
            routePath: "/database/{databaseId}/assets/{assetId}/metrics/files",
            method: apigateway.HttpMethod.GET,
            registry: registry,
        });

        // Favorites (#3103): the favorites API and the cleanup consumer of a permanently deleted asset.
        const favoritesService = buildFavoritesServiceFunction(
            this,
            lambdaCommonBaseLayer,
            storageResources,
            config,
            vpc,
            subnets
        );
        for (const route of FAVORITES_ROUTES) {
            attachFunctionToApi(this, favoritesService, {
                routePath: route.routePath,
                method: route.method,
                registry: registry,
            });
        }
        buildFavoritesCleanupFunction(
            this,
            lambdaCommonBaseLayer,
            storageResources,
            config,
            vpc,
            subnets
        );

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
