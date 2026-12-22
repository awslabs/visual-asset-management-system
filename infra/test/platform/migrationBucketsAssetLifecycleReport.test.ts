/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The v2.6 to v2.7 migration's `bucketsAndAssetLifecycleReport` step (issues #1769, #1685, #1986, #2152, #1385).
 *
 * A report-only step: it lists disconnected bucket registrations (with their databases and asset counts),
 * the Lambda functions VAMS created for pipelines, empty assets created for root files, asset IDs with control
 * characters and, on request, orphan folders. It writes no table row and no Amazon S3 object, and a repeat run
 * gives the same report. The real module runs against fake tables, S3 and Lambda
 * (fixtures/bucketsAssetLifecycleReportHarness.py, standard library only).
 */

import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { spawnSync } from "child_process";

const REPO_ROOT = path.join(__dirname, "..", "..", "..");
const UPGRADE_DIR = path.join(REPO_ROOT, "infra/deploymentDataMigration/v2.6_to_v2.7/upgrade");
const HARNESS = path.join(__dirname, "fixtures", "bucketsAssetLifecycleReportHarness.py");

interface Line {
    kind: string;
    [field: string]: unknown;
}
interface Run {
    counts: Record<string, number>;
    errors: number;
    lines: Line[];
    exit: number;
    summary: string[];
    s3Writes: unknown[];
    scans: string[];
    cloudFormationCalls: string[];
}
let results: { first: Run; second: Run; withOrphans: Run };

beforeAll(() => {
    const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "lifecycle-report-"));
    const run = spawnSync("python3", [HARNESS, UPGRADE_DIR, scratch], { encoding: "utf8" });
    fs.rmSync(scratch, { recursive: true, force: true });
    if (run.status !== 0) {
        throw new Error(`harness failed: ${run.stderr}`);
    }
    results = JSON.parse(run.stdout);
});

const of = (run: Run, kind: string) => run.lines.filter((l) => l.kind === kind);

describe("bucketsAndAssetLifecycleReport", () => {
    test("lists a registration that left the configuration with its databases and asset counts", () => {
        const [row] = of(results.first, "disconnectedRegistration");
        expect(results.first.counts.disconnectedRegistration).toBe(1);
        expect(row).toMatchObject({
            bucketId: "id-gone",
            bucketName: "ext",
            prefix: "old/",
            databases: ["db1"],
            liveAssets: 1,
            archivedAssets: 1,
        });
    });

    test("lists the Lambda functions VAMS created, with their state, and no other pipeline", () => {
        const rows = of(results.first, "pipelineFunction");
        expect(rows.map((r) => r.function).sort()).toEqual(["vams-fn-gone", "vams-fn-made"]);
        expect(rows.find((r) => r.function === "vams-fn-made")).toMatchObject({
            archived: false,
            exists: true,
            tagged: true,
        });
        expect(rows.find((r) => r.function === "vams-fn-gone")).toMatchObject({
            archived: true,
            exists: false,
            tagged: false,
        });
    });

    test("finds the empty asset made for a root file, and not an asset that holds files", () => {
        const rows = of(results.first, "emptyRootFileAsset");
        expect(rows.map((r) => r.assetId).sort()).toEqual(["'root.glb'", "'slashes'"]);
    });

    test("probes the exact stored location for the root file, keeping its other trailing slashes", () => {
        const rows = of(results.first, "emptyRootFileAsset");
        expect(rows.find((r) => r.assetId === "'slashes'")).toMatchObject({
            location: "team/slashes//",
        });
    });

    test("finds an asset ID with a control character, shown escaped", () => {
        const rows = of(results.first, "nonPrintableAssetId");
        expect(rows).toHaveLength(1);
        expect(String(rows[0].assetId)).toContain("\\t");
    });

    test("lists orphan folders only on request, and not a folder an asset names", () => {
        expect(results.first.counts.orphanFolder).toBe(0);
        const rows = of(results.withOrphans, "orphanFolder");
        expect(rows.map((r) => r.folder)).toEqual(["team/orphan/"]);
    });

    test("writes nothing, reads each table once, and a repeat gives the same report", () => {
        expect(results.first.s3Writes).toEqual([]);
        // Each table is scanned once, in pages of two rows
        expect(results.first.scans.sort()).toEqual(["a", "a", "a", "b", "b", "d", "p", "p"]);
        expect(results.second.lines).toEqual(results.first.lines);
        expect(results.first.exit).toBe(0);
    });

    test("reads AWS CloudFormation only when some asset's location is under temp-uploads/", () => {
        expect(results.first.counts.stagingPrefixAsset).toBe(0);
        expect(results.first.cloudFormationCalls).toEqual([]);
        expect(results.withOrphans.cloudFormationCalls).toEqual([]);
    });
});
