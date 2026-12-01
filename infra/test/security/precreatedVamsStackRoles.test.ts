/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #2170, unit tier: the two pieces of VAMS code that stopped a synth with pre-created VAMS stack roles
 * (`app.iamRoleConfig.useCustomVamsStackRoles`, which calls `iam.Role.customizeRoles` on the app).
 *
 * - `addRoleDefaultPolicySuppressionsByPath`: with customized roles AWS CDK creates no role
 *   `DefaultPolicy`, so cdk-nag's own by-path suppression of it throws. The helper skips that case and
 *   is otherwise the cdk-nag call, writing the same metadata.
 * - `configureApiCloudWatchRoleReuse`: with role synthesis prevented the REST API CloudWatch role has
 *   no `AWS::IAM::Role` resource, and reading its name crashed the synth. With pre-created roles the
 *   reuse decision is not built at all.
 *
 * The full-app synth of the documented workflow is `precreatedVamsStackRolesSynth.test.ts`.
 */

import * as cdk from "aws-cdk-lib";
import * as apigw from "aws-cdk-lib/aws-apigateway";
import * as iam from "aws-cdk-lib/aws-iam";
import { Template } from "aws-cdk-lib/assertions";
import { NagPackSuppression, NagSuppressions } from "cdk-nag";
import { addRoleDefaultPolicySuppressionsByPath } from "../../lib/helper/security";
import { configureApiCloudWatchRoleReuse } from "../../lib/nestedStacks/apiLambda/constructs/api-cloudwatch-role-reuse";
import { newTestApp } from "../support/testApp";

const STACK = "PrecreatedRolesUnit";
const ROLE_ID = "Worker";
const DEFAULT_POLICY_PATH = `/${STACK}/${ROLE_ID}/DefaultPolicy/Resource`;
const SUPPRESSIONS: NagPackSuppression[] = [
    { id: "AwsSolutions-IAM5", reason: "Unit test suppression.", appliesTo: ["Resource::*"] },
];

type Mode = "normal" | "report" | "prevent";

/** A stack with one role holding one statement, its roles customized as `mode` says. */
function roleStack(mode: Mode): { app: cdk.App; stack: cdk.Stack; role: iam.Role } {
    const app = newTestApp();
    if (mode !== "normal") {
        iam.Role.customizeRoles(app, {
            preventSynthesis: mode === "prevent",
            usePrecreatedRoles: { [`${STACK}/${ROLE_ID}`]: "customer-worker-role" },
        });
    }
    const stack = new cdk.Stack(app, STACK, {
        env: { account: "123456789012", region: "us-east-1" },
    });
    const role = new iam.Role(stack, ROLE_ID, {
        assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
    });
    role.addToPrincipalPolicy(
        new iam.PolicyStatement({ actions: ["s3:GetObject"], resources: ["*"] })
    );
    return { app, stack, role };
}

describe("addRoleDefaultPolicySuppressionsByPath", () => {
    test("[control] with customized roles the role has no default policy and cdk-nag's call throws", () => {
        for (const mode of ["report", "prevent"] as const) {
            const { stack, role } = roleStack(mode);
            expect(role.node.tryFindChild("DefaultPolicy")).toBeUndefined();
            expect(() =>
                NagSuppressions.addResourceSuppressionsByPath(
                    stack,
                    DEFAULT_POLICY_PATH,
                    SUPPRESSIONS,
                    true
                )
            ).toThrow(/did not match any resource/);
        }
    });

    test.each(["report", "prevent"] as const)(
        "with customized roles (%s mode) it skips the suppression and the stack synthesizes",
        (mode) => {
            const { stack } = roleStack(mode);
            expect(() =>
                addRoleDefaultPolicySuppressionsByPath(
                    stack,
                    DEFAULT_POLICY_PATH,
                    SUPPRESSIONS,
                    true
                )
            ).not.toThrow();
            const template = Template.fromStack(stack);
            expect(Object.keys(template.findResources("AWS::IAM::Policy"))).toEqual([]);
        }
    );

    test("on a role with a default policy it writes exactly what cdk-nag's call writes", () => {
        const viaHelper = roleStack("normal");
        addRoleDefaultPolicySuppressionsByPath(
            viaHelper.stack,
            DEFAULT_POLICY_PATH,
            SUPPRESSIONS,
            true
        );
        const viaNag = roleStack("normal");
        NagSuppressions.addResourceSuppressionsByPath(
            viaNag.stack,
            DEFAULT_POLICY_PATH,
            SUPPRESSIONS,
            true
        );
        const helperTemplate = Template.fromStack(viaHelper.stack).toJSON();
        expect(helperTemplate).toEqual(Template.fromStack(viaNag.stack).toJSON());
        // The suppression really landed: the comparison above also holds if neither call wrote anything.
        const policies = Object.values<any>(helperTemplate.Resources).filter(
            (r) => r.Type === "AWS::IAM::Policy"
        );
        expect(policies).toHaveLength(1);
        expect(policies[0].Metadata?.cdk_nag?.rules_to_suppress).toEqual([
            expect.objectContaining({ id: "AwsSolutions-IAM5", reason: "Unit test suppression." }),
        ]);
    });

    test("a mistyped role path still fails the synth, with cdk-nag's message", () => {
        for (const mode of ["normal", "prevent"] as const) {
            const { stack } = roleStack(mode);
            expect(() =>
                addRoleDefaultPolicySuppressionsByPath(
                    stack,
                    `/${STACK}/NoSuchRole/DefaultPolicy/Resource`,
                    SUPPRESSIONS
                )
            ).toThrow(/did not match any resource/);
        }
    });

    test("a path that is not a role default policy is refused", () => {
        const { stack } = roleStack("normal");
        expect(() =>
            addRoleDefaultPolicySuppressionsByPath(
                stack,
                `/${STACK}/${ROLE_ID}/Resource`,
                SUPPRESSIONS
            )
        ).toThrow(/does not end in \/DefaultPolicy\/Resource/);
    });
});

describe("configureApiCloudWatchRoleReuse with pre-created roles", () => {
    /** A REST API with its CloudWatch role, its roles customized as `mode` says. */
    function restApiStack(mode: Mode): { stack: cdk.Stack; restApi: apigw.RestApi } {
        const app = newTestApp();
        if (mode !== "normal") {
            iam.Role.customizeRoles(app, {
                preventSynthesis: mode === "prevent",
                usePrecreatedRoles: { [`${STACK}/Api/CloudWatchRole`]: "customer-apigw-logs-role" },
            });
        }
        const stack = new cdk.Stack(app, STACK, {
            env: { account: "123456789012", region: "us-east-1" },
        });
        const restApi = new apigw.RestApi(stack, "Api", { cloudWatchRole: true });
        restApi.root.addMethod("GET", new apigw.MockIntegration());
        return { stack, restApi };
    }

    const decisions = (stack: cdk.Stack) =>
        Object.keys(Template.fromStack(stack).findResources("AWS::CloudFormation::CustomResource"));

    test("[control] with VAMS-created roles the decision is built", () => {
        const { stack, restApi } = restApiStack("normal");
        expect(configureApiCloudWatchRoleReuse(stack, restApi, "")).toBeDefined();
        expect(decisions(stack)).toHaveLength(1);
    });

    test.each(["report", "prevent"] as const)(
        "%s mode: nothing is built and the account setting is the role's own",
        (mode) => {
            const { stack, restApi } = restApiStack(mode);
            expect(configureApiCloudWatchRoleReuse(stack, restApi, "", true)).toBeUndefined();
            expect(decisions(stack)).toEqual([]);
            const template = Template.fromStack(stack);
            const accounts = Object.values<any>(template.findResources("AWS::ApiGateway::Account"));
            expect(accounts).toHaveLength(1);
            const roleArn = JSON.stringify(accounts[0].Properties.CloudWatchRoleArn);
            expect(roleArn).not.toContain("Fn::If");
            // The deployable synth names the pre-created role. The report-mode synth is never deployed,
            // and there AWS CDK leaves the role name out of the ARN (configuration-reference.md).
            if (mode === "prevent") expect(roleArn).toContain("role/customer-apigw-logs-role");
            // The role itself carries no condition the decision would have added.
            for (const role of Object.values<any>(template.findResources("AWS::IAM::Role"))) {
                expect(role.Condition).toBeUndefined();
            }
        }
    );

    test("prevent mode without the flag: the missing role resource is skipped, not a crash", () => {
        const { stack, restApi } = restApiStack("prevent");
        expect(restApi.node.tryFindChild("CloudWatchRole")!.node.defaultChild).toBeUndefined();
        expect(configureApiCloudWatchRoleReuse(stack, restApi, "")).toBeUndefined();
        expect(decisions(stack)).toEqual([]);
    });
});
