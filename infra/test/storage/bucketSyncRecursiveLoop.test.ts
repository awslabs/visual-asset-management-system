/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Neither bucket-sync function opts out of Lambda recursive-loop detection, and every dead-letter queue
 * on the path from an S3 event to the search index is alarmed: both bucket-sync directions and both
 * indexers, and with vector search on the vector indexer, the `vector.embedding.ready` rule target, the
 * system-workflow launcher and the vector reindexer's asynchronous continuations. A dropped create
 * leaves a file missing from search; a dropped delete leaves a stale search entry; a dropped reindex
 * continuation stops the rebuild part-way.
 *
 * Bucket sync writes no object back to the bucket that triggers it (it tags the synced version, and no
 * bucket notification subscribes to tagging events), so both directions keep the detection on in every
 * partition.
 *
 * The two vector functions that continue their own work opt out: the vector reindexer continues a
 * run by asynchronous self-invocation every 15-minute window, and the vector indexer continues an asset-
 * or file-wide rule by sending a `vector.indexer.continue` message to the queue it consumes. The detection
 * would stop either chain after about 16 hops. Each handler caps its chain itself (`MAX_RUN_INVOCATIONS`,
 * `MAX_CONTINUATION_HOPS`). Same partition rule; vector search ships on only in the commercial template,
 * so the GovCloud branch is reached by mutation below.
 *
 * The compliance job Lambda opts out too, in the same partitions: a deleted database's compliance
 * move and a database binding change applied in the background continue themselves on its queue, one
 * message per run, for as many runs as the database's size needs (D161), each job stopped by its own
 * run limit instead. The compliance trigger, which evaluates the jobs' evaluations, keeps the default
 * in every partition, as does every other function.
 */

import * as Config from "../../config/config";
import { Resource, SynthResult, synthTemplate, TemplateName } from "../support/templateSynth";
import { assetDataCatalogSynth } from "../addon/assetDataCatalog/support/assetDataCatalogSynth";

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];

const CREATED_HANDLER = "handlers.indexing.sqsBucketSync.lambda_handler_created";
const DELETED_HANDLER = "handlers.indexing.sqsBucketSync.lambda_handler_deleted";
const REINDEXER_HANDLER = "handlers.osVectorSearch.vectorReindexer.lambda_handler";
const INDEXER_HANDLER = "handlers.osVectorSearch.vectorIndexer.lambda_handler";
const LAUNCHER_HANDLER = "handlers.osVectorSearch.systemWorkflowLauncher.lambda_handler";
/** The vector functions that continue their own work (the launcher by sending a waiting launch back). */
const VECTOR_SELF_CONTINUING_HANDLERS = [REINDEXER_HANDLER, INDEXER_HANDLER, LAUNCHER_HANDLER];
const COMPLIANCE_TRIGGER_HANDLER = "handlers.compliance.complianceTrigger.lambda_handler";
const COMPLIANCE_JOBS_HANDLER = "handlers.compliance.complianceJobs.lambda_handler";
// The Asset Data Catalog add-on is off in every shipped template; the recursive-loop cell below turns it
// on so its functions are checked. Its launcher re-sends to its own
// queue and its sweep invokes itself, so both opt out where the partition has detection; the add-on's
// own test (assetDataCatalogStackFunctions.test.ts) pins which functions do and which do not.
const ADDON_SELF_CONTINUING_HANDLERS = [
    "handlers.addon.assetDataCatalog.catalogLauncher.lambda_handler",
    "handlers.addon.assetDataCatalog.assetDataCatalogReconcileSweep.lambda_handler",
];
/** The functions that opt out of recursive-loop detection where the partition has it. */
const OPTED_OUT = new Set([
    COMPLIANCE_JOBS_HANDLER,
    ...VECTOR_SELF_CONTINUING_HANDLERS,
    ...ADDON_SELF_CONTINUING_HANDLERS,
]);

/** An opted-out function's `RecursiveLoop` per template: `Allow` where the partition has detection. */
const EXPECTED_RECURSIVE_LOOP: Record<TemplateName, "Allow" | undefined> = {
    commercial: "Allow",
    eusovereign: "Allow",
    govcloud: undefined,
};

function functionsWithHandler(synth: SynthResult, handler: string): Resource[] {
    return synth.where("AWS::Lambda::Function", (r) => r.properties.Handler === handler);
}

interface AlarmedDlq {
    prefix: string;
    alarmName: (t: TemplateName) => RegExp;
    /** Templates that emit the queue; every template when absent. */
    templates?: TemplateName[];
}

/**
 * Every alarmed dead-letter queue, by logical-id prefix, with the alarm-name suffix it carries. The
 * bucket-sync DLQs are per registered bucket and carry its queue index; the indexer DLQs and the large
 * object copy reconcile DLQ are one each.
 * The vector search DLQs (the vector indexer's, the `vector.embedding.ready` rule target's, the
 * system-workflow launcher's and the reindexer's asynchronous-invocation DLQ, whose message is a reindex
 * run that stopped part-way) carry the same alarm; only the commercial template ships vector search on,
 * and the GovCloud construct branch is checked below.
 */
const ALARMED_DLQS: AlarmedDlq[] = [
    {
        prefix: "bucketSyncCreatedDLQ",
        alarmName: (t) => new RegExp(`-t1-${t}-bucketSyncCreatedDLQ--\\d+$`),
    },
    {
        prefix: "bucketSyncDeletedDLQ",
        alarmName: (t) => new RegExp(`-t1-${t}-bucketSyncDeletedDLQ--\\d+$`),
    },
    { prefix: "FileIndexerSqsDLQ", alarmName: (t) => new RegExp(`-t1-${t}-fileIndexerDLQ$`) },
    { prefix: "AssetIndexerSqsDLQ", alarmName: (t) => new RegExp(`-t1-${t}-assetIndexerDLQ$`) },
    {
        prefix: "VectorIndexingVectorIndexerDLQ",
        alarmName: (t) => new RegExp(`-t1-${t}-vectorIndexerDLQ$`),
        templates: ["commercial"],
    },
    {
        prefix: "VectorIndexingVectorEmbeddingReadyRuleDLQ",
        alarmName: (t) => new RegExp(`-t1-${t}-vectorEmbeddingReadyRuleDLQ$`),
        templates: ["commercial"],
    },
    {
        prefix: "VectorIndexingSystemWorkflowLaunchDLQ", // pragma: allowlist secret - test fixture, an id or placeholder, not a credential
        alarmName: (t) => new RegExp(`-t1-${t}-systemWorkflowLaunchDLQ$`),
        templates: ["commercial"],
    },
    {
        prefix: "VectorIndexingVectorReindexerAsyncDLQ",
        alarmName: (t) => new RegExp(`-t1-${t}-vectorReindexerAsyncDLQ$`),
        templates: ["commercial"],
    },
    // The large object copy engine's reconcile requests (#1123): an ended copy whose job may still be
    // open. Its own pins are in test/workflows/largeObjectCopyEngine.test.ts.
    {
        prefix: "LargeObjectCopyReconcileDLQ",
        alarmName: (t) => new RegExp(`-t1-${t}-largeObjectCopyReconcileDLQ$`),
    },
];

/** The two vector search source queues, which stay unalarmed like every other source queue. */
const VECTOR_SOURCE_QUEUE_PREFIXES = [
    "VectorIndexingVectorIndexerQueue",
    "VectorIndexingSystemWorkflowLaunchQueue",
];

const VECTOR_DLQS = ALARMED_DLQS.filter((d) => d.prefix.startsWith("VectorIndexing"));

function alarmedIn(templateName: TemplateName): AlarmedDlq[] {
    return ALARMED_DLQS.filter((d) => !d.templates || d.templates.includes(templateName));
}

function dlqsWithPrefix(synth: SynthResult, prefix: string): Resource[] {
    return synth.ofType("AWS::SQS::Queue").filter((q) => q.logicalId.startsWith(prefix));
}

/** Alarms whose metric dimension names the given queue. */
function alarmsOn(synth: SynthResult, queue: Resource): Resource[] {
    return synth.where("AWS::CloudWatch::Alarm", (a) =>
        SynthResult.flatten(a.properties.Dimensions).includes(`\${${queue.logicalId}.QueueName}`)
    );
}

/** The depth alarm every alarmed DLQ carries: one message visible, no action. */
function expectDepthAlarm(alarm: Resource): void {
    const p = alarm.properties;
    expect(p.Namespace).toBe("AWS/SQS");
    expect(p.MetricName).toBe("ApproximateNumberOfMessagesVisible");
    expect(p.Statistic).toBe("Maximum");
    expect(p.Period).toBe(300);
    expect(p.Threshold).toBe(0);
    expect(p.ComparisonOperator).toBe("GreaterThanThreshold");
    expect(p.EvaluationPeriods).toBe(1);
    expect(p.TreatMissingData).toBe("notBreaching");
    expect(p.AlarmActions).toBeUndefined();
}

describe.each(TEMPLATES)("%s: bucket-sync recursive-loop setting", (templateName) => {
    let synth: SynthResult;

    beforeAll(() => {
        synth = assetDataCatalogSynth(templateName);
    });

    test("both bucket-sync directions emit functions", () => {
        // The control: every absence assertion below passes on a synth with no bucket-sync function.
        expect(functionsWithHandler(synth, CREATED_HANDLER).length).toBeGreaterThan(0);
        expect(functionsWithHandler(synth, DELETED_HANDLER).length).toBeGreaterThan(0);
    });

    test.each([CREATED_HANDLER, DELETED_HANDLER])(
        "%s keeps the detection on: no RecursiveLoop property",
        (handler) => {
            for (const fn of functionsWithHandler(synth, handler)) {
                expect("RecursiveLoop" in fn.properties).toBe(false);
            }
        }
    );

    test.each(VECTOR_SELF_CONTINUING_HANDLERS)(
        "%s allows recursion where it is deployed and the partition has detection",
        (handler) => {
            const fns = functionsWithHandler(synth, handler);
            // Only the commercial template ships vector search on.
            expect(fns).toHaveLength(templateName === "commercial" ? 1 : 0);
            for (const fn of fns) {
                expect(fn.properties.RecursiveLoop).toBe(EXPECTED_RECURSIVE_LOOP[templateName]);
            }
        }
    );

    test("the compliance job Lambda allows recursion in commercial and EU Sovereign only", () => {
        const jobs = functionsWithHandler(synth, COMPLIANCE_JOBS_HANDLER);
        expect(jobs).toHaveLength(1);
        expect(jobs[0].properties.RecursiveLoop).toBe(EXPECTED_RECURSIVE_LOOP[templateName]);
    });

    test("the compliance trigger keeps the detection on in every partition", () => {
        const triggers = functionsWithHandler(synth, COMPLIANCE_TRIGGER_HANDLER);
        expect(triggers).toHaveLength(1);
        expect(triggers[0].properties.RecursiveLoop).toBeUndefined();
    });

    test("no other function changes its recursive-loop setting", () => {
        const offenders = synth
            .ofType("AWS::Lambda::Function")
            .filter((fn) => !OPTED_OUT.has(fn.properties.Handler))
            .filter((fn) => fn.properties.RecursiveLoop !== undefined)
            .map((fn) => `${fn.stack}/${fn.logicalId}`);
        expect(synth.countOfType("AWS::Lambda::Function")).toBeGreaterThan(1);
        expect(offenders).toEqual([]);
    });
});

describe.each(TEMPLATES)("%s: bucket-sync and indexer DLQ alarms", (templateName) => {
    let synth: SynthResult;

    beforeAll(() => {
        synth = synthTemplate(templateName);
    });

    const alarmsFor = (queue: Resource): Resource[] => alarmsOn(synth, queue);

    test.each(alarmedIn(templateName))(
        "each $prefix has exactly one depth alarm above zero",
        ({ prefix }) => {
            const dlqs = dlqsWithPrefix(synth, prefix);
            expect(dlqs.length).toBeGreaterThan(0);
            for (const dlq of dlqs) {
                const alarms = alarmsFor(dlq);
                expect(alarms.length).toBe(1);
                expectDepthAlarm(alarms[0]);
            }
        }
    );

    test.each(alarmedIn(templateName))(
        "the $prefix alarm name carries the deployment",
        ({ prefix, alarmName }) => {
            const names = dlqsWithPrefix(synth, prefix)
                .flatMap((dlq) => alarmsFor(dlq))
                .map((a) => a.properties.AlarmName);
            expect(names.length).toBeGreaterThan(0);
            for (const name of names) {
                expect(name).toMatch(alarmName(templateName));
            }
        }
    );

    test("no other queue gains an alarm", () => {
        // Scope check: source queues and the DLQs outside the indexing path stay unalarmed.
        const alarmedIds = new Set(
            alarmedIn(templateName)
                .flatMap(({ prefix }) => dlqsWithPrefix(synth, prefix))
                .map((q) => q.logicalId)
        );
        const others = synth
            .ofType("AWS::SQS::Queue")
            .filter((q) => !alarmedIds.has(q.logicalId))
            // The bucket-sync rejected-record queue's alarm is pinned in
            // bucketSyncRejectedQueueAndIndexMarker.test.ts.
            .filter((q) => !q.logicalId.startsWith("bucketSyncRejectedQueue"))
            // The add-on's own dead-letter queue alarms are pinned in assetDataCatalogStackFunctions.test.ts.
            .filter((q) => !q.logicalId.startsWith("AssetDataCatalog"))
            // The trigger dispatch queue and its dead-letter queue carry their own alarms, pinned in
            // partition/eventSourceMappingGovCloudTags.test.ts.
            .filter((q) => !q.logicalId.startsWith("WorkflowTriggerDispatch"))
            .filter((q) => alarmsFor(q).length > 0)
            .map((q) => q.logicalId);
        expect(others).toEqual([]);
    });
});

describe("govcloud with vector search on: the vector DLQ alarms", () => {
    // No restricted template ships vector search on, so the construct's GovCloud branch is reached
    // through this mutation.
    let synth: SynthResult;

    beforeAll(() => {
        // The harness derives vectorIndexName from the embedding block after the mutator runs.
        synth = synthTemplate("govcloud", {
            mutateKey: "vectorGovcloudAlarms",
            mutate: (c: Config.Config) => {
                c.app.vectorSearch.enabled = true;
            },
        });
    });

    test.each(VECTOR_DLQS)("$prefix has one depth alarm named for the deployment", (dlqCase) => {
        const dlqs = dlqsWithPrefix(synth, dlqCase.prefix);
        expect(dlqs).toHaveLength(1);
        const alarms = alarmsOn(synth, dlqs[0]);
        expect(alarms).toHaveLength(1);
        expectDepthAlarm(alarms[0]);
        expect(alarms[0].properties.AlarmName).toMatch(dlqCase.alarmName("govcloud"));
    });

    test.each(VECTOR_SELF_CONTINUING_HANDLERS)(
        "%s omits RecursiveLoop in GovCloud, which has no detection",
        (handler) => {
            const fns = functionsWithHandler(synth, handler);
            expect(fns).toHaveLength(1);
            expect("RecursiveLoop" in fns[0].properties).toBe(false);
        }
    );

    test("the vector source queues stay unalarmed", () => {
        const vectorQueues = synth
            .ofType("AWS::SQS::Queue")
            .filter((q) => q.logicalId.startsWith("VectorIndexing"));
        const alarmedIds = new Set(
            VECTOR_DLQS.flatMap(({ prefix }) => dlqsWithPrefix(synth, prefix)).map(
                (q) => q.logicalId
            )
        );
        const unalarmedQueues = vectorQueues.filter((q) => !alarmedIds.has(q.logicalId));
        // Control: the four alarmed DLQs (the reindexer's async DLQ among them) and the two source
        // queues, which are the only vector queues left outside the alarmed list.
        expect(vectorQueues).toHaveLength(6);
        expect(alarmedIds.size).toBe(4);
        expect(
            unalarmedQueues
                .map((q) => VECTOR_SOURCE_QUEUE_PREFIXES.find((p) => q.logicalId.startsWith(p)))
                .sort()
        ).toEqual([...VECTOR_SOURCE_QUEUE_PREFIXES].sort());
        expect(
            unalarmedQueues.filter((q) => alarmsOn(synth, q).length > 0).map((q) => q.logicalId)
        ).toEqual([]);
    });
});
