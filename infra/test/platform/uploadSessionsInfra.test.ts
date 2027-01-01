/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Resumable upload sessions (app.uploadSessions, #1528) in the synthesized templates.
 *
 * With `enabled` (the default): the files table (PK uploadId, SK fileId, TTL expiresAt, a stream with the
 * old image, no GSIs, retained), the finaliser queue with its dead-letter queue and the stream cleanup
 * dead-letter queue (encrypted, TLS only), three alarms, the table's SSM name and the UPLOADSESSIONS
 * switch. With `enabled: false`: none of those, and the asset bucket lifecycle rules are unchanged.
 * Lifecycle rules follow expiryDays in both cases; at the default they equal today's values. Every cell
 * is checked for a dependency cycle and for CDK Nag findings.
 */

import {
    SynthResult,
    TemplateName,
    buildTemplateConfig,
    synthTemplate,
} from "../support/templateSynth";
import * as Config from "../../config/config";
import { VAMS_APP_FEATURES } from "../../common/vamsAppFeatures";
import { RESOURCE_PARAM_KEYS } from "../../common/resourceParamKeys";
import {
    UPLOAD_SESSION_FINALISER_MAX_RECEIVE_COUNT,
    UPLOAD_SESSION_FINALISER_MAX_AGE_ALARM_MINUTES,
    uploadSessionFinaliserQueueName,
} from "../../lib/nestedStacks/apiLambda/constructs/uploadSessionQueues";

jest.setTimeout(900_000);

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];
const QUEUE_PREFIXES = [
    "UploadSessionFinaliserQueue",
    "UploadSessionFinaliserDLQ",
    "UploadSessionStreamCleanupDLQ",
];

const off = (c: any) => {
    c.app.uploadSessions.enabled = false;
};
const synthOn = (name: TemplateName): SynthResult => synthTemplate(name, { nag: true });
const synthOff = (name: TemplateName): SynthResult =>
    synthTemplate(name, { mutate: off, mutateKey: "upload-sessions-off", nag: true });
const synthDays = (name: TemplateName, days: number): SynthResult =>
    synthTemplate(name, {
        mutate: (c) => {
            c.app.uploadSessions.expiryDays = days;
        },
        mutateKey: `upload-sessions-days-${days}`,
        nag: true,
    });
const synthKms = (on: boolean): SynthResult =>
    synthTemplate("commercial", {
        mutate: (c) => {
            c.app.useKmsCmkEncryption.enabled = on;
        },
        mutateKey: `upload-sessions-kms-${on}`,
        nag: true,
    });

function filesTables(synth: SynthResult) {
    return synth.where(
        "AWS::DynamoDB::Table",
        (r) =>
            r.properties.KeySchema?.[0]?.AttributeName === "uploadId" &&
            !!r.properties.StreamSpecification
    );
}

function queuesByLogicalPrefix(synth: SynthResult, prefix: string) {
    return synth.where("AWS::SQS::Queue", (r) => r.logicalId.startsWith(prefix));
}

function alarmsNamed(synth: SynthResult, needle: string) {
    return synth.where("AWS::CloudWatch::Alarm", (r) =>
        JSON.stringify(r.properties.AlarmName).includes(needle)
    );
}

/** A dependency cycle among the resources of one template (Ref, GetAtt, Sub and DependsOn edges), or []. */
function findCycle(template: any): string[] {
    const resources: Record<string, any> = template.Resources ?? {};
    const ids = new Set(Object.keys(resources));
    const edges = new Map<string, Set<string>>();
    const collect = (value: any, into: Set<string>) => {
        if (Array.isArray(value)) {
            value.forEach((v) => collect(v, into));
        } else if (value && typeof value === "object") {
            for (const [k, v] of Object.entries(value)) {
                if (k === "Ref" && typeof v === "string" && ids.has(v)) into.add(v);
                else if (k === "Fn::GetAtt") {
                    const target = Array.isArray(v) ? v[0] : String(v).split(".")[0];
                    if (ids.has(target)) into.add(target);
                } else if (k === "Fn::Sub") {
                    const text = Array.isArray(v) ? v[0] : v;
                    for (const m of String(text).matchAll(/\$\{([A-Za-z0-9]+)(?:\.[^}]*)?\}/g)) {
                        if (ids.has(m[1])) into.add(m[1]);
                    }
                    collect(v, into);
                } else if (k === "DependsOn") {
                    for (const d of Array.isArray(v) ? v : [v])
                        if (ids.has(d as string)) into.add(d as string);
                } else collect(v, into);
            }
        }
    };
    for (const [id, body] of Object.entries(resources)) {
        const set = new Set<string>();
        collect(body, set);
        set.delete(id);
        edges.set(id, set);
    }
    const state = new Map<string, number>();
    const stack: string[] = [];
    const visit = (id: string): string[] => {
        state.set(id, 1);
        stack.push(id);
        for (const next of edges.get(id) ?? []) {
            if (state.get(next) === 1) return [...stack.slice(stack.indexOf(next)), next];
            if (!state.has(next)) {
                const found = visit(next);
                if (found.length) return found;
            }
        }
        stack.pop();
        state.set(id, 2);
        return [];
    };
    for (const id of ids) {
        if (!state.has(id)) {
            const found = visit(id);
            if (found.length) return found;
        }
    }
    return [];
}

/**
 * CDK Nag findings other than AwsSolutions-COG8 (the Cognito plus tier), which the GovCloud and EU
 * Sovereign templates raise on the user pool whatever this feature does (it is the same on a base commit).
 */
function nagFindings(synth: SynthResult) {
    return synth.errors.filter((e) => !/AwsSolutions-COG8/.test(e.message));
}

function expectNoCycles(synth: SynthResult) {
    for (const [stack, template] of Object.entries(synth.templates)) {
        expect({ stack, cycle: findCycle(template) }).toEqual({ stack, cycle: [] });
    }
}

function lifecycleRulesOfAssetBucket(synth: SynthResult): any[] {
    const buckets = synth.where(
        "AWS::S3::Bucket",
        (r) =>
            /^AssetBucket/.test(r.logicalId) &&
            (r.properties.LifecycleConfiguration?.Rules ?? []).some(
                (rule: any) => rule.Prefix === Config.UPLOAD_STAGING_PREFIX
            )
    );
    expect(buckets).toHaveLength(1);
    return buckets[0].properties.LifecycleConfiguration.Rules;
}

function abortAndStagedDays(rules: any[]): { abort: number; staged: number } {
    const abort = rules.find((r) => r.AbortIncompleteMultipartUpload && !r.Prefix);
    const staged = rules.find(
        (r) => r.Prefix === Config.UPLOAD_STAGING_PREFIX && r.ExpirationInDays
    );
    return {
        abort: abort.AbortIncompleteMultipartUpload.DaysAfterInitiation,
        staged: staged.ExpirationInDays,
    };
}

describe.each(TEMPLATES)("upload sessions enabled (%s)", (name) => {
    let synth: SynthResult;
    beforeAll(() => {
        synth = synthOn(name);
    });

    test("the files table has the key schema, TTL, old-image stream, no GSIs and is retained", () => {
        const tables = filesTables(synth);
        expect(tables).toHaveLength(1);
        const table = tables[0];
        expect(table.properties.KeySchema).toEqual([
            { AttributeName: "uploadId", KeyType: "HASH" },
            { AttributeName: "fileId", KeyType: "RANGE" },
        ]);
        expect(table.properties.TimeToLiveSpecification).toEqual({
            AttributeName: "expiresAt",
            Enabled: true,
        });
        expect(table.properties.StreamSpecification).toEqual({ StreamViewType: "OLD_IMAGE" });
        expect(table.properties.GlobalSecondaryIndexes).toBeUndefined();
        expect(table.properties.BillingMode).toBe("PAY_PER_REQUEST");
        expect(table.raw.DeletionPolicy).toBe("Retain");
        expect(table.raw.UpdateReplacePolicy).toBe("Retain");
        expect(table.properties.TableName).toBeUndefined();
    });

    test("the table name is published under its resource-name key", () => {
        expect(RESOURCE_PARAM_KEYS.dynamoTables.uploadSessionFilesStorage).toBe(
            "dynamoTables/uploadSessionFilesStorage"
        );
        expect(synth.grep("uploadSessionFilesStorage").length).toBeGreaterThanOrEqual(1);
    });

    test("the storage stack exports only the files table name and its stream ARN for sessions", () => {
        // The storage stack's Outputs are near the ceiling in apiStackCeilings.test.ts. Upload sessions add two:
        // the files table name (its Ref, also its SSM name) and the table's stream ARN (the cleanup mapping's
        // source, which no other value gives). The table ARN is built from the name where it is read, and the
        // queues are built in ApiBuilder3, so neither the ARN nor any queue is an Output.
        const outputs = Object.entries(synth.templates)
            .filter(([n]) => /StorageResourcesBuilder/.test(n))
            .flatMap(([, t]) => Object.keys((t as { Outputs?: object }).Outputs ?? {}));
        // Once the later slices read them; until then this slice adds none.
        expect(outputs.filter((k) => /UploadSession/.test(k)).length).toBeLessThanOrEqual(2);
        expect(
            outputs.filter(
                (k) =>
                    /UploadSession/.test(k) &&
                    !/UploadSessionFilesStorageTable[0-9A-F]{8}(Ref|StreamArn)$/.test(k)
            )
        ).toEqual([]);
    });

    test("the queues and their alarms are in ApiBuilder3, none in the storage stack", () => {
        const where = (type: string, match: (r: any) => boolean) =>
            synth.where(type, match).map((r) => r.stack);
        const queueStacks = QUEUE_PREFIXES.flatMap((p) =>
            where("AWS::SQS::Queue", (r) => r.logicalId.startsWith(p))
        );
        expect(queueStacks).toHaveLength(3);
        for (const stack of queueStacks) expect(stack).toMatch(/ApiBuilder3/);
        const alarmStacks = where("AWS::CloudWatch::Alarm", (r) =>
            JSON.stringify(r.properties.AlarmName).includes("uploadSession")
        );
        expect(alarmStacks.length).toBeGreaterThanOrEqual(3);
        for (const stack of alarmStacks) expect(stack).not.toMatch(/StorageResourcesBuilder/);
    });

    test("the finaliser queue has its fixed name", () => {
        const main = queuesByLogicalPrefix(synth, "UploadSessionFinaliserQueue")[0];
        expect(main.properties.QueueName).toBe(
            uploadSessionFinaliserQueueName(buildTemplateConfig(name))
        );
    });

    test("the finaliser queue name stays within 80 characters for any base stack name and is stable", () => {
        const nameFor = (base: string) =>
            uploadSessionFinaliserQueueName(
                buildTemplateConfig(name, (c) => {
                    c.app.baseStackName = base;
                })
            );
        const shortest = nameFor("a");
        const longA = nameFor("x".repeat(60) + "-a");
        const longB = nameFor("x".repeat(60) + "-b");
        for (const queueName of [shortest, longA, longB]) {
            expect(queueName.length).toBeLessThanOrEqual(80);
            expect(queueName).toMatch(/^[A-Za-z0-9_-]+-uploadSessionFinaliser$/);
        }
        // Two long names that share the readable prefix still differ (the hash covers the full name).
        expect(longA).not.toBe(longB);
        expect(nameFor("x".repeat(60) + "-a")).toBe(longA);
    });

    test("a very long baseStackName synthesizes a finaliser queue with a bounded name", () => {
        const longSynth = synthTemplate(name, {
            mutate: (c) => {
                c.app.baseStackName = "long-base-stack-name-".repeat(4) + "end";
            },
            mutateKey: "upload-sessions-long-base-name",
        });
        const main = queuesByLogicalPrefix(longSynth, "UploadSessionFinaliserQueue")[0];
        expect(main.properties.QueueName.length).toBeLessThanOrEqual(80);
    });

    test("the finaliser queue, its dead-letter queue and the cleanup dead-letter queue exist", () => {
        const [main, dlq, cleanupDlq] = QUEUE_PREFIXES.map((p) => queuesByLogicalPrefix(synth, p));
        expect([main.length, dlq.length, cleanupDlq.length]).toEqual([1, 1, 1]);
        expect(main[0].properties.VisibilityTimeout).toBe(1800);
        expect(main[0].properties.MessageRetentionPeriod).toBe(4 * 24 * 3600);
        // SQS ages a message from its first enqueue, so each dead-letter queue must outlive the source queue.
        expect(dlq[0].properties.MessageRetentionPeriod).toBe(14 * 24 * 3600);
        expect(dlq[0].properties.MessageRetentionPeriod).toBeGreaterThan(
            main[0].properties.MessageRetentionPeriod
        );
        expect(main[0].properties.RedrivePolicy.maxReceiveCount).toBe(
            UPLOAD_SESSION_FINALISER_MAX_RECEIVE_COUNT
        );
        expect(JSON.stringify(main[0].properties.RedrivePolicy.deadLetterTargetArn)).toContain(
            dlq[0].logicalId
        );
        for (const q of [main[0], dlq[0], cleanupDlq[0]]) {
            expect(
                q.properties.SqsManagedSseEnabled === true || !!q.properties.KmsMasterKeyId
            ).toBe(true);
        }
    });

    test("each queue refuses a request that does not use TLS and allows no other principal", () => {
        const policies = synth.ofType("AWS::SQS::QueuePolicy");
        for (const p of QUEUE_PREFIXES) {
            const q = queuesByLogicalPrefix(synth, p)[0];
            const policy = policies.find((x) =>
                JSON.stringify(x.properties.Queues).includes(q.logicalId)
            );
            expect(policy).toBeDefined();
            expect(JSON.stringify(policy!.properties.PolicyDocument)).toContain(
                "aws:SecureTransport"
            );
            const allows = policy!.properties.PolicyDocument.Statement.filter(
                (s: any) => s.Effect === "Allow"
            );
            expect(allows).toEqual([]);
        }
    });

    test("three alarms watch the queues", () => {
        const dlq = alarmsNamed(synth, "uploadSessionFinaliserDeadLetters");
        const age = alarmsNamed(synth, "uploadSessionFinaliserBacklogAge");
        const cleanup = alarmsNamed(synth, "uploadSessionStreamCleanupDeadLetters");
        expect([dlq.length, age.length, cleanup.length]).toEqual([1, 1, 1]);
        expect(dlq[0].properties.MetricName).toBe("ApproximateNumberOfMessagesVisible");
        expect(dlq[0].properties.Threshold).toBe(0);
        expect(age[0].properties.MetricName).toBe("ApproximateAgeOfOldestMessage");
        expect(age[0].properties.Threshold).toBe(
            UPLOAD_SESSION_FINALISER_MAX_AGE_ALARM_MINUTES * 60
        );
        expect(cleanup[0].properties.MetricName).toBe("ApproximateNumberOfMessagesVisible");
        for (const a of [dlq[0], age[0], cleanup[0]]) {
            expect(a.properties.ComparisonOperator).toBe("GreaterThanThreshold");
            expect(a.properties.TreatMissingData).toBe("notBreaching");
        }
    });

    test("the alarm names are new, so the move from the storage stack cannot collide", () => {
        // CloudFormation deletes the storage stack's old alarms only in the cleanup of the deploy that creates
        // these, so the new alarms must not reuse the old names (FinaliserDLQ, FinaliserQueueAge, StreamCleanupDLQ).
        const names = synth
            .where("AWS::CloudWatch::Alarm", (r) =>
                JSON.stringify(r.properties.AlarmName).includes("uploadSession")
            )
            .map((r) => JSON.stringify(r.properties.AlarmName));
        for (const old of ["FinaliserDLQ", "FinaliserQueueAge", "StreamCleanupDLQ"]) {
            expect(names.filter((n) => n.includes(`uploadSession${old}`))).toEqual([]);
        }
    });

    test("the feature list carries UPLOADSESSIONS", () => {
        expect(synth.grep(VAMS_APP_FEATURES.UPLOADSESSIONS).length).toBeGreaterThan(0);
    });

    test("the service and the stream cleanup function exist once each, with their event source", () => {
        const handlers = synth
            .ofType("AWS::Lambda::Function")
            .map((r) => String(r.properties.Handler))
            .filter((h) => /uploadSession/i.test(h))
            .sort();
        expect(handlers).toEqual([
            "handlers.assets.uploadSessionCleanup.lambda_handler",
            "handlers.assets.uploadSessionFinaliser.lambda_handler",
            "handlers.assets.uploadSessionService.lambda_handler",
        ]);
        expect(
            synth
                .ofType("AWS::Lambda::EventSourceMapping")
                .filter((r) => JSON.stringify(r.raw).includes("UploadSessionFilesStorageTable"))
        ).toHaveLength(1);
    });

    test("at the default expiry the asset bucket lifecycle is today's", () => {
        expect(abortAndStagedDays(lifecycleRulesOfAssetBucket(synth))).toEqual({
            abort: 7,
            staged: 30,
        });
    });

    test("no template has a dependency cycle", () => {
        expectNoCycles(synth);
    });

    test("CDK Nag reports nothing", () => {
        expect(nagFindings(synth)).toEqual([]);
    });
});

describe.each(TEMPLATES)("upload sessions disabled (%s)", (name) => {
    let synth: SynthResult;
    beforeAll(() => {
        synth = synthOff(name);
    });

    test("the files table stays in the stack, so its name is stable across off and on", () => {
        // A table that left the template with the switch would be orphaned and a new one created when the
        // switch came back, leaving open sessions without file rows.
        const tables = filesTables(synth);
        expect(tables).toHaveLength(1);
        expect(tables[0].logicalId).toMatch(/^UploadSessionFilesStorageTable[0-9A-F]{8}$/);
        // Built in the second storage stack (#3122): the table shipped in no release, so it is not in Storage.
        expect(tables[0].stack).toContain("StorageResourcesBuilder2");
        expect(tables[0].raw.DeletionPolicy).toBe("Retain");
        expect(tables[0].raw.UpdateReplacePolicy).toBe("Retain");
        expect(tables[0].properties.BillingMode).toBe("PAY_PER_REQUEST");
    });

    test("no queue, alarm, SSM name or switch", () => {
        expect(
            synth.where("AWS::SQS::Queue", (r) => r.logicalId.startsWith("UploadSession"))
        ).toEqual([]);
        expect(alarmsNamed(synth, "uploadSession")).toEqual([]);
        expect(synth.grep("uploadSessionFilesStorage")).toEqual([]);
        expect(synth.grep(VAMS_APP_FEATURES.UPLOADSESSIONS)).toEqual([]);
    });

    test("the asset bucket lifecycle keeps today's values", () => {
        expect(abortAndStagedDays(lifecycleRulesOfAssetBucket(synth))).toEqual({
            abort: 7,
            staged: 30,
        });
    });

    test("no dependency cycle and no CDK Nag finding", () => {
        expectNoCycles(synth);
        expect(nagFindings(synth)).toEqual([]);
    });
});

describe("expiryDays drives the lifecycle rules", () => {
    test.each([
        [1, 7, 30],
        [24, 24, 31],
        [30, 30, 37],
    ])("expiryDays %i: abort %i days, staged expiry %i days", (days, abort, staged) => {
        const synth = synthDays("commercial", days);
        expect(abortAndStagedDays(lifecycleRulesOfAssetBucket(synth))).toEqual({ abort, staged });
        // One constant drives the record expiry and the rule.
        expect(abort).toBe(Config.uploadSessionsMultipartAbortDays(days));
        expect(staged).toBe(Config.uploadSessionsStagedExpiryDays(days));
        expect(staged).toBeGreaterThanOrEqual(days + Config.UPLOAD_SESSIONS_TTL_GRACE_DAYS);
    });
});

describe("encryption", () => {
    test("with a customer managed key, the table and every queue use it", () => {
        const synth = synthKms(true);
        const table = filesTables(synth)[0];
        expect(table.properties.SSESpecification).toMatchObject({
            SSEEnabled: true,
            SSEType: "KMS",
        });
        for (const p of QUEUE_PREFIXES) {
            expect(queuesByLogicalPrefix(synth, p)[0].properties.KmsMasterKeyId).toBeDefined();
        }
        expect(nagFindings(synth)).toEqual([]);
        expectNoCycles(synth);
    });

    test("without it, the table uses the default key and the queues SQS-managed encryption", () => {
        const synth = synthKms(false);
        const table = filesTables(synth)[0];
        expect(table.properties.SSESpecification?.SSEType).not.toBe("KMS");
        for (const p of QUEUE_PREFIXES) {
            expect(queuesByLogicalPrefix(synth, p)[0].properties.SqsManagedSseEnabled).toBe(true);
        }
    });
});
