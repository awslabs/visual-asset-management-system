/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The health alarms of the run-time ingest (#1735) sum the counts the backend writes, so their values are
 * pinned to the backend's own constants here (no synth; runtimeBucketIngest.test.ts checks the alarms in the
 * templates):
 * - `UnreadableIndexerMessages` (backend common/indexerEvents.py, namespace `VAMS/Indexing`): one `Consumer`
 *   value per module that declares `UNREADABLE_CONSUMER`, every one of them;
 * - `RuntimeBucketRules` (handlers/buckets/runtimeBucketRules.py, namespace `VAMS/BucketSync`, dimension
 *   `Reason`): every reason but `ruleUpdated`, the one that is not a problem;
 * - bucket sync's `RecordsDropped` reasons (common/runtimeBucketEvents.py) are designed outcomes and get no
 *   alarm: a new reason fails here until it is placed.
 */

import * as fs from "fs";
import * as path from "path";
import { RUNTIME_BUCKET_HEALTH_ALARMS } from "../../lib/nestedStacks/storage/runtimeBucketIngest";

const BACKEND = path.join(__dirname, "..", "..", "..", "backend", "backend");
const read = (relative: string): string => fs.readFileSync(path.join(BACKEND, relative), "utf8");
const constant = (source: string, name: string): string => {
    const found = source.match(new RegExp(`^${name} = "([^"]+)"`, "m"));
    if (!found) throw new Error(`${name} not found`);
    return found[1];
};
const pythonFiles = (dir: string): string[] =>
    fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) return entry.name === "__pycache__" ? [] : pythonFiles(full);
        return entry.name.endsWith(".py") ? [full] : [];
    });
const alarm = (metricName: string) => {
    const found = RUNTIME_BUCKET_HEALTH_ALARMS.find((a) => a.metricName === metricName);
    if (!found) throw new Error(`no alarm for ${metricName}`);
    return found;
};

describe("the run-time ingest health alarms sum the backend's counts", () => {
    test("UnreadableIndexerMessages: every consumer that counts it", () => {
        const source = read("common/indexerEvents.py");
        const health = alarm(constant(source, "UNREADABLE_METRIC"));
        expect(health.namespace).toBe(constant(source, "METRIC_NAMESPACE"));
        expect(health.dimension).toBe(constant(source, "METRIC_CONSUMER_DIMENSION"));
        expect(constant(source, "METRIC_DEPLOYMENT_DIMENSION")).toBe("Deployment");
        const consumers = pythonFiles(BACKEND)
            .map((file) => fs.readFileSync(file, "utf8").match(/^UNREADABLE_CONSUMER = "([^"]+)"/m))
            .filter((found): found is RegExpMatchArray => found !== null)
            .map((found) => found[1]);
        expect(consumers.length).toBeGreaterThan(0);
        expect([...health.values].sort()).toEqual([...new Set(consumers)].sort());
    });

    test("RuntimeBucketRules: every problem reason of the rules reconcile", () => {
        const rules = read("handlers/buckets/runtimeBucketRules.py");
        const tags = read("common/vamsObjectTags.py");
        const health = alarm(constant(rules, "METRIC"));
        expect(health.namespace).toBe(constant(tags, "METRIC_NAMESPACE"));
        expect(health.dimension).toBe(constant(tags, "METRIC_DIMENSION"));
        expect(constant(tags, "METRIC_DEPLOYMENT_DIMENSION")).toBe("Deployment");
        const reasons = [...rules.matchAll(/^REASON_[A-Z_]+ = "([^"]+)"/gm)].map((m) => m[1]);
        expect(reasons).toContain("ruleUpdated");
        expect([...health.values].sort()).toEqual(
            reasons.filter((r) => r !== "ruleUpdated").sort()
        );
    });

    test("RecordsDropped: every reason is a designed outcome, with no alarm", () => {
        const events = read("common/runtimeBucketEvents.py");
        expect(constant(events, "DROPPED_METRIC")).toBe("RecordsDropped");
        const reasons = [...events.matchAll(/^DROP_[A-Z_]+ = "([^"]+)"/gm)].map((m) => m[1]);
        expect(reasons.sort()).toEqual(
            [
                // A registration that is not active: pending (its validation probe), disabled, deleted or retired.
                "pending",
                "disabled",
                "deleted",
                "retired",
                // The other ingest path's records while a registration moves between the two.
                "staticRegistration",
                "runtimeRegistration",
                "otherIngestPath",
                // The validation's own test object, recorded on the registration row.
                "validationProbe",
                // An object of a listed bucket outside every registered prefix (a shared bucket).
                "noRegistration",
            ].sort()
        );
        expect(RUNTIME_BUCKET_HEALTH_ALARMS.map((a) => a.metricName)).not.toContain(
            "RecordsDropped"
        );
    });
});
