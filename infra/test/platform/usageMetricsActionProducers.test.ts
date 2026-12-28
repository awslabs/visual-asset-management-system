/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * T1 tier: the upload and workflow-run producers of the usage metrics (#3103, slice 2b) across every
 * shipped template.
 *
 * Exactly the functions that record an upload or a workflow run hold the producer environment and
 * `sqs:SendMessage` on the usage metrics queue: the upload, large-file upload, large-object copy
 * engine, created-file bucket sync and execute-workflow functions. The deleted-file bucket sync
 * function records nothing. The download-side producers (slice 2a) are listed so the "no other
 * function can send" check holds on a tree that holds both slices.
 */

import {
    ALL_TEMPLATES,
    Resource,
    SynthResult,
    statementsOf,
    synthTemplate,
} from "../support/templateSynth";

jest.setTimeout(900_000);

const ACTION_PRODUCERS = [
    "handlers.assets.uploadFile.lambda_handler",
    "handlers.assets.sqsUploadFileLarge.lambda_handler",
    "handlers.assets.largeObjectCopy.lambda_handler",
    "handlers.indexing.sqsBucketSync.lambda_handler_created",
    "handlers.workflows.executeWorkflow.lambda_handler",
];
const DOWNLOAD_PRODUCERS = [
    "handlers.assets.downloadAsset.lambda_handler",
    "handlers.assets.streamAsset.lambda_handler",
    "handlers.assets.zipDownloadService.lambda_handler",
    "handlers.assets.assetExportService.lambda_handler",
];
const NON_PRODUCER = "handlers.indexing.sqsBucketSync.lambda_handler_deleted";

const lambdas = (s: SynthResult) => s.ofType("AWS::Lambda::Function");
const byHandler = (s: SynthResult, handler: string): Resource[] =>
    lambdas(s).filter((f) => f.properties.Handler === handler);
const actionsOf = (statements: any[]): string[] =>
    statements.flatMap((st) => ([] as string[]).concat(st.Action ?? []));
const mentionsQueue = (st: any) => JSON.stringify(st.Resource ?? "").includes("UsageMetricsQueue");
const sendsToQueue = (statements: any[]) =>
    statements.filter((st) => actionsOf([st]).includes("sqs:SendMessage") && mentionsQueue(st));

describe("upload and workflow-run producers", () => {
    test.each(ALL_TEMPLATES)("%s: each recording function holds the env and may send", (name) => {
        const s = synthTemplate(name);
        for (const handler of ACTION_PRODUCERS) {
            const found = byHandler(s, handler);
            expect(found.length).toBeGreaterThan(0);
            for (const fn of found) {
                const env = fn.properties.Environment.Variables;
                expect(env.USAGE_METRICS_ENABLED).toBe("true");
                expect(env.USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION).toBe("1000");
                expect(sendsToQueue(statementsOf(s, fn)).length).toBeGreaterThan(0);
            }
        }
    });

    test.each(ALL_TEMPLATES)("%s: no other function can send to the queue", (name) => {
        const s = synthTemplate(name);
        const allowed = [...ACTION_PRODUCERS, ...DOWNLOAD_PRODUCERS];
        for (const fn of lambdas(s)) {
            if (allowed.includes(fn.properties.Handler)) continue;
            if (!fn.properties.Role?.["Fn::GetAtt"]) continue;
            expect({
                handler: fn.properties.Handler,
                toQueue: sendsToQueue(statementsOf(s, fn)).length,
            }).toEqual({ handler: fn.properties.Handler, toQueue: 0 });
        }
    });

    test.each(ALL_TEMPLATES)(
        "%s: the deleted-file bucket sync function records nothing",
        (name) => {
            const s = synthTemplate(name);
            const found = byHandler(s, NON_PRODUCER);
            expect(found.length).toBeGreaterThan(0);
            for (const fn of found) {
                expect(fn.properties.Environment.Variables.USAGE_METRICS_ENABLED).toBeUndefined();
                expect(sendsToQueue(statementsOf(s, fn))).toEqual([]);
            }
        }
    );

    test.each(ALL_TEMPLATES)("%s: a send grant names the queue, not a wildcard", (name) => {
        const s = synthTemplate(name);
        for (const handler of ACTION_PRODUCERS) {
            for (const fn of byHandler(s, handler)) {
                const statements = statementsOf(s, fn).filter((st) =>
                    actionsOf([st]).includes("sqs:SendMessage")
                );
                for (const st of statements.filter(mentionsQueue)) {
                    for (const resource of ([] as any[]).concat(st.Resource)) {
                        expect(JSON.stringify(resource)).not.toBe('"*"');
                    }
                }
            }
        }
    });

    test("with the switch off the producers say false and cannot send", () => {
        const s = synthTemplate("commercial", {
            mutateKey: "usageMetricsOffActionProducers",
            mutate: (c) => {
                c.app.usageMetrics = { enabled: false };
            },
        });
        for (const handler of ACTION_PRODUCERS) {
            for (const fn of byHandler(s, handler)) {
                expect(fn.properties.Environment.Variables.USAGE_METRICS_ENABLED).toBe("false");
                expect(sendsToQueue(statementsOf(s, fn))).toEqual([]);
            }
        }
        const on = synthTemplate("commercial");
        expect(
            sendsToQueue(statementsOf(on, byHandler(on, ACTION_PRODUCERS[0])[0])).length
        ).toBeGreaterThan(0);
    });
});
