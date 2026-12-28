/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import { NestedStack } from "aws-cdk-lib";
import * as cloudformation from "aws-cdk-lib/aws-cloudformation";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as apigateway from "aws-cdk-lib/aws-apigatewayv2";
import { Function as LambdaFunction } from "aws-cdk-lib/aws-lambda";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { storageResources } from "../storage/storageBuilder-nestedStack";
import { RouteRegistry, attachFunctionToApi } from "./apiRouteRegistry";
import * as Config from "../../../config/config";

/**
 * Properties for the fourth API builder nested stack.
 */
export interface ApiBuilder4NestedStackProps {
    config: Config.Config;
    registry: RouteRegistry;
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    vpc: ec2.IVpc;
    subnets: ec2.ISubnet[];
}

/** One route of a Lambda placed in ApiBuilder4. */
export interface ApiBuilder4Route {
    routePath: string;
    method: apigateway.HttpMethod;
    allowAnonymous?: boolean;
}

/**
 * ApiBuilder4NestedStack
 *
 * Fourth backend API nested stack, and the home of every NEW API route family (#3165). It is built in
 * every deployment and every partition and, today, holds no Lambda and no route: no function that
 * exists in ApiBuilder, ApiBuilder2 or ApiBuilder3 moved here, so no logical id of an existing
 * resource changed and nothing is replaced on upgrade. The next feature builds its Lambdas in this
 * stack (`new ApiBuilder4NestedStack` hands the builder `this`, `config`, `storageResources`,
 * `lambdaCommonBaseLayer`, `vpc` and `subnets` exactly as ApiBuilder3 does), then registers each route
 * with {@link ApiBuilder4NestedStack.attachRoutes}.
 *
 * Why a placeholder resource: CloudFormation rejects a nested template with no resources. A wait
 * condition handle is free, needs no IAM role, has no physical name, and exists in every partition,
 * the same device the CustomBuilder stack uses. It was chosen over an SSM parameter, which needs a
 * name (a collision and a resource-name pattern to maintain) and a value nothing reads.
 *
 * Routes register into the same RouteRegistry as every other API stack and the REST API stack (built
 * last, after this one: Rule 9) renders them, so the API Gateway deployment and the path tree do not
 * depend on where a function is built. Each API stack stays under the template-size thresholds in
 * `test/api/nestedTemplateSizeGuard.test.ts`; see "Where new API routes go" in `infra/CLAUDE.md`.
 */
export class ApiBuilder4NestedStack extends NestedStack {
    private readonly registry: RouteRegistry;

    constructor(parent: Construct, name: string, props: ApiBuilder4NestedStackProps) {
        super(parent, name);

        this.registry = props.registry;

        // CloudFormation rejects a nested template with no resources; a wait-condition handle is a
        // free, permissionless placeholder that keeps the stack valid until the first function lands.
        new cloudformation.CfnWaitConditionHandle(this, "ApiBuilder4Placeholder");

        // New Lambdas and their routes go below this line (see the class comment). Add the IAM5
        // suppressions scoped with appliesTo, as ApiBuilder3 does, and keep a function's nag
        // suppressions in the same stack as the function.
    }

    /** Register the routes of a Lambda built in this stack into the shared route registry. */
    public attachRoutes(lambdaFunction: LambdaFunction, routes: ApiBuilder4Route[]): void {
        for (const route of routes) {
            attachFunctionToApi(this, lambdaFunction, {
                routePath: route.routePath,
                method: route.method,
                allowAnonymous: route.allowAnonymous,
                registry: this.registry,
            });
        }
    }
}
