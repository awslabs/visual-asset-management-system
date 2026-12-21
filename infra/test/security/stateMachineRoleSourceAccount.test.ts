/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The role a `StateMachine` creates when it is given no `role` trusts `states.amazonaws.com` under
 * `ArnLike aws:SourceArn` with a wildcard state machine name, and CDK writes no
 * `StringEquals aws:SourceAccount` beside it. `StateMachineRoleSourceAccountInjector` adds it, so every
 * VAMS state machine role names its account in both conditions and the IAM roles tool's trust guard
 * accepts it.
 *
 * - Unit: the injector adds `aws:SourceAccount` (a literal account, or `AWS::AccountId` for an
 *   environment-agnostic stack) to a default role's trust and keeps `aws:SourceArn`; with pre-created
 *   roles the IAM policy report carries the same trust; a role passed in through `role` and an unrelated
 *   role are left unchanged; without the injector the condition is absent (control).
 * - T1: in the commercial template, every role that trusts `states.amazonaws.com` under a wildcard
 *   `aws:SourceArn` also carries `aws:SourceAccount` for the account the ARN names. This fails if the
 *   injector is not registered in the core stack.
 */

import * as fs from "fs";
import * as path from "path";
import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import * as sfn from "aws-cdk-lib/aws-stepfunctions";
import { Template } from "aws-cdk-lib/assertions";
import { StateMachineRoleSourceAccountInjector } from "../../lib/aspects/state-machine-role-source-account";
import { SynthResult, expectAbsent, synthTemplate } from "../support/templateSynth";
import { newTestApp } from "../support/testApp";

// One full-app synth.
jest.setTimeout(600_000);

const ENV = { account: "123456789012", region: "us-east-1" };

function smallStack(
    opts: { env?: cdk.Environment; inject?: boolean; app?: cdk.App } = {}
): cdk.Stack {
    const app = opts.app ?? newTestApp();
    const stack = new cdk.Stack(app, "StateMachineRoleStack", { env: opts.env });
    if (opts.inject !== false) {
        cdk.PropertyInjectors.of(stack).add(new StateMachineRoleSourceAccountInjector());
    }
    return stack;
}

function machine(stack: cdk.Stack, role?: iam.IRole): sfn.StateMachine {
    return new sfn.StateMachine(stack, "Machine", {
        definitionBody: sfn.DefinitionBody.fromChainable(new sfn.Pass(stack, "Step")),
        role,
    });
}

function trustStatements(template: Template, logicalIdPrefix: string): any[] {
    const roles = template.findResources("AWS::IAM::Role");
    const ids = Object.keys(roles).filter((id) => id.startsWith(logicalIdPrefix));
    expect(ids).toHaveLength(1);
    return roles[ids[0]].Properties.AssumeRolePolicyDocument.Statement;
}

describe("StateMachineRoleSourceAccountInjector", () => {
    it("adds aws:SourceAccount to the default role of a state machine and keeps aws:SourceArn", () => {
        const stack = smallStack({ env: ENV });
        machine(stack);
        const statements = trustStatements(Template.fromStack(stack), "MachineRole");
        expect(statements).toHaveLength(1);
        expect(statements[0].Principal).toEqual({ Service: "states.amazonaws.com" });
        expect(statements[0].Condition.StringEquals).toEqual({
            "aws:SourceAccount": "123456789012",
        });
        expect(SynthResult.flatten(statements[0].Condition.ArnLike["aws:SourceArn"])).toContain(
            ":states:us-east-1:123456789012:stateMachine:*"
        );
    });

    it("control: without the injector the default role has no aws:SourceAccount", () => {
        const stack = smallStack({ env: ENV, inject: false });
        machine(stack);
        const statements = trustStatements(Template.fromStack(stack), "MachineRole");
        expect(statements[0].Condition.ArnLike).toBeDefined();
        expect(statements[0].Condition.StringEquals).toBeUndefined();
    });

    it("uses AWS::AccountId for an environment-agnostic stack", () => {
        const stack = smallStack();
        machine(stack);
        const statements = trustStatements(Template.fromStack(stack), "MachineRole");
        expect(statements[0].Condition.StringEquals).toEqual({
            "aws:SourceAccount": { Ref: "AWS::AccountId" },
        });
    });

    it("leaves a role passed in through role, and any other role, unchanged", () => {
        const stack = smallStack({ env: ENV });
        const own = new iam.Role(stack, "OwnRole", {
            assumedBy: new iam.ServicePrincipal("states.amazonaws.com"),
        });
        machine(stack, own);
        new iam.Role(stack, "OtherRole", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        });
        const template = Template.fromStack(stack);
        expect(trustStatements(template, "OwnRole")[0].Condition).toBeUndefined();
        expect(trustStatements(template, "OtherRole")[0].Condition).toBeUndefined();
        expect(Object.keys(template.findResources("AWS::IAM::Role"))).toHaveLength(2);
    });

    it("with pre-created roles, the IAM policy report carries aws:SourceAccount too", () => {
        const app = newTestApp();
        iam.Role.customizeRoles(app, { preventSynthesis: false });
        const stack = smallStack({ env: ENV, app });
        machine(stack);
        const assembly = app.synth();
        const report = JSON.parse(
            fs.readFileSync(path.join(assembly.directory, "iam-policy-report.json"), "utf8")
        );
        const roles = (report.roles ?? []) as any[];
        const role = roles.find((r) => String(r.roleConstructPath).endsWith("/Machine/Role"));
        expect(role).toBeDefined();
        const trust = JSON.stringify(role.assumeRolePolicy);
        expect(trust).toContain('"aws:SourceAccount":"123456789012"');
        expect(trust).toContain("aws:SourceArn");
    });
});

describe("state machine role trust in the commercial template", () => {
    it("pins aws:SourceAccount beside every wildcard aws:SourceArn that trusts Step Functions", () => {
        const s = synthTemplate("commercial");
        const statesTrust = s
            .ofType("AWS::IAM::Role")
            .flatMap((role) =>
                ((role.properties.AssumeRolePolicyDocument?.Statement ?? []) as any[]).map(
                    (statement) => ({ role, statement })
                )
            )
            .filter(({ statement }) =>
                ([] as unknown[])
                    .concat(statement.Principal?.Service ?? [])
                    .some((p) => SynthResult.flatten(p) === "states.amazonaws.com")
            );
        const wildcardArn = statesTrust.filter(({ statement }) =>
            SynthResult.flatten(statement.Condition?.ArnLike?.["aws:SourceArn"] ?? "").endsWith(
                ":stateMachine:*"
            )
        );
        const unpinned = wildcardArn
            .filter(({ statement }) => {
                const arn = SynthResult.flatten(statement.Condition.ArnLike["aws:SourceArn"]);
                const account = /:states:[^:]+:(\d{12}):stateMachine:\*$/.exec(arn)?.[1];
                const pinned = statement.Condition?.StringEquals?.["aws:SourceAccount"];
                return (
                    account === undefined ||
                    pinned === undefined ||
                    SynthResult.flatten(pinned) !== account
                );
            })
            .map(({ role }) => `${role.stack}/${role.logicalId}`);
        expectAbsent("a wildcard aws:SourceArn without aws:SourceAccount", unpinned, {
            description:
                "the commercial template has state machine roles with a wildcard aws:SourceArn",
            count: wildcardArn.length,
        });
    });
});
