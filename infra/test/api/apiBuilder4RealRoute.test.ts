/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A route family placed in ApiBuilder4 the way the next feature will (#3165): the route hook builds a
 * real Lambda with the repo's builder pattern from the stack's props and registers it with
 * attachRoutes. The full core stack is synthesized (with cdk-nag) and the REST API must render the
 * method and grant API Gateway the invoke permission on that function, while every template stays
 * under the size guard's threshold.
 */
import { synthTemplate, SynthResult } from "../support/templateSynth";
import { nestedTemplateKeyFor } from "../support/iamPolicySize";

jest.setTimeout(900_000);

// The same literal as in the mock below (a jest.mock factory cannot read module variables).
const EXAMPLE_PATH = "/zz-apibuilder4-example/{exampleId}";

jest.mock("../../lib/nestedStacks/apiLambda/apiBuilder4Routes", () => ({
    buildApiBuilder4Routes: (stack: any, props: any) => {
        /* eslint-disable @typescript-eslint/no-var-requires */
        const path = require("path");
        const lambda = require("aws-cdk-lib/aws-lambda");
        const { Duration } = require("aws-cdk-lib");
        const { HttpMethod } = require("aws-cdk-lib/aws-apigatewayv2");
        const Config = require("../../config/config");
        const security = require("../../lib/helper/security");
        const { NagSuppressions } = require("cdk-nag");
        /* eslint-enable @typescript-eslint/no-var-requires */
        const { config, vpc, subnets, storageResources, lambdaCommonBaseLayer } = props;
        const inVpc = config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas;
        const fn = new lambda.Function(stack, "apiBuilder4Example", {
            code: lambda.Code.fromAsset(path.join(__dirname, "../../../backend/backend")),
            handler: "handlers.audit.auditLogService.lambda_handler",
            runtime: Config.LAMBDA_PYTHON_RUNTIME,
            layers: [lambdaCommonBaseLayer],
            timeout: Duration.seconds(config.app.api.apiGatewayRest.apiGatewayTimeoutTime),
            memorySize: Config.LAMBDA_MEMORY_SIZE,
            vpc: inVpc ? vpc : undefined,
            vpcSubnets: inVpc ? { subnets } : undefined,
        });
        security.kmsKeyLambdaPermissionAddToResourcePolicy(fn, storageResources.encryption.kmsKey);
        security.setupSecurityAndLoggingEnvironmentAndPermissions(fn, storageResources);
        security.globalLambdaEnvironmentsAndPermissions(fn, config);
        security.suppressCdkNagLambda(fn);
        // The IAM5 suppressions a family adds on the stack, scoped with appliesTo, as ApiBuilder3 does.
        NagSuppressions.addResourceSuppressions(
            stack,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "Example family: action wildcards on VAMS resources from the shared helpers.",
                    appliesTo: [{ regex: "/Action::(dynamodb|logs|s3|kms):.*/g" }],
                },
                {
                    id: "AwsSolutions-IAM5",
                    reason: "Index ARNs of one named table: a table grant covers its indexes.",
                    appliesTo: [{ regex: "/^Resource::<.*Table.*\\.Arn>\\/index\\/\\*$/g" }],
                },
            ],
            true
        );
        stack.attachRoutes(fn, [
            { routePath: "/zz-apibuilder4-example/{exampleId}", method: HttpMethod.GET },
        ]);
    },
}));

let s: SynthResult;
beforeAll(() => {
    s = synthTemplate("commercial", { nag: true, sharedCache: false });
});

test("the Lambda is built in ApiBuilder4", () => {
    const key = nestedTemplateKeyFor(s, "ApiBuilder4");
    const fns = Object.entries(s.templates[key].Resources as Record<string, any>).filter(
        ([id, r]: [string, any]) =>
            r.Type === "AWS::Lambda::Function" && id.startsWith("apiBuilder4Example")
    );
    expect(fns).toHaveLength(1);
});

test("the REST API renders the method for the ApiBuilder4 route", () => {
    const api = s.ofType("AWS::ApiGateway::RestApi")[0];
    const paths = api.properties.Body?.paths ?? {};
    expect(Object.keys(paths)).toContain(EXAMPLE_PATH);
    expect(Object.keys(paths[EXAMPLE_PATH])).toEqual(expect.arrayContaining(["get"]));
});

test("API Gateway gets invoke permission on the ApiBuilder4 function", () => {
    const perms = s
        .ofType("AWS::Lambda::Permission")
        .filter(
            (p) =>
                p.properties.Action === "lambda:InvokeFunction" &&
                /ApiBuilder4.*apiBuilder4Example/.test(JSON.stringify(p.properties.FunctionName))
        );
    expect(perms).toHaveLength(1);
    expect(JSON.stringify(perms[0].properties.Principal)).toContain("apigateway");
});

test("cdk-nag reports no error in ApiBuilder4", () => {
    expect(s.errors.filter((e) => /ApiBuilder4/.test(JSON.stringify(e)))).toEqual([]);
});

test("every template stays under the size guard's standard threshold", () => {
    const over = Object.entries(s.templates)
        .map(([key, t]) => [key, JSON.stringify(t).length] as [string, number])
        .filter(([, bytes]) => bytes > 940_000);
    expect(over).toEqual([]);
});
