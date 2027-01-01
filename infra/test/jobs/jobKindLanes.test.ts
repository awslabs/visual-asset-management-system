/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { NestedStack, Stack } from "aws-cdk-lib";
import { newTestApp } from "../support/testApp";
import { Template } from "aws-cdk-lib/assertions";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import {
    CORE_JOB_KIND_DEPLOYMENTS,
    JobKindDeployment,
    JobKindResources,
    applyJobKindDeployments,
    grantInvokeJobKindFunction,
    mergeJobKindDeployments,
} from "../../common/jobKinds";
import { ADDON_JOB_KIND_DEPLOYMENTS } from "../../common/addonJobKinds";
import { CUSTOM_JOB_KIND_DEPLOYMENTS } from "../../common/customJobKinds";

/**
 * The deploy-side lanes of the job kinds (core, add-on, custom), merged like the other lanes:
 * in that order, fail closed on a malformed id, an id outside its lane or a repeated id.
 */
const entry = (kindId: string): JobKindDeployment => ({ kindId, grant: () => undefined });

describe("job kind deployment lanes", () => {
    test("the shipped lanes merge (their content is not pinned, so the first kind does not break this)", () => {
        const merged = mergeJobKindDeployments(
            CORE_JOB_KIND_DEPLOYMENTS,
            ADDON_JOB_KIND_DEPLOYMENTS,
            CUSTOM_JOB_KIND_DEPLOYMENTS
        );
        expect(merged.length).toBe(
            CORE_JOB_KIND_DEPLOYMENTS.length +
                ADDON_JOB_KIND_DEPLOYMENTS.length +
                CUSTOM_JOB_KIND_DEPLOYMENTS.length
        );
    });

    test("merges in the order core, add-on, custom", () => {
        const merged = mergeJobKindDeployments(
            [entry("core.A")],
            [entry("addon.B")],
            [entry("custom.C")]
        );
        expect(merged.map((e) => e.kindId)).toEqual(["core.A", "addon.B", "custom.C"]);
    });

    test("fails closed on a repeated id", () => {
        expect(() => mergeJobKindDeployments([entry("core.A"), entry("core.A")], [], [])).toThrow(
            /twice/
        );
    });

    test("fails closed on a kind outside its lane", () => {
        expect(() => mergeJobKindDeployments([], [], [entry("core.A")])).toThrow(/custom lane/);
        expect(() => mergeJobKindDeployments([entry("addon.A")], [], [])).toThrow(/core lane/);
    });

    test.each(["Test", "core", "core..A", "other.A", "core.a b", "x".repeat(70)])(
        "fails closed on the malformed id %s",
        (id) => {
            expect(() => mergeJobKindDeployments([entry(id)], [], [])).toThrow();
        }
    );

    test("the grant of each entry is the entry's own callback", () => {
        const calls: string[] = [];
        const merged = mergeJobKindDeployments(
            [{ kindId: "core.A", grant: () => calls.push("core.A") }],
            [{ kindId: "addon.B", grant: () => calls.push("addon.B") }],
            []
        );
        merged.forEach((e) => e.grant({} as any, {} as any));
        expect(calls).toEqual(["core.A", "addon.B"]);
    });
});

/** A root stack with the jobs service in one nested stack and a feature's function in another. */
function twoStacks() {
    const app = newTestApp();
    const root = new Stack(app, "Root", { env: { account: "123456789012", region: "us-east-1" } });
    const jobsStack = new NestedStack(root, "Jobs");
    const featureStack = new NestedStack(root, "Feature");
    const otherStack = new NestedStack(root, "Other");
    const code = lambda.Code.fromInline("def lambda_handler(event, context):\n    return {}\n");
    const jobsService = new lambda.Function(jobsStack, "jobsService", {
        runtime: lambda.Runtime.PYTHON_3_12,
        handler: "index.lambda_handler",
        code,
    });
    const featureFunction = new lambda.Function(featureStack, "featureService", {
        runtime: lambda.Runtime.PYTHON_3_12,
        handler: "index.lambda_handler",
        code,
    });
    const otherTable = new dynamodb.Table(otherStack, "OtherTable", {
        partitionKey: { name: "id", type: dynamodb.AttributeType.STRING },
    });
    return {
        app,
        root,
        jobsStack,
        featureStack,
        otherStack,
        jobsService,
        featureFunction,
        otherTable,
    };
}

/** The logical ids the root template's nested stack resource of `nested` depends on. */
function dependsOnOf(root: Stack, nested: NestedStack): string[] {
    const resources = Template.fromStack(root).toJSON().Resources as Record<string, any>;
    const own = root.resolve((nested.nestedStackResource as any).logicalId);
    return ([] as string[]).concat(resources[own]?.DependsOn ?? []);
}

const logicalIdOf = (root: Stack, nested: NestedStack): string =>
    root.resolve((nested.nestedStackResource as any).logicalId);

const context = (resources: JobKindResources) => ({
    config: {} as any,
    storageResources: {} as any,
    resources,
});

describe("job kind resources from other stacks", () => {
    test("an entry grants invoke on a function published by another stack, and the jobs stack depends on it", () => {
        const t = twoStacks();
        const resources = new JobKindResources();
        resources.addFunction("featureService", t.featureFunction);
        resources.addTable("otherTable", t.otherTable);
        const entry: JobKindDeployment = {
            kindId: "core.Feature",
            grant: (fn, ctx) =>
                grantInvokeJobKindFunction(
                    fn,
                    ctx.resources.function("featureService"),
                    "FEATURE_FUNCTION_NAME"
                ),
        };
        const added = applyJobKindDeployments(t.jobsService, context(resources), [entry]);
        // Explicit dependency on the stack the kind read from, and only on that one (Rule 9).
        expect(added).toEqual([t.featureStack]);
        expect(dependsOnOf(t.root, t.jobsStack)).toContain(logicalIdOf(t.root, t.featureStack));
        expect(dependsOnOf(t.root, t.jobsStack)).not.toContain(logicalIdOf(t.root, t.otherStack));
        const template = Template.fromStack(t.jobsStack);
        const policies = Object.values(template.findResources("AWS::IAM::Policy")) as any[];
        const statements = policies.flatMap((p) => p.Properties.PolicyDocument.Statement);
        const invoke = statements.filter((st: any) => st.Action === "lambda:InvokeFunction");
        expect(invoke).toHaveLength(1);
        // One resource: the unqualified ARN, no ":*" for versions or aliases.
        expect(Array.isArray(invoke[0].Resource)).toBe(false);
        expect(JSON.stringify(invoke[0].Resource)).not.toContain(":*");
        const env = Object.values(template.findResources("AWS::Lambda::Function"))[0] as any;
        expect(env.Properties.Environment.Variables.FEATURE_FUNCTION_NAME).toBeDefined();
    });

    test("a kind that needs an unpublished resource fails synth, naming what is published", () => {
        const t = twoStacks();
        const resources = new JobKindResources();
        resources.addFunction("featureService", t.featureFunction);
        const entry: JobKindDeployment = {
            kindId: "core.Feature",
            grant: (fn, ctx) => {
                ctx.resources.function("missingService");
            },
        };
        expect(() => applyJobKindDeployments(t.jobsService, context(resources), [entry])).toThrow(
            /missingService is not published \(published: featureService\)/
        );
    });

    test("an optional resource that is not published grants nothing and adds no dependency", () => {
        const t = twoStacks();
        const resources = new JobKindResources();
        const entry: JobKindDeployment = {
            kindId: "addon.Feature",
            grant: (fn, ctx) => {
                const target = ctx.resources.optionalFunction("addonFeatureService");
                if (target) grantInvokeJobKindFunction(fn, target, "X");
            },
        };
        expect(applyJobKindDeployments(t.jobsService, context(resources), [entry])).toEqual([]);
        expect(dependsOnOf(t.root, t.jobsStack)).toEqual([]);
    });

    test("a key is published once and has one type", () => {
        const t = twoStacks();
        const resources = new JobKindResources();
        resources.addFunction("featureService", t.featureFunction);
        expect(() => resources.addFunction("featureService", t.featureFunction)).toThrow(/twice/);
        expect(() => resources.table("featureService")).toThrow(/is a function, not a table/);
        expect(() => resources.addTable("not a key", t.otherTable)).toThrow(/plain name/);
        expect(resources.keys()).toEqual(["featureService"]);
    });

    test("a published resource no entry reads adds no dependency", () => {
        const t = twoStacks();
        const resources = new JobKindResources();
        resources.addFunction("featureService", t.featureFunction);
        expect(applyJobKindDeployments(t.jobsService, context(resources), [])).toEqual([]);
        expect(dependsOnOf(t.root, t.jobsStack)).toEqual([]);
    });
});
