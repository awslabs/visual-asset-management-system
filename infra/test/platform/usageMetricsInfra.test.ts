/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * T1 tier: the usage metrics foundation (#3103) across every shipped config template.
 *
 * Two tables (the usage counters and the user favorites), the usage metrics queue with its
 * dead-letter queue and alarm, and the aggregator Lambda with its event source mapping. The tables
 * and the queue deploy whatever `app.usageMetrics.enabled` says; the switch gates the mapping, so a
 * disabled deployment keeps the tables and has no reader of the queue.
 */

import * as fs from "fs";
import * as path from "path";
import { RESOURCE_PARAM_KEYS } from "../../common/resourceParamKeys";
import { USER_FAVORITES_BY_ENTITY_INDEX } from "../../lib/nestedStacks/storage/storageBuilder-nestedStack";
import {
    USAGE_METRICS_AGGREGATOR_TIMEOUT,
    USAGE_METRICS_BATCH_SIZE,
    USAGE_METRICS_BATCH_WINDOW,
    USAGE_METRICS_EVENT_SOURCE_ID,
    USAGE_METRICS_MAX_CONCURRENCY,
    USAGE_METRICS_QUEUE_MAX_RECEIVE_COUNT,
    USAGE_METRICS_QUEUE_VISIBILITY_TIMEOUT,
} from "../../lib/lambdaBuilder/usageMetricsFunctions";
import {
    USAGE_METRICS_INDEX_SYNC_BATCH_SIZE,
    USAGE_METRICS_INDEX_SYNC_DLQ_ALARM_ID,
    USAGE_METRICS_INDEX_SYNC_DLQ_ID,
    USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_ALARM_ID,
    USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_PERIOD,
    USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_THRESHOLD_MS,
    USAGE_METRICS_INDEX_SYNC_MAX_RECORD_AGE,
    USAGE_METRICS_INDEX_SYNC_RETRY_ATTEMPTS,
    USAGE_METRICS_INDEX_SYNC_EVENT_SOURCE_ID,
    USAGE_METRICS_INDEX_SYNC_WINDOW,
} from "../../lib/lambdaBuilder/osSemanticSearchFunctions";
import {
    ALL_TEMPLATES,
    RESTRICTED_TEMPLATES,
    Resource,
    SynthResult,
    synthTemplate,
} from "../support/templateSynth";

// Full-app synths (shared with other suites through the synth cache).
jest.setTimeout(900_000);

const AGGREGATOR_HANDLER = "handlers.usageMetrics.usageMetricsAggregator.lambda_handler";

const keyNames = (r: Resource): string =>
    ((r.properties.KeySchema ?? []) as any[]).map((k) => k.AttributeName).join(",");

function tableKeyed(s: SynthResult, keys: string, idPrefix: string): Resource {
    const found = s.where(
        "AWS::DynamoDB::Table",
        (r) => keyNames(r) === keys && r.logicalId.startsWith(idPrefix)
    );
    if (found.length !== 1) {
        throw new Error(`${s.name}: expected one ${idPrefix} keyed ${keys}, found ${found.length}`);
    }
    return found[0];
}

const metricsTable = (s: SynthResult) => tableKeyed(s, "pk,sk", "UsageMetricsStorageTable");
const favoritesTable = (s: SynthResult) => tableKeyed(s, "userId,fav", "UserFavoritesStorageTable");
const queues = (s: SynthResult, prefix: string) =>
    s.where("AWS::SQS::Queue", (r) => r.logicalId.startsWith(prefix));
const aggregator = (s: SynthResult) =>
    s.where("AWS::Lambda::Function", (r) => r.properties.Handler === AGGREGATOR_HANDLER);
const mappings = (s: SynthResult) =>
    s.where("AWS::Lambda::EventSourceMapping", (r) =>
        r.logicalId.startsWith(USAGE_METRICS_EVENT_SOURCE_ID)
    );

describe("UsageMetricsStorageTable", () => {
    test.each(ALL_TEMPLATES)(
        "%s: keyed pk and sk, NEW_IMAGE stream (index sync only), TTL on expiresAt only, no index",
        (name) => {
            const table = metricsTable(synthTemplate(name));
            expect(
                [...(table.properties.AttributeDefinitions as any[])].sort((a, b) =>
                    a.AttributeName.localeCompare(b.AttributeName)
                )
            ).toEqual([
                { AttributeName: "pk", AttributeType: "S" },
                { AttributeName: "sk", AttributeType: "S" },
            ]);
            expect(table.properties.StreamSpecification).toEqual({ StreamViewType: "NEW_IMAGE" });
            expect(table.properties.TimeToLiveSpecification).toEqual({
                AttributeName: "expiresAt",
                Enabled: true,
            });
            expect(table.properties.GlobalSecondaryIndexes).toBeUndefined();
        }
    );

    test.each(ALL_TEMPLATES)(
        "%s: retained, auto-named, on-demand, point-in-time recovery",
        (name) => {
            const table = metricsTable(synthTemplate(name));
            expect(table.raw.DeletionPolicy).toBe("Retain");
            expect(table.raw.UpdateReplacePolicy).toBe("Retain");
            expect(table.properties.TableName).toBeUndefined();
            expect(table.properties.BillingMode).toBe("PAY_PER_REQUEST");
            expect(
                table.properties.PointInTimeRecoverySpecification?.PointInTimeRecoveryEnabled
            ).toBe(true);
        }
    );

    test.each(RESTRICTED_TEMPLATES)("%s: encrypted with the VAMS customer managed key", (name) => {
        const table = metricsTable(synthTemplate(name));
        expect(table.properties.SSESpecification?.SSEType).toBe("KMS");
        expect(SynthResult.flatten(table.properties.SSESpecification?.KMSMasterKeyId)).toMatch(
            /\S/
        );
    });
});

describe("UserFavoritesStorageTable", () => {
    test.each(ALL_TEMPLATES)("%s: keyed userId and fav, no stream, no TTL", (name) => {
        const table = favoritesTable(synthTemplate(name));
        expect(table.properties.StreamSpecification).toBeUndefined();
        expect(table.properties.TimeToLiveSpecification).toBeUndefined();
        expect(table.raw.DeletionPolicy).toBe("Retain");
        expect(table.properties.TableName).toBeUndefined();
        expect(table.properties.PointInTimeRecoverySpecification?.PointInTimeRecoveryEnabled).toBe(
            true
        );
    });

    test.each(ALL_TEMPLATES)("%s: one keys-only index on the scope key", (name) => {
        const table = favoritesTable(synthTemplate(name));
        expect(table.properties.GlobalSecondaryIndexes).toEqual([
            {
                IndexName: USER_FAVORITES_BY_ENTITY_INDEX,
                KeySchema: [
                    { AttributeName: "scopeKey", KeyType: "HASH" },
                    { AttributeName: "entityUser", KeyType: "RANGE" },
                ],
                Projection: { ProjectionType: "KEYS_ONLY" },
            },
        ]);
    });

    test("the index name matches the one the favorites code will query", () => {
        expect(USER_FAVORITES_BY_ENTITY_INDEX).toBe("FavoritesByEntityIndex");
    });
});

describe("usage metrics queue", () => {
    test.each(ALL_TEMPLATES)("%s: queue, dead-letter queue and redrive", (name) => {
        const s = synthTemplate(name);
        const [queue] = queues(s, "UsageMetricsQueue");
        const [dlq] = queues(s, "UsageMetricsDLQ");
        expect(queues(s, "UsageMetricsQueue")).toHaveLength(1);
        expect(queues(s, "UsageMetricsDLQ")).toHaveLength(1);
        expect(queue.properties.VisibilityTimeout).toBe(
            USAGE_METRICS_QUEUE_VISIBILITY_TIMEOUT.toSeconds()
        );
        // Six times the aggregator's timeout, so an invocation that runs to its limit does not see
        // its messages delivered again meanwhile.
        expect(USAGE_METRICS_QUEUE_VISIBILITY_TIMEOUT.toSeconds()).toBe(
            6 * USAGE_METRICS_AGGREGATOR_TIMEOUT.toSeconds()
        );
        expect(queue.properties.RedrivePolicy.maxReceiveCount).toBe(
            USAGE_METRICS_QUEUE_MAX_RECEIVE_COUNT
        );
        expect(queue.properties.RedrivePolicy.deadLetterTargetArn).toBeDefined();
        expect(queue.properties.MessageRetentionPeriod).toBe(4 * 24 * 3600);
        expect(dlq.properties.MessageRetentionPeriod).toBe(14 * 24 * 3600);
        expect(dlq.properties.RedrivePolicy).toBeUndefined();
    });

    test.each(RESTRICTED_TEMPLATES)("%s: both queues use the deployment key", (name) => {
        const s = synthTemplate(name);
        for (const queue of [...queues(s, "UsageMetricsQueue"), ...queues(s, "UsageMetricsDLQ")]) {
            expect(SynthResult.flatten(queue.properties.KmsMasterKeyId)).toMatch(/\S/);
        }
    });

    test.each(ALL_TEMPLATES)(
        "%s: the queue policy only refuses plain HTTP, it lets no principal in",
        (name) => {
            const s = synthTemplate(name);
            const policies = s.where("AWS::SQS::QueuePolicy", (r) =>
                JSON.stringify(r.properties.Queues).includes("UsageMetricsQueue")
            );
            expect(policies).toHaveLength(1);
            const statements = policies[0].properties.PolicyDocument.Statement as any[];
            expect(statements.length).toBeGreaterThan(0);
            for (const statement of statements) {
                expect(statement.Effect).toBe("Deny");
                expect(statement.Condition).toEqual({ Bool: { "aws:SecureTransport": "false" } });
            }
        }
    );

    test.each(ALL_TEMPLATES)("%s: an alarm watches the dead-letter queue depth", (name) => {
        const s = synthTemplate(name);
        const alarms = s.where("AWS::CloudWatch::Alarm", (r) =>
            SynthResult.flatten(r.properties.AlarmName).endsWith("-usageMetricsDLQ")
        );
        expect(alarms).toHaveLength(1);
        expect(alarms[0].properties.MetricName).toBe("ApproximateNumberOfMessagesVisible");
        expect(alarms[0].properties.Threshold).toBe(0);
        expect(alarms[0].properties.ComparisonOperator).toBe("GreaterThanThreshold");
    });
});

describe("usage metrics queue age alarm", () => {
    test.each(ALL_TEMPLATES)("%s: an alarm watches the age of the oldest message", (name) => {
        const s = synthTemplate(name);
        const alarms = s.where("AWS::CloudWatch::Alarm", (r) =>
            SynthResult.flatten(r.properties.AlarmName).endsWith("-usageMetricsQueueAge")
        );
        expect(alarms).toHaveLength(1);
        expect(alarms[0].properties.MetricName).toBe("ApproximateAgeOfOldestMessage");
        expect(alarms[0].properties.Threshold).toBe(900);
        expect(alarms[0].properties.ComparisonOperator).toBe("GreaterThanThreshold");
    });
});

describe("usage metrics aggregator", () => {
    test.each(ALL_TEMPLATES)("%s: one function, with the row cap in its environment", (name) => {
        const s = synthTemplate(name);
        const [fn] = aggregator(s);
        expect(aggregator(s)).toHaveLength(1);
        expect(fn.properties.Timeout).toBe(USAGE_METRICS_AGGREGATOR_TIMEOUT.toSeconds());
        expect(fn.properties.Environment.Variables.USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION).toBe(
            "1000"
        );
    });

    test.each(ALL_TEMPLATES)(
        "%s: it may update the metrics table and consume the queue, nothing else",
        (name) => {
            const s = synthTemplate(name);
            const [fn] = aggregator(s);
            const roleId = SynthResult.flatten(fn.properties.Role).match(/\$\{([^.}]+)\./)![1];
            const statements = s
                .where("AWS::IAM::Policy", (r) =>
                    JSON.stringify(r.properties.Roles ?? []).includes(roleId)
                )
                .flatMap((p) => p.properties.PolicyDocument.Statement as any[]);
            const actions = statements.flatMap((st) =>
                Array.isArray(st.Action) ? st.Action : [st.Action]
            ) as string[];
            // The shared authorization and logging grants every function gets cover other tables; on
            // the usage metrics table the function holds UpdateItem (counters) and, for the folder-wide file
            // operations it applies page by page, Query and BatchWriteItem; nothing else.
            const onMetricsTable = statements
                .filter((st) =>
                    JSON.stringify(st.Resource ?? "").includes("UsageMetricsStorageTable")
                )
                .flatMap((st) => (Array.isArray(st.Action) ? st.Action : [st.Action]))
                .filter((a: string) => a.startsWith("dynamodb:"));
            expect(Array.from(new Set(onMetricsTable)).sort()).toEqual([
                "dynamodb:BatchWriteItem",
                "dynamodb:Query",
                "dynamodb:UpdateItem",
            ]);
            expect(actions).toEqual(
                expect.arrayContaining([
                    "sqs:ReceiveMessage",
                    "sqs:DeleteMessage",
                    "sqs:GetQueueAttributes",
                ])
            );
            // It sends the next page of a folder-wide file operation to the same queue, and only that queue.
            expect(actions).toContain("sqs:SendMessage");
            expect(actions.filter((a) => a.startsWith("s3:"))).toEqual([]);
        }
    );

    test.each(ALL_TEMPLATES)(
        "%s: the event source mapping has a fixed id and the batch settings",
        (name) => {
            const s = synthTemplate(name);
            const found = mappings(s);
            expect(found).toHaveLength(1);
            // The logical id is the construct id plus the path hash CDK appends: it must not depend on
            // how the mapping is built (an addEventSource() id would derive from the queue's id).
            expect(found[0].logicalId).toMatch(
                new RegExp(`^${USAGE_METRICS_EVENT_SOURCE_ID}[0-9A-F]{8}$`)
            );
            expect(found[0].properties.BatchSize).toBe(USAGE_METRICS_BATCH_SIZE);
            expect(found[0].properties.MaximumBatchingWindowInSeconds).toBe(
                USAGE_METRICS_BATCH_WINDOW.toSeconds()
            );
            expect(found[0].properties.ScalingConfig).toEqual({
                MaximumConcurrency: USAGE_METRICS_MAX_CONCURRENCY,
            });
            expect(found[0].properties.FunctionResponseTypes).toEqual(["ReportBatchItemFailures"]);
        }
    );

    test("the mapping's logical id is pinned on the commercial template", () => {
        expect(mappings(synthTemplate("commercial"))[0].logicalId).toBe(
            "UsageMetricsSqsEventSourceF25245D8"
        );
    });

    test.each(RESTRICTED_TEMPLATES)("%s: the mapping carries no Tags", (name) => {
        expect(mappings(synthTemplate(name))[0].properties.Tags).toBeUndefined();
    });

    test("with the switch off the mapping is absent and the tables, queue and function stay", () => {
        const s = synthTemplate("commercial", {
            mutateKey: "usageMetricsOff",
            mutate: (c) => {
                c.app.usageMetrics = { enabled: false };
            },
        });
        expect(mappings(s)).toHaveLength(0);
        expect(aggregator(s)).toHaveLength(1);
        expect(queues(s, "UsageMetricsQueue")).toHaveLength(1);
        expect(metricsTable(s)).toBeDefined();
        expect(favoritesTable(s)).toBeDefined();
        // The positive control: the same template with the default switch has the mapping.
        expect(mappings(synthTemplate("commercial"))).toHaveLength(1);
    });

    test("the row cap reaches the function's environment", () => {
        const s = synthTemplate("commercial", {
            mutateKey: "usageMetricsRowCap",
            mutate: (c) => {
                c.app.usageMetrics = { maxFileRowsPerAction: 250 };
            },
        });
        expect(
            aggregator(s)[0].properties.Environment.Variables.USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION
        ).toBe("250");
    });
});

describe("resource names", () => {
    const paramsEndingWith = (s: SynthResult, suffix: string) =>
        s.where("AWS::SSM::Parameter", (r) =>
            SynthResult.flatten(r.properties.Name).endsWith(`/resourceNames/${suffix}`)
        );

    test.each(ALL_TEMPLATES)(
        "%s: one parameter per table name and one for the queue URL",
        (name) => {
            const s = synthTemplate(name);
            for (const key of [
                RESOURCE_PARAM_KEYS.dynamoTables.usageMetricsStorage,
                RESOURCE_PARAM_KEYS.dynamoTables.userFavoritesStorage,
                RESOURCE_PARAM_KEYS.sqsQueues.usageMetricsQueue,
            ]) {
                expect(paramsEndingWith(s, key)).toHaveLength(1);
            }
        }
    );

    test("the keys mirror the backend's ResourceKeys and the migration tooling's lookup", () => {
        const backend = fs.readFileSync(
            path.join(__dirname, "../../../backend/backend/common/resourceNames.py"),
            "utf8"
        );
        expect(backend).toContain(
            `ResourceParamKey("${RESOURCE_PARAM_KEYS.dynamoTables.usageMetricsStorage}", ("USAGE_METRICS_STORAGE_TABLE_NAME",))`
        );
        expect(backend).toContain(
            `ResourceParamKey("${RESOURCE_PARAM_KEYS.dynamoTables.userFavoritesStorage}", ("USER_FAVORITES_STORAGE_TABLE_NAME",))`
        );
        expect(backend).toContain(
            `ResourceParamKey("${RESOURCE_PARAM_KEYS.sqsQueues.usageMetricsQueue}", ("USAGE_METRICS_QUEUE_URL",))`
        );
        const lookup = fs.readFileSync(
            path.join(__dirname, "../../deploymentDataMigration/tools/ssm_resource_lookup.py"),
            "utf8"
        );
        expect(lookup).toContain(
            `USAGE_METRICS_STORAGE_TABLE = "${RESOURCE_PARAM_KEYS.dynamoTables.usageMetricsStorage}"`
        );
        expect(lookup).toContain(
            `USER_FAVORITES_STORAGE_TABLE = "${RESOURCE_PARAM_KEYS.dynamoTables.userFavoritesStorage}"`
        );
    });

    test("no table name can match the substrings the stream routers use", () => {
        // The asset, file and database indexers route stream events by `<table name> in <source ARN>`
        // for the full generated names of their own tables; a new table's name only collides when its
        // construct id extends one of those tables' ids.
        const source = fs.readFileSync(
            path.join(__dirname, "../../lib/nestedStacks/storage/storageBuilder2-nestedStack.ts"),
            "utf8"
        );
        for (const id of ["UsageMetricsStorageTable", "UserFavoritesStorageTable"]) {
            expect(source).toContain(`"${id}"`);
            for (const routed of [
                "AssetStorageTable",
                "AssetFileMetadataStorageTable",
                "AssetLinksMetadataStorageTable",
                "DatabaseStorageTable",
                "DatabaseMetadataStorageTable",
                "FileAttributeStorageTable",
            ]) {
                expect(id.includes(routed)).toBe(false);
            }
        }
    });
});

describe("the usage metrics storage and the second storage stack (#3122)", () => {
    test("both tables are built in StorageResourcesBuilder2; the queues stay in StorageResourcesBuilder", () => {
        // The tables shipped in no release, so neither is in StorageResourcesBuilder. The queues stay there: the
        // file-created indexing handler, built in that stack, sends to the queue, and Storage never references
        // StorageResourcesBuilder2.
        const s = synthTemplate("commercial");
        for (const r of [metricsTable(s), favoritesTable(s)]) {
            expect(r.stack).toContain("StorageResourcesBuilder2");
        }
        for (const r of [...queues(s, "UsageMetricsQueue"), ...queues(s, "UsageMetricsDLQ")]) {
            expect(r.stack).not.toContain("StorageResourcesBuilder2");
        }
    });
});

describe("usage metrics index sync (#3103, slice 4)", () => {
    const SYNC_HANDLER = "handlers.usageMetrics.usageMetricsIndexSync.lambda_handler";
    const syncFunctions = (s: SynthResult) =>
        s.where("AWS::Lambda::Function", (r) => r.properties.Handler === SYNC_HANDLER);
    const syncMappings = (s: SynthResult) =>
        s.where("AWS::Lambda::EventSourceMapping", (r) =>
            r.logicalId.startsWith(USAGE_METRICS_INDEX_SYNC_EVENT_SOURCE_ID)
        );

    test.each(ALL_TEMPLATES)(
        "%s (OpenSearch on): one sync function on the table stream, a 60-second window",
        (name) => {
            const s = synthTemplate(name);
            expect(syncFunctions(s)).toHaveLength(1);
            const [mapping] = syncMappings(s);
            expect(mapping).toBeDefined();
            expect(mapping.properties.MaximumBatchingWindowInSeconds).toBe(
                USAGE_METRICS_INDEX_SYNC_WINDOW.toSeconds()
            );
            expect(mapping.properties.BatchSize).toBe(USAGE_METRICS_INDEX_SYNC_BATCH_SIZE);
            expect(mapping.properties.ParallelizationFactor).toBe(1);
            expect(mapping.properties.FunctionResponseTypes).toEqual(["ReportBatchItemFailures"]);
        }
    );

    test("the stream ARN reaches the search stack by reference (one storage Output), never through SSM", () => {
        const s = synthTemplate("commercial");
        const [mapping] = syncMappings(s);
        // A reference to the table's stream through the storage stack's Output, not an SSM template parameter.
        const arn = JSON.stringify(mapping.properties.EventSourceArn);
        expect(arn).toMatch(/^\{"Ref":"referencetovamst1commercialStorageResourcesBuilder/);
        expect(arn).toMatch(/StreamArn/);
        expect(arn).not.toMatch(/SsmParameterValue/);
        expect(s.grep("/deployOnly/usageMetricsStreamArn")).toEqual([]);
        expect(s.grep("{{resolve:ssm:")).toEqual([]);
        // The storage stack exports the stream ARN once, and no longer exports the table ARN.
        const outputs = Object.entries(s.templates)
            .filter(([stack]) => /Storage/.test(stack))
            .flatMap(([, template]) => Object.keys((template as any).Outputs ?? {}));
        expect(
            outputs.filter((o) => /UsageMetricsStorageTable[A-Za-z0-9]*StreamArn/.test(o))
        ).toHaveLength(1);
        expect(
            outputs.filter(
                (o) => /UsageMetricsStorageTable[A-Za-z0-9]*Arn$/.test(o) && !/StreamArn$/.test(o)
            )
        ).toEqual([]);
    });

    test("a failed batch goes to a KMS-encrypted dead-letter queue with an alarm and a bounded retry", () => {
        const s = synthTemplate("commercial");
        const [mapping] = syncMappings(s);
        expect(mapping.properties.BisectBatchOnFunctionError).toBe(true);
        expect(mapping.properties.MaximumRetryAttempts).toBe(
            USAGE_METRICS_INDEX_SYNC_RETRY_ATTEMPTS
        );
        expect(mapping.properties.MaximumRecordAgeInSeconds).toBe(
            USAGE_METRICS_INDEX_SYNC_MAX_RECORD_AGE.toSeconds()
        );
        const target = JSON.stringify(
            mapping.properties.DestinationConfig?.OnFailure?.Destination ?? ""
        );
        expect(target).toMatch(/UsageMetricsIndexSyncDLQ/);
        const queues = s.where("AWS::SQS::Queue", (r) =>
            r.logicalId.startsWith(USAGE_METRICS_INDEX_SYNC_DLQ_ID)
        );
        expect(queues).toHaveLength(1);
        // Encrypted with the deployment key when there is one, else with the SQS-managed key.
        expect(
            queues[0].properties.KmsMasterKeyId !== undefined ||
                queues[0].properties.SqsManagedSseEnabled === true
        ).toBe(true);
        const cmk = synthTemplate("commercial", {
            mutateKey: "usageMetricsIndexSync-cmk",
            mutate: (c) => {
                c.app.useKmsCmkEncryption.enabled = true;
            },
        });
        const cmkQueues = cmk.where("AWS::SQS::Queue", (r) =>
            r.logicalId.startsWith(USAGE_METRICS_INDEX_SYNC_DLQ_ID)
        );
        expect(cmkQueues).toHaveLength(1);
        expect(cmkQueues[0].properties.KmsMasterKeyId).toBeDefined();
        const alarms = s.where("AWS::CloudWatch::Alarm", (r) =>
            r.logicalId.startsWith(USAGE_METRICS_INDEX_SYNC_DLQ_ALARM_ID)
        );
        expect(alarms).toHaveLength(1);
    });

    test("an IteratorAge alarm on the sync function watches the stream backlog", () => {
        const s = synthTemplate("commercial");
        const alarms = s.where("AWS::CloudWatch::Alarm", (r) =>
            r.logicalId.startsWith(USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_ALARM_ID)
        );
        expect(alarms).toHaveLength(1);
        const p = alarms[0].properties;
        expect(p.Namespace).toBe("AWS/Lambda");
        expect(p.MetricName).toBe("IteratorAge");
        expect(p.Statistic).toBe("Maximum");
        expect(p.Period).toBe(USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_PERIOD.toSeconds());
        expect(p.Threshold).toBe(USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_THRESHOLD_MS);
        expect(p.ComparisonOperator).toBe("GreaterThanThreshold");
        expect(p.TreatMissingData).toBe("notBreaching");
        // The dimension names the sync function itself.
        const [fun] = syncFunctions(s);
        expect(JSON.stringify(p.Dimensions)).toContain(fun.logicalId);
        // Same style as the dead-letter alarm: a named alarm with no action of its own.
        expect(p.AlarmActions).toBeUndefined();
        expect(String(p.AlarmName)).toMatch(/usageMetricsIndexSyncIteratorAge$/);
    });

    test("the search stack waits for the storage stack that owns the table stream", () => {
        const s = synthTemplate("commercial");
        const root = Object.values(s.templates).find((t: any) =>
            Object.keys(t.Resources ?? {}).some((k) => k.startsWith("SearchBuilder"))
        ) as any;
        const key = Object.keys(root.Resources).find(
            (k) =>
                k.startsWith("SearchBuilder") &&
                root.Resources[k].Type === "AWS::CloudFormation::Stack"
        )!;
        const dependsOn = JSON.stringify(root.Resources[key].DependsOn ?? []);
        expect(dependsOn).toMatch(/StorageResourcesBuilder/);
    });

    test("with app.usageMetrics.enabled off there is no sync function, mapping or queue (the stream stays on)", () => {
        const s = synthTemplate("commercial", {
            mutateKey: "usageMetricsIndexSync-switchOff",
            mutate: (c) => {
                c.app.usageMetrics.enabled = false;
            },
        });
        expect(syncFunctions(s)).toHaveLength(0);
        expect(syncMappings(s)).toHaveLength(0);
        expect(
            s.where("AWS::SQS::Queue", (r) =>
                r.logicalId.startsWith(USAGE_METRICS_INDEX_SYNC_DLQ_ID)
            )
        ).toHaveLength(0);
        expect(
            s.where("AWS::CloudWatch::Alarm", (r) =>
                r.logicalId.startsWith(USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_ALARM_ID)
            )
        ).toHaveLength(0);
        expect(metricsTable(s).properties.StreamSpecification).toEqual({
            StreamViewType: "NEW_IMAGE",
        });
    });

    test("without OpenSearch there is no sync function and no mapping", () => {
        const s = synthTemplate("commercial", {
            mutateKey: "usageMetricsIndexSync-noOpenSearch",
            mutate: (c) => {
                c.app.openSearch.useServerless.enabled = false;
                c.app.openSearch.useProvisioned.enabled = false;
            },
        });
        expect(syncFunctions(s)).toHaveLength(0);
        expect(syncMappings(s)).toHaveLength(0);
        expect(
            s.where("AWS::CloudWatch::Alarm", (r) =>
                r.logicalId.startsWith(USAGE_METRICS_INDEX_SYNC_ITERATOR_AGE_ALARM_ID)
            )
        ).toHaveLength(0);
    });
});
