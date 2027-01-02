/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * T1 tier: the download side of the usage metrics (#3103, slice 2a) across every shipped template.
 *
 * Exactly the four functions that record a download hold the producer environment and
 * `sqs:SendMessage` on the usage metrics queue; no other function can send. The metrics read service
 * and the two listings that serve `includeMetrics` read the usage metrics table and never write it.
 * The metrics routes are registered once each.
 */

import {
    ALL_TEMPLATES,
    Resource,
    SynthResult,
    restApiPairs,
    statementsOf,
    synthTemplate,
} from "../support/templateSynth";

jest.setTimeout(900_000);

const PRODUCERS = [
    "handlers.assets.downloadAsset.lambda_handler",
    "handlers.assets.streamAsset.lambda_handler",
    "handlers.assets.zipDownloadService.lambda_handler",
    "handlers.assets.assetExportService.lambda_handler",
    // Hands the rest of a folder-wide archive or delete of file rows to the queue.
    "handlers.assets.assetFiles.lambda_handler",
];
const AGGREGATOR = "handlers.usageMetrics.usageMetricsAggregator.lambda_handler";
const SERVICE_HANDLER = "handlers.usageMetrics.usageMetricsService.lambda_handler";
const READERS = [
    "handlers.databases.databaseService.lambda_handler",
    "handlers.assets.assetFiles.lambda_handler",
];

const lambdas = (s: SynthResult) => s.ofType("AWS::Lambda::Function");
const byHandler = (s: SynthResult, handler: string): Resource[] =>
    lambdas(s).filter((f) => f.properties.Handler === handler);
const actionsOf = (statements: any[]): string[] =>
    statements.flatMap((st) => ([] as string[]).concat(st.Action ?? []));
const mentionsQueue = (st: any) => JSON.stringify(st.Resource ?? "").includes("UsageMetricsQueue");
const mentionsMetricsTable = (st: any) =>
    JSON.stringify(st.Resource ?? "").includes("UsageMetricsStorageTable");
const sendsToQueue = (statements: any[]) =>
    statements.filter((st) => actionsOf([st]).includes("sqs:SendMessage") && mentionsQueue(st));

const FILE_ROW_WRITER = "handlers.assets.assetFiles.lambda_handler";
// Deletes the database row (only) when a database is created with the id of a soft-deleted one.
const DATABASE_ROW_RESETTER = "handlers.databases.createDatabase.lambda_handler";

describe("producers", () => {
    test.each(ALL_TEMPLATES)("%s: each recording function holds the env and may send", (name) => {
        const s = synthTemplate(name);
        for (const handler of PRODUCERS) {
            const found = byHandler(s, handler);
            expect(found).toHaveLength(1);
            const env = found[0].properties.Environment.Variables;
            expect(env.USAGE_METRICS_ENABLED).toBe("true");
            expect(env.USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION).toBe("1000");
            expect(env.USAGE_METRICS_VIEWER_DEDUPE_WINDOW_SECONDS).toBe("600");
            expect(env.USAGE_METRICS_MAX_VIEWER_FILE_ROWS_PER_WINDOW).toBe("50");
            expect(sendsToQueue(statementsOf(s, found[0])).length).toBeGreaterThan(0);
        }
    });

    test.each(ALL_TEMPLATES)("%s: no other function can send to the queue", (name) => {
        const s = synthTemplate(name);
        for (const fn of lambdas(s)) {
            // The aggregator queues the next page of a folder-wide file operation.
            if (PRODUCERS.includes(fn.properties.Handler) || fn.properties.Handler === AGGREGATOR)
                continue;
            // The favorites service and the cleanup consumer send the database roll-up event only
            // (test/platform/favoritesInfra.test.ts pins their statements).
            if (FAVORITES_WRITERS.includes(fn.properties.Handler)) continue;
            if (!fn.properties.Role?.["Fn::GetAtt"]) continue;
            expect({
                handler: fn.properties.Handler,
                toQueue: sendsToQueue(statementsOf(s, fn)).length,
            }).toEqual({ handler: fn.properties.Handler, toQueue: 0 });
        }
    });

    test.each(ALL_TEMPLATES)("%s: a send grant names the queue, not a wildcard", (name) => {
        const s = synthTemplate(name);
        for (const handler of PRODUCERS) {
            const statements = statementsOf(s, byHandler(s, handler)[0]).filter((st) =>
                actionsOf([st]).includes("sqs:SendMessage")
            );
            expect(statements.length).toBeGreaterThan(0);
            for (const st of statements) {
                for (const resource of ([] as any[]).concat(st.Resource)) {
                    expect(JSON.stringify(resource)).not.toBe('"*"');
                }
                expect(mentionsQueue(st)).toBe(true);
            }
        }
    });

    test("with the switch off the producers say false and cannot send", () => {
        const s = synthTemplate("commercial", {
            mutateKey: "usageMetricsOffDownloadSide",
            mutate: (c) => {
                c.app.usageMetrics = { enabled: false };
            },
        });
        for (const handler of PRODUCERS) {
            const fn = byHandler(s, handler)[0];
            expect(fn.properties.Environment.Variables.USAGE_METRICS_ENABLED).toBe("false");
            expect(sendsToQueue(statementsOf(s, fn))).toEqual([]);
        }
        // Control: the same template with the default switch can send.
        const on = synthTemplate("commercial");
        expect(
            sendsToQueue(statementsOf(on, byHandler(on, PRODUCERS[0])[0])).length
        ).toBeGreaterThan(0);
    });

    test("the dedupe settings reach the producers", () => {
        const s = synthTemplate("commercial", {
            mutateKey: "usageMetricsDedupeSettings",
            mutate: (c) => {
                c.app.usageMetrics = {
                    viewerDedupeWindowSeconds: 120,
                    maxViewerFileRowsPerWindow: 10,
                };
            },
        });
        const env = byHandler(s, PRODUCERS[0])[0].properties.Environment.Variables;
        expect(env.USAGE_METRICS_VIEWER_DEDUPE_WINDOW_SECONDS).toBe("120");
        expect(env.USAGE_METRICS_MAX_VIEWER_FILE_ROWS_PER_WINDOW).toBe("10");
    });
});

describe("readers", () => {
    test.each(ALL_TEMPLATES)(
        "%s: read functions read the metrics table, never write it",
        (name) => {
            const s = synthTemplate(name);
            for (const handler of [SERVICE_HANDLER, ...READERS]) {
                const found = byHandler(s, handler);
                expect(found).toHaveLength(1);
                const onTable = actionsOf(
                    statementsOf(s, found[0]).filter(mentionsMetricsTable)
                ).filter((a) => a.startsWith("dynamodb:"));
                // The asset files function also keeps a file's row with the file (move, archive,
                // permanent delete); the other readers never write.
                const expected = ["dynamodb:BatchGetItem", "dynamodb:GetItem", "dynamodb:Query"];
                if (handler === FILE_ROW_WRITER) {
                    expected.push(
                        "dynamodb:BatchWriteItem",
                        "dynamodb:DeleteItem",
                        "dynamodb:PutItem",
                        "dynamodb:UpdateItem"
                    );
                }
                expect(Array.from(new Set(onTable)).sort()).toEqual(expected.sort());
            }
        }
    );

    test.each(ALL_TEMPLATES)("%s: the metrics service reads the paging token secret", (name) => {
        const fn = byHandler(synthTemplate(name), SERVICE_HANDLER)[0];
        expect(fn.properties.Environment.Variables.PAGING_TOKEN_SECRET_ARN).toBeDefined();
    });

    test.each(ALL_TEMPLATES)(
        "%s: only the aggregator, the file operations and the favorites writers write the metrics table",
        (name) => {
            const s = synthTemplate(name);
            for (const fn of lambdas(s)) {
                if (
                    fn.properties.Handler === AGGREGATOR ||
                    fn.properties.Handler === FILE_ROW_WRITER
                )
                    continue;
                if (!fn.properties.Role?.["Fn::GetAtt"]) continue;
                // The favorites service (UpdateItem, for the favorite count in its transaction) and the
                // favorites cleanup consumer are the two other writers; test/platform/favoritesInfra.test.ts
                // pins what each may do.
                if (FAVORITES_WRITERS.includes(fn.properties.Handler)) continue;
                if (fn.properties.Handler === DATABASE_ROW_RESETTER) {
                    // DeleteItem only: the database row is removed when its id is created again.
                    const onTable = actionsOf(
                        statementsOf(s, fn).filter(mentionsMetricsTable)
                    ).filter((a) => a.startsWith("dynamodb:"));
                    expect(Array.from(new Set(onTable))).toEqual(["dynamodb:DeleteItem"]);
                    continue;
                }
                const writes = actionsOf(statementsOf(s, fn).filter(mentionsMetricsTable)).filter(
                    (a) => /Put|Update|Delete|BatchWrite/.test(a)
                );
                expect({ handler: fn.properties.Handler, writes }).toEqual({
                    handler: fn.properties.Handler,
                    writes: [],
                });
            }
        }
    );
});

const FAVORITES_WRITERS = [
    "handlers.usageMetrics.favoritesService.lambda_handler",
    "handlers.usageMetrics.favoritesCleanup.lambda_handler",
];

describe("write grants are limited to the rows the function touches", () => {
    const leadingKeysOf = (statements: any[], action: string) =>
        statements
            .filter(mentionsMetricsTable)
            .filter((st) => actionsOf([st]).includes(action))
            .map((st) => st.Condition?.["ForAllValues:StringLike"]?.["dynamodb:LeadingKeys"]);

    test.each(ALL_TEMPLATES)(
        "%s: the file row writer writes only A# keys, the database resetter only D# keys",
        (name) => {
            const s = synthTemplate(name);
            const files = statementsOf(s, byHandler(s, FILE_ROW_WRITER)[0]);
            for (const action of [
                "dynamodb:PutItem",
                "dynamodb:DeleteItem",
                "dynamodb:UpdateItem",
            ]) {
                expect(leadingKeysOf(files, action)).toEqual([["A#*"]]);
            }
            const reset = statementsOf(s, byHandler(s, DATABASE_ROW_RESETTER)[0]);
            expect(leadingKeysOf(reset, "dynamodb:DeleteItem")).toEqual([["D#*"]]);
        }
    );
});

describe("routes", () => {
    test.each(ALL_TEMPLATES)(
        "%s: the two metrics routes and the favorites list are registered",
        (name) => {
            const pairs = restApiPairs(synthTemplate(name));
            expect(pairs.has("GET /database/{databaseId}/assets/{assetId}/metrics")).toBe(true);
            expect(pairs.has("GET /database/{databaseId}/assets/{assetId}/metrics/files")).toBe(
                true
            );
            expect(pairs.has("GET /favorites")).toBe(true);
        }
    );
});

describe("the metrics read service follows the switch", () => {
    test.each([true, false])("switch %s: the service env says so", (enabled) => {
        const s = synthTemplate("commercial", {
            mutate: (c: any) => {
                c.app.usageMetrics.enabled = enabled;
            },
            mutateKey: `metrics-service-switch-${enabled}`,
        });
        const found = byHandler(s, SERVICE_HANDLER);
        expect(found).toHaveLength(1);
        expect(found[0].properties.Environment.Variables.USAGE_METRICS_ENABLED).toBe(
            enabled ? "true" : "false"
        );
    });
});
