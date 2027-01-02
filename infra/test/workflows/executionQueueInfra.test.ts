/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The workflow execution queue (app.workflows.executionQueue): its getConfig() rules and what a synth holds with
 * the switch on and off, in each partition template.
 *
 * Off: the queue table only (kept so an off-on cycle reuses it), with no grant, no published name, no promoter,
 * no rules and no queue environment variable on any function. On: one table keyed
 * lane + sortKey with TTL on expiresAt, one promoter, a status-change rule and a one-minute schedule, and the
 * queue settings on the functions that launch, abort and end runs. The shipped commercial template turns it on;
 * the GovCloud and EU Sovereign templates leave it off.
 */

import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";
import { RESOURCE_PARAM_KEYS } from "../../common/resourceParamKeys";
import { ALL_TEMPLATES, SynthResult, synthTemplate } from "../support/templateSynth";

jest.setTimeout(900_000);

const queueBlock =
    (enabled: boolean, extra: Record<string, unknown> = {}) =>
    (c: any) => {
        c.app.workflows = { executionQueue: { enabled, ...extra } };
    };

describe("app.workflows.executionQueue in getConfig()", () => {
    const resolve = (block: unknown) => {
        const config: any = {
            app: { workflows: block === undefined ? undefined : { executionQueue: block } },
        };
        Config.resolveExecutionQueueConfig(config);
        return config.app.workflows.executionQueue;
    };

    test("an absent block is disabled with the defaults", () => {
        expect(resolve(undefined)).toEqual({ ...Config.EXECUTION_QUEUE_DEFAULTS });
        expect(resolve({}).enabled).toBe(false);
    });

    test("set keys win and unset keys keep the defaults", () => {
        expect(resolve({ enabled: true, maxInFlight: 0 })).toEqual({
            ...Config.EXECUTION_QUEUE_DEFAULTS,
            enabled: true,
            maxInFlight: 0,
        });
    });

    test.each([
        [{ enabled: "yes" }, /enabled must be true or false/],
        [{ maxInFlight: -1 }, /maxInFlight must be a whole number of 0 or more/],
        [{ systemMaxInFlight: 1.5 }, /systemMaxInFlight must be a whole number of 0 or more/],
        [{ maxQueued: 0 }, /maxQueued must be a whole number of 1 or more/],
        [{ maxQueueWaitHours: 0 }, /maxQueueWaitHours must be a whole number of 1 or more/],
        [{ maxQueueWaitHours: 169 }, /maxQueueWaitHours must be 168 or less/],
        [{ fairness: "random" }, /fairness must be one of/],
        [{ cap: 5 }, /executionQueue\.cap is not a setting/],
    ])("%j is refused", (block, message) => {
        expect(() => resolve(block)).toThrow(message);
    });

    test("the shipped templates carry the agreed switch", () => {
        expect((commercialTemplate as any).app.workflows.executionQueue.enabled).toBe(true);
        expect((govcloudTemplate as any).app.workflows.executionQueue.enabled).toBe(false);
        expect((eusovereignTemplate as any).app.workflows.executionQueue.enabled).toBe(false);
    });
});

const queueTables = (s: SynthResult) =>
    s.where(
        "AWS::DynamoDB::Table",
        (r) =>
            ((r.properties.KeySchema ?? []) as any[]).map((k) => k.AttributeName).join(",") ===
            "lane,sortKey"
    );
const promoters = (s: SynthResult) =>
    s.where("AWS::Lambda::Function", (r) =>
        SynthResult.flatten(r.properties.Handler).includes("executionQueuePromoter")
    );
const queueEnvOn = (s: SynthResult) =>
    s
        .ofType("AWS::Lambda::Function")
        .filter((r) =>
            JSON.stringify(r.properties.Environment ?? {}).includes("EXECUTION_QUEUE_ENABLED")
        )
        .map((r) => r.logicalId);

describe("queue off", () => {
    test.each(ALL_TEMPLATES)("%s: only the abort path of the queue deploys", (name) => {
        const s = synthTemplate(name, { mutate: queueBlock(false), mutateKey: "queue-off" });
        // The table stays (retained on removal, so following the switch would orphan a copy per off-on
        // cycle) and its SSM name is published, so a run still QUEUED when the queue was turned off can be
        // aborted: the execution service keeps its grant. Nothing else names the table, nothing promotes and
        // no function gets the queue settings, so no code takes a queue path.
        expect(queueTables(s)).toHaveLength(1);
        const naming = s
            .ofType("AWS::IAM::Policy")
            .filter((p) =>
                JSON.stringify(p.properties.PolicyDocument).includes(
                    "WorkflowExecutionQueueStorageTable"
                )
            );
        expect(naming.map((p) => p.logicalId)).toHaveLength(1);
        expect(naming[0].logicalId).toMatch(/^executionService.*ExecutionQueuePolicy/);
        const actions = naming[0].properties.PolicyDocument.Statement.flatMap((st: any) =>
            [].concat(st.Action)
        );
        expect(new Set(actions)).toEqual(
            new Set([
                "dynamodb:GetItem",
                "dynamodb:DeleteItem",
                "dynamodb:UpdateItem",
                "dynamodb:Query",
            ])
        );
        expect(promoters(s)).toHaveLength(0);
        expect(queueEnvOn(s)).toEqual([]);
        expect(s.grep("EXECUTION_QUEUE_PROMOTER_FUNCTION_NAME")).toEqual([]);
        expect(s.grep(RESOURCE_PARAM_KEYS.dynamoTables.workflowExecutionQueueStorage)).not.toEqual(
            []
        );
        expect(
            s.grep(/ExecutionQueue(StatusChangeRule|TickRule|Promoter)|executionQueuePromoter/)
        ).toEqual([]);
    });
});

describe("queue on", () => {
    test.each(ALL_TEMPLATES)("%s: table, promoter, two rules and the settings", (name) => {
        const s = synthTemplate(name, {
            mutate: queueBlock(true, { maxInFlight: 7 }),
            mutateKey: "queue-on-7",
        });
        const tables = queueTables(s);
        expect(tables).toHaveLength(1);
        expect(tables[0].properties.TimeToLiveSpecification).toEqual({
            AttributeName: "expiresAt",
            Enabled: true,
        });
        expect(tables[0].properties.KeySchema).toEqual([
            { AttributeName: "lane", KeyType: "HASH" },
            { AttributeName: "sortKey", KeyType: "RANGE" },
        ]);
        expect(promoters(s)).toHaveLength(1);
        const rules = s.ofType("AWS::Events::Rule");
        const schedule = rules.filter((r) => r.properties.ScheduleExpression === "rate(1 minute)");
        expect(schedule.length).toBeGreaterThanOrEqual(1);
        const queueEnv = queueEnvOn(s);
        for (const role of [
            "executeWorkflow",
            "executionService",
            "executionDetails",
            "processWorkflowExecutionOutput",
            "handleExecutionError",
            "executionQueuePromoter",
        ]) {
            expect(queueEnv.some((id) => id.startsWith(role))).toBe(true);
        }
        const executeEnv = s
            .ofType("AWS::Lambda::Function")
            .find((r) => r.logicalId.startsWith("executeWorkflow"))!.properties.Environment;
        expect(executeEnv.Variables.EXECUTION_QUEUE_MAX_IN_FLIGHT).toBe("7");
    });

    test("the queue table ARN is the only resource of the queue statements, with no index ARN", () => {
        const s = synthTemplate("commercial", {
            mutate: queueBlock(true),
            mutateKey: "queue-on-default",
        });
        const policies = s
            .ofType("AWS::IAM::Policy")
            .filter((r) => r.logicalId.includes("ExecutionQueuePolicy"));
        expect(policies.length).toBe(6);
        for (const policy of policies) {
            for (const statement of policy.properties.PolicyDocument.Statement) {
                const text = JSON.stringify(statement.Resource);
                if ([].concat(statement.Action).includes("lambda:InvokeFunction" as never)) {
                    // The promoter wake: the promoter's own ARN, nothing else.
                    expect([].concat(statement.Action)).toEqual(["lambda:InvokeFunction"]);
                    expect(text).toContain("executionQueuePromoter");
                    expect(text).not.toContain("*");
                    continue;
                }
                expect(text).toContain("WorkflowExecutionQueueStorageTable");
                expect(text).not.toContain("/index/");
            }
        }
    });

    test("every function that frees a slot can wake the promoter, and no other", () => {
        const s = synthTemplate("commercial", {
            mutate: queueBlock(true),
            mutateKey: "queue-on-default",
        });
        const named = s
            .ofType("AWS::Lambda::Function")
            .filter((r) =>
                JSON.stringify(r.properties.Environment ?? {}).includes(
                    "EXECUTION_QUEUE_PROMOTER_FUNCTION_NAME"
                )
            )
            .map((r) => r.logicalId.replace(/[0-9A-F]{8}$/, ""))
            .sort();
        expect(named).toEqual(
            [
                "executionDetails",
                "executionService",
                "handleExecutionError",
                "processWorkflowExecutionOutput",
            ].sort()
        );
        const invokers = s
            .ofType("AWS::IAM::Policy")
            .filter((r) =>
                (r.properties.PolicyDocument.Statement as any[]).some(
                    (st) =>
                        [].concat(st.Action).includes("lambda:InvokeFunction" as never) &&
                        JSON.stringify(st.Resource).includes("executionQueuePromoter")
                )
            );
        expect(invokers.every((r) => r.logicalId.includes("ExecutionQueuePolicy"))).toBe(true);
        expect(invokers).toHaveLength(4);
    });
});

describe("queue on, with CDK Nag", () => {
    const hardened = (c: any) => {
        queueBlock(true)(c);
        c.app.useKmsCmkEncryption.enabled = true;
        c.app.useGlobalVpc.enabled = true;
        c.app.useGlobalVpc.useForAllLambdas = true;
    };
    test.each([
        ["commercial", "queue-nag-commercial", queueBlock(true)],
        ["commercial", "queue-nag-hardened", hardened],
        ["govcloud", "queue-nag-govcloud", queueBlock(true)],
        ["eusovereign", "queue-nag-eusovereign", queueBlock(true)],
    ] as const)("%s (%s): no Nag error on a queue resource", (template, key, mutate) => {
        const synth = synthTemplate(template, { mutate, mutateKey: key, nag: true });
        // The restricted templates carry a Cognito finding of their own (AwsSolutions-COG8, in AuthBuilder),
        // unrelated to the queue, so only the commercial cells are held to no error at all.
        const errors = synth.errors
            .filter(
                (e) =>
                    template === "commercial" ||
                    /ExecutionQueue|executionQueuePromoter/.test(e.path)
            )
            .map((e) => `${e.path}: ${e.message}`.slice(0, 160));
        expect(errors).toEqual([]);
    });
});
