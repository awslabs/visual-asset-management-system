/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * T1 tier: favorites (#3103, slice 3) across every shipped template.
 *
 * The favorites service holds exactly the favorites table (read and write), the usage metrics table
 * (UpdateItem, GetItem, BatchGetItem) and read of the asset table, and with the switch on SendMessage on the
 * usage metrics queue only (the database roll-up event). The cleanup consumer reads
 * one cleanup queue that only the asset indexer topic can feed, and writes only what its cleanup needs.
 * The three routes are registered, with the switch on and off.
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

const SERVICE = "handlers.usageMetrics.favoritesService.lambda_handler";
const CLEANUP = "handlers.usageMetrics.favoritesCleanup.lambda_handler";

const lambdas = (s: SynthResult) => s.ofType("AWS::Lambda::Function");
const byHandler = (s: SynthResult, handler: string): Resource[] =>
    lambdas(s).filter((f) => f.properties.Handler === handler);
const actionsOf = (statements: any[]): string[] =>
    ([] as string[]).concat(...statements.map((st) => ([] as string[]).concat(st.Action ?? [])));
const mentions = (name: string) => (st: any) => JSON.stringify(st.Resource ?? "").includes(name);
const dynamoActions = (statements: any[], table: string): string[] =>
    actionsOf(statements.filter(mentions(table))).filter((a) => a.startsWith("dynamodb:"));
const sorted = (values: string[]) => Array.from(new Set(values)).sort();

describe("favorites service", () => {
    test.each(ALL_TEMPLATES)("%s: one function with the cap in its environment", (name) => {
        const found = byHandler(synthTemplate(name), SERVICE);
        expect(found).toHaveLength(1);
        const env = found[0].properties.Environment.Variables;
        expect(env.USAGE_METRICS_MAX_FAVORITES_PER_USER).toBe("5000");
        expect(env.USAGE_METRICS_ENABLED).toBe("true");
    });

    test.each(ALL_TEMPLATES)(
        "%s: exactly the table actions it needs, and one queue action",
        (name) => {
            const s = synthTemplate(name);
            const [fn] = byHandler(s, SERVICE);
            const statements = statementsOf(s, fn);
            expect(sorted(dynamoActions(statements, "UserFavoritesStorageTable"))).toEqual([
                "dynamodb:BatchGetItem",
                "dynamodb:DeleteItem",
                "dynamodb:GetItem",
                "dynamodb:PutItem",
                "dynamodb:Query",
                "dynamodb:UpdateItem",
            ]);
            expect(sorted(dynamoActions(statements, "UsageMetricsStorageTable"))).toEqual([
                "dynamodb:BatchGetItem",
                "dynamodb:GetItem",
                "dynamodb:UpdateItem",
            ]);
            const assetActions = sorted(dynamoActions(statements, "AssetStorageTable"));
            expect(assetActions.filter((a) => /Put|Update|Delete|BatchWrite/.test(a))).toEqual([]);
            const queueStatements = statements.filter((st) =>
                actionsOf([st]).some((a) => a.startsWith("sqs:"))
            );
            expect(sorted(actionsOf(queueStatements))).toEqual([
                "sqs:GetQueueAttributes",
                "sqs:GetQueueUrl",
                "sqs:SendMessage",
            ]);
            for (const st of queueStatements) {
                expect(JSON.stringify(st.Resource)).toContain("UsageMetricsQueue");
            }
        }
    );

    test.each(ALL_TEMPLATES)("%s: the three routes are registered", (name) => {
        const pairs = restApiPairs(synthTemplate(name));
        expect(pairs.has("GET /favorites")).toBe(true);
        expect(pairs.has("PUT /database/{databaseId}/assets/{assetId}/favorite")).toBe(true);
        expect(pairs.has("DELETE /database/{databaseId}/assets/{assetId}/favorite")).toBe(true);
    });

    test("with usage metrics off the routes are registered, the service refuses and holds no queue action", () => {
        const s = synthTemplate("commercial", {
            mutate: (c: any) => {
                c.app.usageMetrics = { ...(c.app.usageMetrics ?? {}), enabled: false };
            },
            mutateKey: "favorites-switch-off",
        });
        const pairs = restApiPairs(s);
        expect(pairs.has("GET /favorites")).toBe(true);
        const [fn] = byHandler(s, SERVICE);
        expect(fn.properties.Environment.Variables.USAGE_METRICS_ENABLED).toBe("false");
        expect(actionsOf(statementsOf(s, fn)).filter((a) => a.startsWith("sqs:"))).toEqual([]);
    });

    test.each(["commercial", "govcloud", "eusovereign"] as const)(
        "%s: with usage metrics off the cleanup queue, subscription, alarm and consumer are still built",
        (name) => {
            const s = synthTemplate(name, {
                mutate: (c: any) => {
                    c.app.usageMetrics = { ...(c.app.usageMetrics ?? {}), enabled: false };
                },
                mutateKey: "favorites-switch-off",
            });
            // Orphaned favorites must not pile up while the switch is off: the cleanup acts only on a
            // permanent delete and is inert otherwise.
            expect(byHandler(s, CLEANUP)).toHaveLength(1);
            const subs = s
                .ofType("AWS::SNS::Subscription")
                .filter((r) =>
                    JSON.stringify(r.properties.Endpoint ?? "").includes("FavoritesCleanupQueue")
                );
            expect(subs).toHaveLength(1);
            const alarms = s
                .ofType("AWS::CloudWatch::Alarm")
                .filter((a) =>
                    String(JSON.stringify(a.properties.AlarmName ?? "")).includes(
                        "favoritesCleanupDeadLetterQueue"
                    )
                );
            expect(alarms).toHaveLength(1);
            // The cleanup sends nothing to the usage metrics queue with the switch off.
            const [cleanup] = byHandler(s, CLEANUP);
            expect(cleanup.properties.Environment.Variables.USAGE_METRICS_ENABLED).toBe("false");
            expect(
                actionsOf(statementsOf(s, cleanup)).filter(
                    (a) => a === "sqs:SendMessage" || a === "sqs:SendMessage*"
                )
            ).toEqual([]);
            const tables = s
                .ofType("AWS::DynamoDB::Table")
                .filter((t) => JSON.stringify(t).includes("fav"));
            expect(tables.length).toBeGreaterThan(0);
        }
    );

    test("the cap follows the configuration", () => {
        const s = synthTemplate("commercial", {
            mutate: (c: any) => {
                c.app.usageMetrics = { ...(c.app.usageMetrics ?? {}), maxFavoritesPerUser: 123 };
            },
            mutateKey: "favorites-cap-123",
        });
        const [fn] = byHandler(s, SERVICE);
        expect(fn.properties.Environment.Variables.USAGE_METRICS_MAX_FAVORITES_PER_USER).toBe(
            "123"
        );
    });
});

describe("metrics service reads the caller's own favorite flag", () => {
    const METRICS_SERVICE = "handlers.usageMetrics.usageMetricsService.lambda_handler";

    test.each(ALL_TEMPLATES)("%s: GetItem on the favorites table and nothing else", (name) => {
        const s = synthTemplate(name);
        const [fn] = byHandler(s, METRICS_SERVICE);
        expect(sorted(dynamoActions(statementsOf(s, fn), "UserFavoritesStorageTable"))).toEqual([
            "dynamodb:GetItem",
        ]);
    });
});

describe("favorites cleanup consumer", () => {
    test.each(ALL_TEMPLATES)("%s: one function reading only its own queue", (name) => {
        const s = synthTemplate(name);
        const found = byHandler(s, CLEANUP);
        expect(found).toHaveLength(1);
        const statements = statementsOf(s, found[0]);
        const sqsActions = sorted(actionsOf(statements).filter((a) => a.startsWith("sqs:")));
        expect(sqsActions).toEqual([
            "sqs:ChangeMessageVisibility",
            "sqs:DeleteMessage",
            "sqs:GetQueueAttributes",
            "sqs:GetQueueUrl",
            "sqs:ReceiveMessage",
            "sqs:SendMessage",
        ]);
        const queueStatements = statements.filter((st) =>
            actionsOf([st]).some((a) => a.startsWith("sqs:"))
        );
        for (const st of queueStatements) {
            expect(JSON.stringify(st.Resource)).toMatch(/FavoritesCleanupQueue|UsageMetricsQueue/);
        }
    });

    test.each(ALL_TEMPLATES)("%s: table actions are the cleanup's and no more", (name) => {
        const s = synthTemplate(name);
        const [fn] = byHandler(s, CLEANUP);
        const statements = statementsOf(s, fn);
        expect(sorted(dynamoActions(statements, "AssetStorageTable"))).toEqual([
            "dynamodb:GetItem",
        ]);
        expect(sorted(dynamoActions(statements, "UserFavoritesStorageTable"))).toEqual([
            "dynamodb:DeleteItem",
            "dynamodb:Query",
            "dynamodb:UpdateItem",
        ]);
        expect(sorted(dynamoActions(statements, "UsageMetricsStorageTable"))).toEqual([
            "dynamodb:BatchWriteItem",
            "dynamodb:DeleteItem",
            "dynamodb:Query",
            "dynamodb:UpdateItem",
        ]);
    });

    test.each(ALL_TEMPLATES)(
        "%s: the queue is fed by the asset indexer topic only, REMOVE only",
        (name) => {
            const s = synthTemplate(name);
            const subs = s
                .ofType("AWS::SNS::Subscription")
                .filter((r) =>
                    JSON.stringify(r.properties.Endpoint ?? "").includes("FavoritesCleanupQueue")
                );
            expect(subs).toHaveLength(1);
            expect(subs[0].properties.FilterPolicyScope).toBe("MessageBody");
            const policy = subs[0].properties.FilterPolicy;
            expect(policy.eventName).toEqual(["REMOVE"]);
            expect(policy.eventSource).toEqual(["aws:dynamodb"]);
            expect(JSON.stringify(subs[0].properties.TopicArn)).toContain("AssetIndexerSnsTopic");
        }
    );

    test.each(ALL_TEMPLATES)("%s: a dead-letter queue and an alarm on it", (name) => {
        const s = synthTemplate(name);
        const queue = s
            .ofType("AWS::SQS::Queue")
            .filter((q) => q.properties.RedrivePolicy?.maxReceiveCount === 25);
        expect(queue.length).toBeGreaterThanOrEqual(1);
        const alarms = s
            .ofType("AWS::CloudWatch::Alarm")
            .filter((a) =>
                String(a.properties.AlarmName ?? "").includes("favoritesCleanupDeadLetterQueue")
            );
        expect(alarms).toHaveLength(1);
    });
});
