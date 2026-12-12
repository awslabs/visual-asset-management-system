/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #2623, #2624: the IAM role bundle builder on a small app, with golden output.
 *
 * The full-app behaviour is in iamRoleBundleSynth.test.ts. Here every statement shape the bundle
 * handles is one line of a tiny stack, so a change to the evaluator shows as a small diff.
 */

import * as cdk from "aws-cdk-lib";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as events from "aws-cdk-lib/aws-events";
import * as iam from "aws-cdk-lib/aws-iam";
import * as logs from "aws-cdk-lib/aws-logs";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import * as s3 from "aws-cdk-lib/aws-s3";
import {
    IAM_ROLE_BUNDLE_SCHEMA_VERSION,
    addLateRoles,
    captureIamRoleBundle,
    recordPassedRole,
    serializeIamRoleBundle,
    writeIamRoleBundle,
} from "../../lib/helper/iamRoleBundle";
import { newTestApp } from "../support/testApp";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";

const configFor = (on: boolean, generateReportOnly: boolean, precreatedRoles = {}): any => ({
    app: { iamRoleConfig: { useCustomVamsStackRoles: on } },
    iamRoleCustomizationJSON: { vamsStacks: { generateReportOnly, precreatedRoles } },
});

function buildApp(generateReportOnly: boolean, precreatedRoles: Record<string, string> = {}) {
    const app = newTestApp();
    iam.Role.customizeRoles(app, {
        preventSynthesis: !generateReportOnly,
        usePrecreatedRoles: precreatedRoles,
    });
    const stack = new cdk.Stack(app, "S", {
        env: { account: "111111111111", region: "us-east-1" },
    });
    const named = new dynamodb.Table(stack, "Named", {
        tableName: "named-table",
        partitionKey: { name: "id", type: dynamodb.AttributeType.STRING },
    });
    const generated = new dynamodb.Table(stack, "Generated", {
        partitionKey: { name: "id", type: dynamodb.AttributeType.STRING },
    });
    const bucket = new s3.Bucket(stack, "Bucket", { bucketName: "named-bucket" });
    const passed = new iam.Role(stack, "Passed", {
        assumedBy: new iam.ServicePrincipal("states.amazonaws.com"),
    });
    const worker = new iam.Role(stack, "Worker", {
        assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
    });
    named.grantReadData(worker);
    generated.grantReadData(worker);
    bucket.grantRead(worker);
    worker.addToPolicy(
        new iam.PolicyStatement({
            actions: ["iam:PassRole"],
            resources: [passed.roleArn],
            conditions: { StringEquals: { "iam:PassedToService": "states.amazonaws.com" } },
        })
    );
    recordPassedRole(worker, passed);
    return app;
}

const bundleOf = (generateReportOnly: boolean, precreatedRoles = {}) =>
    captureIamRoleBundle(
        buildApp(generateReportOnly, precreatedRoles),
        configFor(true, generateReportOnly, precreatedRoles)
    )!;

describe("IAM role bundle builder", () => {
    test("off: nothing is built", () => {
        expect(captureIamRoleBundle(buildApp(true), configFor(false, true))).toBeUndefined();
        expect(captureIamRoleBundle(newTestApp(), { app: {} } as any)).toBeUndefined();
    });

    test("discovery: golden bundle", () => {
        const bundle = bundleOf(true);
        expect(bundle.schemaVersion).toBe(IAM_ROLE_BUNDLE_SCHEMA_VERSION);
        expect(bundle.mode).toBe("discovery");
        expect(bundle.status).toBe("complete");
        expect(bundle.partition).toBe("aws");
        expect(bundle.roles.filter((r) => r.status !== "service-linked")).toEqual([
            { path: "S/Passed", status: "to-create", mappedName: null },
            { path: "S/Worker", status: "to-create", mappedName: null },
        ]);
        expect(bundle.passedRoles).toEqual([
            {
                passedBy: "S/Worker",
                passedRolePath: "S/Passed",
                statementIndex: 5,
                mappedName: null,
            },
        ]);
        const worker = bundle.statements.filter((s) => s.rolePath === "S/Worker");
        // A table with a literal name resolves to its ARN, with and without the index suffix.
        const namedStatement = worker.find((s) =>
            s.resolved.some((r) =>
                r.resources.includes("arn:aws:dynamodb:us-east-1:111111111111:table/named-table")
            )
        )!;
        expect(namedStatement.resolved[0].resources).toEqual([
            "arn:aws:dynamodb:us-east-1:111111111111:table/named-table",
        ]);
        expect(namedStatement.unresolved).toEqual([
            { kind: "dynamodb-index-no-value", ref: "S/Named/Resource" },
        ]);
        // A table with a generated name is listed, with the table path and never a bare token.
        const generatedStatement = worker.find((s) =>
            s.unresolved.some(
                (u) => u.ref === "S/Generated/Resource" && u.kind === "generated-physical-name"
            )
        )!;
        // D2: no evaluable resource, and the effect and actions are still on the statement.
        expect(generatedStatement.resolved).toEqual([
            expect.objectContaining({ effect: "Allow", resources: [] }),
        ]);
        expect(generatedStatement.resolved[0].actions.length).toBeGreaterThan(0);
        // The bucket has a literal name.
        expect(
            worker.some((s) =>
                s.resolved.some((r) => r.resources.includes("arn:aws:s3:::named-bucket/*"))
            )
        ).toBe(true);
        // The PassRole statement keeps its condition.
        const pass = worker.find((s) => s.index === 5)!;
        expect(pass.resolved[0].actions).toEqual(["iam:PassRole"]);
        expect(pass.resolved[0].conditions).toEqual({
            StringEquals: { "iam:PassedToService": "states.amazonaws.com" },
        });
        // D4: the ARN with no role name is not a resolved resource.
        expect(pass.resolved[0].resources).toEqual([]);
        expect(pass.unresolved).toContainEqual({
            kind: "role-name-not-mapped",
            ref: "arn:aws:iam::111111111111:role",
        });
        const text = serializeIamRoleBundle(bundle);
        expect(text).not.toMatch(/Token\[/);
        expect(text).not.toContain("[object Object]");
    });

    test("mapped: the passed role carries its mapped name", () => {
        const mapping = { "S/Passed": "pc-passed", "S/Worker": "pc-worker" };
        const bundle = bundleOf(false, mapping);
        expect(bundle.mode).toBe("mapped");
        expect(bundle.roles.filter((r) => r.status !== "service-linked")).toEqual([
            { path: "S/Passed", status: "mapped", mappedName: "pc-passed" },
            { path: "S/Worker", status: "mapped", mappedName: "pc-worker" },
        ]);
        expect(bundle.passedRoles).toEqual([
            {
                passedBy: "S/Worker",
                passedRolePath: "S/Passed",
                statementIndex: 5,
                mappedName: "pc-passed",
            },
        ]);
        const pass = bundle.statements.find((s) => s.rolePath === "S/Worker" && s.index === 5)!;
        expect(pass.resolved[0].resources).toEqual(["arn:aws:iam::111111111111:role/pc-passed"]);
    });

    test("mapped: an unregistered passed role is named from its mapped name", () => {
        const app = newTestApp();
        iam.Role.customizeRoles(app, {
            preventSynthesis: true,
            usePrecreatedRoles: { "S/A": "pc-a", "S/B": "pc-b" },
        });
        const stack = new cdk.Stack(app, "S", {
            env: { account: "111111111111", region: "us-east-1" },
        });
        const a = new iam.Role(stack, "A", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        });
        const b = new iam.Role(stack, "B", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        });
        a.addToPolicy(
            new iam.PolicyStatement({ actions: ["iam:PassRole"], resources: [b.roleArn] })
        );
        const bundle = captureIamRoleBundle(
            app,
            configFor(true, false, { "S/A": "pc-a", "S/B": "pc-b" })
        )!;
        expect(bundle.passedRoles).toEqual([
            { passedBy: "S/A", passedRolePath: "S/B", statementIndex: 0, mappedName: "pc-b" },
        ]);
    });

    test("discovery: an unregistered passed role is listed without a path", () => {
        const app = newTestApp();
        iam.Role.customizeRoles(app, { preventSynthesis: false, usePrecreatedRoles: {} });
        const stack = new cdk.Stack(app, "S", {
            env: { account: "111111111111", region: "us-east-1" },
        });
        const a = new iam.Role(stack, "A", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        });
        const b = new iam.Role(stack, "B", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        });
        a.addToPolicy(
            new iam.PolicyStatement({ actions: ["iam:PassRole"], resources: [b.roleArn] })
        );
        const bundle = captureIamRoleBundle(app, configFor(true, true))!;
        expect(bundle.passedRoles).toEqual([
            { passedBy: "S/A", passedRolePath: null, statementIndex: 0, mappedName: null },
        ]);
        expect(
            bundle.statements.find((s) => s.rolePath === "S/A")!.unresolved.map((u) => u.kind)
        ).toEqual(["passed-role-unidentified", "role-name-not-mapped"]);
    });

    test("the bytes are identical for the same input, and keys are sorted", () => {
        const a = serializeIamRoleBundle(bundleOf(true));
        const b = serializeIamRoleBundle(bundleOf(true));
        expect(a).toBe(b);
        const keys = Object.keys(JSON.parse(a));
        expect(keys).toEqual([...keys].sort());
    });

    test("D3: condition values are evaluated or listed, never emitted as intrinsics", () => {
        const app = newTestApp();
        iam.Role.customizeRoles(app, { preventSynthesis: false, usePrecreatedRoles: {} });
        const stack = new cdk.Stack(app, "S", {
            env: { account: "111111111111", region: "us-east-1" },
        });
        const named = new s3.Bucket(stack, "Named", { bucketName: "named-bucket" });
        const generated = new s3.Bucket(stack, "Generated");
        const role = new iam.Role(stack, "R", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        });
        role.addToPolicy(
            new iam.PolicyStatement({
                actions: ["s3:GetObject"],
                resources: ["*"],
                conditions: {
                    StringEquals: {
                        "s3:ResourceAccount": "111111111111",
                        "s3:x-amz-named": named.bucketName,
                        "s3:x-amz-generated": generated.bucketName,
                    },
                    StringLike: { "s3:prefix": [cdk.Fn.join("-", ["a", generated.bucketName])] },
                },
            })
        );
        const bundle = captureIamRoleBundle(app, configFor(true, true))!;
        const statement = bundle.statements.find((x) => x.rolePath === "S/R")!;
        const conditions = statement.resolved[0].conditions as any;
        expect(conditions.StringEquals["s3:ResourceAccount"]).toBe("111111111111");
        expect(conditions.StringEquals["s3:x-amz-named"]).toBe("named-bucket");
        expect(conditions.StringEquals["s3:x-amz-generated"]).toBe(
            "<generated-physical-name:S/Generated/Resource>"
        );
        expect(conditions.StringLike["s3:prefix"]).toEqual([
            "a-<generated-physical-name:S/Generated/Resource>",
        ]);
        expect(statement.unresolved.map((u) => `${u.kind} ${u.ref}`)).toEqual([
            "condition-value StringEquals/s3:x-amz-generated",
            "condition-value StringLike/s3:prefix",
        ]);
        expect(JSON.stringify(conditions)).not.toMatch(/"(Ref|Fn::[A-Za-z]+)"/);
    });

    test("D5: log groups, event buses and secrets are evaluated or listed with a kind", () => {
        const app = newTestApp();
        iam.Role.customizeRoles(app, { preventSynthesis: false, usePrecreatedRoles: {} });
        const stack = new cdk.Stack(app, "S", {
            env: { account: "111111111111", region: "us-east-1" },
        });
        const role = new iam.Role(stack, "R", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        });
        const named = new logs.LogGroup(stack, "Named", { logGroupName: "/vams/named" });
        const generated = new logs.LogGroup(stack, "Generated");
        const bus = new events.EventBus(stack, "Bus", { eventBusName: "vams-bus" });
        const secret = new secretsmanager.Secret(stack, "Secret");
        named.grantWrite(role);
        generated.grantWrite(role);
        bus.grantPutEventsTo(role);
        secret.grantRead(role);
        const bundle = captureIamRoleBundle(app, configFor(true, true))!;
        const statements = bundle.statements.filter((x) => x.rolePath === "S/R");
        const resources = statements.flatMap((x) => x.resolved.flatMap((r) => r.resources));
        expect(resources).toContain("arn:aws:logs:us-east-1:111111111111:log-group:/vams/named:*");
        expect(resources).toContain("arn:aws:events:us-east-1:111111111111:event-bus/vams-bus");
        const kinds = statements.flatMap((x) => x.unresolved.map((u) => `${u.kind} ${u.ref}`));
        expect(kinds).toContain("generated-physical-name S/Generated/Resource");
        expect(kinds).toContain("generated-arn-suffix S/Secret/Resource");
        expect(JSON.stringify(bundle)).not.toContain("unsupported-resource-type");
    });

    test("D6: the CDK private fields the builder reads are still there", () => {
        const app = buildApp(true);
        const synthesizer: any = app.node.tryFindChild("PolicySynthesizer");
        expect(synthesizer).toBeDefined();
        expect(typeof synthesizer.roleReport).toBe("object");
        expect(typeof synthesizer.managedPolicyReport).toBe("object");
        const entry = synthesizer.roleReport["S/Worker"];
        expect(Array.isArray(entry.policyStatements)).toBe(true);
        expect(typeof entry.roleName).toBe("string");
        expect("missing" in entry).toBe(true);
    });

    test("D1: statements and roles CDK adds during synthesis are merged and checked", () => {
        const app = buildApp(true);
        const bundle = captureIamRoleBundle(app, configFor(true, true))!;
        const before = bundle.statements.filter((x) => x.rolePath === "S/Worker").length;
        // What an aspect does during synthesis: one more statement on a known role, and a new role.
        const synthesizer: any = app.node.tryFindChild("PolicySynthesizer");
        synthesizer.roleReport["S/Worker"].policyStatements.push({
            Action: ["ec2:CreateNetworkInterface"],
            Condition: { Null: { "lambda:SourceFunctionArn": false } },
            Effect: "Deny",
            Resource: "*",
        });
        synthesizer.roleReport["S/Late"] = {
            roleName: "missing role",
            missing: true,
            managedPolicies: [],
            policyStatements: [
                { Action: "s3:GetObject", Effect: "Allow", Resource: "arn:(PARTITION):s3:::b/*" },
            ],
        };
        const merged = addLateRoles(bundle, app);
        const worker = merged.statements.filter((x) => x.rolePath === "S/Worker");
        expect(worker).toHaveLength(before + 1);
        expect(worker[before].resolved).toEqual([
            {
                actions: ["ec2:CreateNetworkInterface"],
                conditions: { Null: { "lambda:SourceFunctionArn": false } },
                effect: "Deny",
                resources: ["*"],
            },
        ]);
        expect(merged.roles.map((r) => r.path)).toContain("S/Late");
        expect(
            merged.statements.find((x) => x.rolePath === "S/Late")!.resolved[0].resources
        ).toEqual(["arn:aws:s3:::b/*"]);
        expect(merged.status).toBe("complete");
    });

    test("D1: the bundle is partial when it cannot be sure", () => {
        const app = buildApp(true);
        const bundle = captureIamRoleBundle(app, configFor(true, true))!;
        const synthesizer: any = app.node.tryFindChild("PolicySynthesizer");
        // A role the bundle holds that the report no longer has, and a report that lost a statement.
        delete synthesizer.roleReport["S/Passed"];
        synthesizer.roleReport["S/Worker"].policyStatements.pop();
        const merged = addLateRoles(bundle, app);
        expect(merged.status).toBe("partial");
        expect(merged.partialReasons.join("\n")).toContain("S/Passed");
        expect(merged.partialReasons.join("\n")).toContain("S/Worker");
    });

    test("schema v1 is pinned", () => {
        const bundle = JSON.parse(serializeIamRoleBundle(bundleOf(true)));
        expect(Object.keys(bundle)).toEqual([
            "cdkLibVersion",
            "mode",
            "partialReasons",
            "partition",
            "passedRoles",
            "reportFile",
            "roles",
            "schemaVersion",
            "statements",
            "status",
            "vamsVersion",
        ]);
        expect(bundle.schemaVersion).toBe(1);
        expect(bundle.reportFile).toBe("iam-policy-report.json");
        expect(Object.keys(bundle.roles[0])).toEqual(["mappedName", "path", "status"]);
        expect(Object.keys(bundle.passedRoles[0])).toEqual([
            "mappedName",
            "passedBy",
            "passedRolePath",
            "statementIndex",
        ]);
        expect(Object.keys(bundle.statements[0])).toEqual([
            "index",
            "resolved",
            "rolePath",
            "unresolved",
        ]);
    });

    test("a builder failure never throws: the bundle is partial with a reason", () => {
        const app = buildApp(true);
        // Remove what the builder reads, so the capture finds a report with no role data.
        const synthesizer: any = app.node.tryFindChild("PolicySynthesizer");
        synthesizer.roleReport = undefined;
        const bundle = captureIamRoleBundle(app, configFor(true, true))!;
        expect(bundle.status).toBe("partial");
        expect(bundle.partialReasons.length).toBeGreaterThan(0);
        expect(bundle.roles.filter((r) => r.status !== "service-linked")).toEqual([]);
    });

    test("writing the bundle adds one file and leaves the report alone", () => {
        const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vams-bundle-"));
        try {
            writeIamRoleBundle({ directory: dir } as any, bundleOf(true));
            expect(fs.readdirSync(dir)).toEqual(["vams-iam-role-bundle.json"]);
            writeIamRoleBundle({ directory: dir } as any, undefined);
            expect(fs.readdirSync(dir)).toEqual(["vams-iam-role-bundle.json"]);
            // An unwritable assembly never throws.
            const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
            expect(() =>
                writeIamRoleBundle({ directory: path.join(dir, "missing") } as any, bundleOf(true))
            ).not.toThrow();
            expect(warn).toHaveBeenCalled();
            warn.mockRestore();
        } finally {
            fs.rmSync(dir, { recursive: true, force: true });
        }
    });
});
