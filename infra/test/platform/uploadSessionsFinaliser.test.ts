/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The upload session finaliser (#1528, #2927) in the synthesized templates: its queue mapping (batch,
 * partial-batch failure reporting, maxConcurrency), no reserved concurrency, its role, the scoped event
 * publish, the copy engine's session grants, and that nothing exists with `app.uploadSessions.enabled: false`.
 */

import {
    Resource,
    SynthResult,
    TemplateName,
    actionsOf,
    statementsOf,
    synthTemplate,
} from "../support/templateSynth";
import {
    UPLOAD_SESSION_EVENT_DETAIL_TYPES,
    UPLOAD_SESSION_FINALISER_BATCH_SIZE,
} from "../../lib/lambdaBuilder/uploadSessionFunctions";
import * as Config from "../../config/config";

jest.setTimeout(900_000);

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];
const FINALISER_HANDLER = "handlers.assets.uploadSessionFinaliser.lambda_handler";
const SERVICE_HANDLER = "handlers.assets.uploadSessionService.lambda_handler";
const ENGINE_HANDLER = "handlers.assets.largeObjectCopy.lambda_handler";

const off = (c: any) => {
    c.app.uploadSessions.enabled = false;
};
const lowConcurrency = (c: any) => {
    c.app.uploadSessions.moveMaxConcurrency = 3;
};

function functionOf(synth: SynthResult, handler: string): Resource | undefined {
    return synth.ofType("AWS::Lambda::Function").find((r) => r.properties.Handler === handler);
}

const asList = (value: any): any[] =>
    Array.isArray(value) ? value : value === undefined ? [] : [value];

function mappingsOf(synth: SynthResult, fun: Resource) {
    return synth
        .ofType("AWS::Lambda::EventSourceMapping")
        .filter((m) => JSON.stringify(m.properties.FunctionName).includes(fun.logicalId));
}

describe.each(TEMPLATES)("upload session finaliser (%s)", (name) => {
    let synth: SynthResult;
    let finaliser: Resource;
    beforeAll(() => {
        synth = synthTemplate(name, { nag: true });
        finaliser = functionOf(synth, FINALISER_HANDLER)!;
    });

    test("it exists once with a role of its own, a 5 minute timeout and no reserved concurrency", () => {
        expect(finaliser).toBeDefined();
        const service = functionOf(synth, SERVICE_HANDLER)!;
        expect(finaliser.properties.Role["Fn::GetAtt"][0]).not.toBe(
            service.properties.Role["Fn::GetAtt"][0]
        );
        expect(finaliser.properties.Timeout).toBe(300);
        // Reserved concurrency would come out of the account's unreserved pool and block a deploy on a
        // low-limit account.
        expect(finaliser.properties.ReservedConcurrentExecutions).toBeUndefined();
    });

    test("it holds no delete or batch write on any table, and only Get, Query and Update on the session tables", () => {
        const statements = statementsOf(synth, finaliser);
        const actions = statements.flatMap((s) => actionsOf(s));
        expect(actions).not.toContain("dynamodb:DeleteItem");
        expect(actions).not.toContain("dynamodb:BatchWriteItem");
        const tableGrants = statements
            .map((s) => [...actionsOf(s)].sort())
            .filter(
                (list) =>
                    list.length > 0 &&
                    list.every((a: string) => /^dynamodb:(GetItem|Query|UpdateItem)$/.test(a))
            );
        const key = (list: string[]) => list.join(",");
        const counts: Record<string, number> = {};
        for (const list of tableGrants) counts[key(list)] = (counts[key(list)] ?? 0) + 1;
        // Heads: Query, UpdateItem. Files, assets: GetItem, Query, UpdateItem. Buckets: GetItem, Query. Database: GetItem.
        expect(counts["dynamodb:Query,dynamodb:UpdateItem"]).toBe(1);
        // The files and asset grants share actions, so synth merges them into one statement.
        expect(
            counts["dynamodb:GetItem,dynamodb:Query,dynamodb:UpdateItem"]
        ).toBeGreaterThanOrEqual(1);
        expect(counts["dynamodb:GetItem,dynamodb:Query"]).toBe(1);
        expect(counts["dynamodb:GetItem"]).toBeGreaterThanOrEqual(1);
    });

    test("its Amazon S3 grant names its actions: no read/write wildcard family, no object tagging", () => {
        const actions = statementsOf(synth, finaliser).flatMap((s) => actionsOf(s));
        const s3Actions = actions.filter((a: string) => a.startsWith("s3:"));
        expect(s3Actions).toEqual(
            expect.arrayContaining(["s3:GetObject", "s3:PutObject", "s3:DeleteObject"])
        );
        for (const wildcard of [
            "s3:GetObject*",
            "s3:PutObject*",
            "s3:DeleteObject*",
            "s3:Abort*",
            "s3:List*",
            "s3:GetBucket*",
            "s3:*",
        ]) {
            expect(s3Actions).not.toContain(wildcard);
        }
        expect(s3Actions).not.toContain("s3:PutObjectTagging");
    });

    test("the session service role holds named actions on the session tables", () => {
        const service = functionOf(synth, SERVICE_HANDLER)!;
        const lists = statementsOf(synth, service).map((s) => [...actionsOf(s)].sort().join(","));
        expect(lists).toContain("dynamodb:PutItem,dynamodb:Query,dynamodb:UpdateItem");
        expect(lists).toContain(
            "dynamodb:BatchWriteItem,dynamodb:DeleteItem,dynamodb:GetItem,dynamodb:PutItem,dynamodb:Query,dynamodb:UpdateItem"
        );
        // The asset and database tables are read by key only (synth merges their statements).
        expect(lists.filter((l) => l === "dynamodb:GetItem").length).toBeGreaterThanOrEqual(1);
    });

    test("the queue mapping batches 5, reports partial failures and caps concurrency", () => {
        const mappings = mappingsOf(synth, finaliser);
        expect(mappings).toHaveLength(1);
        const mapping = mappings[0].properties;
        expect(mapping.BatchSize).toBe(UPLOAD_SESSION_FINALISER_BATCH_SIZE);
        expect(mapping.FunctionResponseTypes).toEqual(["ReportBatchItemFailures"]);
        expect(mapping.ScalingConfig.MaximumConcurrency).toBe(
            Config.UPLOAD_SESSIONS_DEFAULTS.moveMaxConcurrency
        );
        if (name !== "commercial") {
            expect(mapping.Tags).toBeUndefined();
        }
    });

    test("the queue's visibility timeout is six times the consumer's timeout", () => {
        const queue = synth
            .ofType("AWS::SQS::Queue")
            .find((q) => q.logicalId.includes("UploadSessionFinaliserQueue"))!;
        expect(queue.properties.VisibilityTimeout).toBe(finaliser.properties.Timeout * 6);
    });

    test("it consumes and sends on the finaliser queue and may publish only the two session events", () => {
        const statements = statementsOf(synth, finaliser);
        const actions = statements.flatMap((s) => actionsOf(s));
        expect(actions).toEqual(
            expect.arrayContaining([
                "sqs:ReceiveMessage",
                "sqs:DeleteMessage",
                "sqs:SendMessage",
                "events:PutEvents",
                "states:StartExecution",
            ])
        );
        const publish = statements.filter((s) => asList(s.Action).includes("events:PutEvents"));
        expect(publish).toHaveLength(1);
        const conditions = publish[0].Condition;
        expect(conditions["ForAllValues:StringEquals"]["events:detail-type"]).toEqual(
            UPLOAD_SESSION_EVENT_DETAIL_TYPES
        );
        expect(JSON.stringify(conditions["ForAllValues:StringLike"]["events:source"])).toContain(
            ".uploadSession.*"
        );
    });

    test("it carries the bus, the queue and the limits in its environment", () => {
        const variables = finaliser.properties.Environment.Variables;
        expect(variables.UPLOAD_SESSIONS_FINALISER_QUEUE_URL).toBeDefined();
        expect(variables.ORCHESTRATION_BUS_NAME).toBeDefined();
        expect(variables.ORCHESTRATION_EVENT_SOURCE_PREFIX).toBeDefined();
        expect(variables.LARGE_OBJECT_COPY_STATE_MACHINE_ARN).toBeDefined();
        expect(variables.UPLOAD_SESSIONS_MOVE_MAX_CONCURRENCY).toBe(
            String(Config.UPLOAD_SESSIONS_DEFAULTS.moveMaxConcurrency)
        );
    });

    test("it may invoke the subscription email function and nothing else of Lambda", () => {
        const email = functionOf(synth, "handlers.sendEmail.sendEmail.lambda_handler")!;
        expect(email).toBeDefined();
        expect(finaliser.properties.Environment.Variables.SEND_EMAIL_FUNCTION_NAME).toBeDefined();
        const invokes = statementsOf(synth, finaliser).filter((s) =>
            asList(s.Action).includes("lambda:InvokeFunction")
        );
        expect(invokes).toHaveLength(1);
        expect(JSON.stringify(invokes[0].Resource)).toMatch(/sendEmail\w*Arn/);
        expect(invokes[0].Resource).not.toBe("*");
    });

    test("the service publishes the expiry event with the same scoped grant", () => {
        const service = functionOf(synth, SERVICE_HANDLER)!;
        expect(service.properties.Environment.Variables.ORCHESTRATION_BUS_NAME).toBeDefined();
        const publish = statementsOf(synth, service).filter((s) =>
            asList(s.Action).includes("events:PutEvents")
        );
        expect(publish).toHaveLength(1);
        expect(publish[0].Condition["ForAllValues:StringEquals"]["events:detail-type"]).toEqual(
            UPLOAD_SESSION_EVENT_DETAIL_TYPES
        );
    });

    test("the copy engine records a session file's outcome and asks the finaliser to settle", () => {
        const engine = functionOf(synth, ENGINE_HANDLER)!;
        expect(
            engine.properties.Environment.Variables.UPLOAD_SESSIONS_FINALISER_QUEUE_URL
        ).toBeDefined();
        const actions = statementsOf(synth, engine).flatMap((s) => actionsOf(s));
        expect(actions).toContain("sqs:SendMessage");
    });

    test("an errors alarm watches the finaliser", () => {
        const alarm = synth
            .ofType("AWS::CloudWatch::Alarm")
            .find((a) => a.logicalId.includes("UploadSessionFinaliserErrorsAlarm"));
        expect(alarm).toBeDefined();
        expect(alarm!.properties.MetricName).toBe("Errors");
    });

    test("cdk-nag reports nothing", () => {
        // AwsSolutions-COG8 on the Cognito user pool of the restricted templates is not this feature's.
        expect(synth.errors.filter((e) => !/AwsSolutions-COG8/.test(e.message))).toEqual([]);
    });
});

describe("upload session finaliser switches (commercial)", () => {
    test("nothing exists with app.uploadSessions.enabled false", () => {
        const synth = synthTemplate("commercial", { mutate: off, mutateKey: "sessionsOff" });
        expect(functionOf(synth, FINALISER_HANDLER)).toBeUndefined();
        const engine = functionOf(synth, ENGINE_HANDLER)!;
        expect(
            engine.properties.Environment.Variables.UPLOAD_SESSIONS_FINALISER_QUEUE_URL
        ).toBeUndefined();
    });

    test("moveMaxConcurrency sets the mapping's maximum concurrency and reserves nothing", () => {
        const synth = synthTemplate("commercial", {
            mutate: lowConcurrency,
            mutateKey: "lowMoveConcurrency",
        });
        const finaliser = functionOf(synth, FINALISER_HANDLER)!;
        expect(finaliser.properties.ReservedConcurrentExecutions).toBeUndefined();
        expect(mappingsOf(synth, finaliser)[0].properties.ScalingConfig.MaximumConcurrency).toBe(3);
    });
});
