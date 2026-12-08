/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The shared grant suppression does not waive a Step Functions execution or state machine wildcard.
 *
 * `suppressCdkNagErrorsByGrantReadWrite()` waives the account-level task-token form
 * (`states:<region>:<account>:*`). The tag-conditioned `execution:*` / `stateMachine:*` statements of
 * the execution functions are waived by their own entry in ApiBuilder2, so a role that gains an
 * unconditioned grant of that shape through the shared helper still stops the synth.
 */

import * as cdk from "aws-cdk-lib";
import { Annotations, Match } from "aws-cdk-lib/assertions";
import * as iam from "aws-cdk-lib/aws-iam";
import { AwsSolutionsChecks } from "cdk-nag";
import * as fs from "fs";
import * as path from "path";
import { suppressCdkNagErrorsByGrantReadWrite } from "../../lib/helper/security";
import { newTestApp } from "../support/testApp";

function iam5Findings(resource: string) {
    const app = newTestApp();
    const stack = new cdk.Stack(app, "StatesNag", {
        env: { account: "123456789012", region: "us-east-1" },
    });
    const role = new iam.Role(stack, "Grantee", {
        assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
    });
    role.addToPolicy(
        new iam.PolicyStatement({
            actions: ["states:StopExecution"],
            resources: [resource],
        })
    );
    suppressCdkNagErrorsByGrantReadWrite(role);
    cdk.Aspects.of(stack).add(new AwsSolutionsChecks());
    return Annotations.fromStack(stack).findError("*", Match.stringLikeRegexp("AwsSolutions-IAM5"));
}

describe("shared grant suppression and Step Functions wildcards", () => {
    test("the task-token callback form is still waived", () => {
        expect(iam5Findings("arn:aws:states:us-east-1:123456789012:*")).toHaveLength(0);
    });

    test("an unconditioned execution:* is a finding", () => {
        expect(
            iam5Findings("arn:aws:states:us-east-1:123456789012:execution:*").length
        ).toBeGreaterThan(0);
    });

    test("an unconditioned stateMachine:* is a finding", () => {
        expect(
            iam5Findings("arn:aws:states:us-east-1:123456789012:stateMachine:*").length
        ).toBeGreaterThan(0);
    });

    test("only the four execution functions carry the tag-scoped waiver in ApiBuilder2", () => {
        const source = fs.readFileSync(
            path.resolve(__dirname, "../../lib/nestedStacks/apiLambda/apiBuilder2-nestedStack.ts"),
            "utf-8"
        );
        const start = source.indexOf("tagScopedStatesSuppressions: NagPackSuppression[]");
        expect(start).toBeGreaterThan(0);
        const loop = source.slice(source.indexOf("for (const id of [", start));
        const ids = [...loop.slice(0, loop.indexOf("]) {")).matchAll(/"([A-Za-z]+)"/g)].map(
            (m) => m[1]
        );
        expect(ids.sort()).toEqual(
            ["executionDetails", "executionLogs", "executionService", "handleExecutionError"].sort()
        );
    });
});
