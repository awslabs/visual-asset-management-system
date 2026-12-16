/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The v2.6 to v2.7 migration's `bucketRegistrationLayouts` step (issue #1979).
 *
 * From v2.7 each asset bucket registration stores the folder layout of its new assets (`assetLayout`), and a
 * row from an earlier version, which stores none, is `{assetId}`. The step reports every registration with its
 * stored layout and stamps `{assetId}` where it is missing, conditional on it still being absent, and writes
 * nothing else. The real step and the real main() run here against a fake S3 asset buckets table
 * (fixtures/bucketRegistrationLayoutsHarness.py, standard library only).
 */

import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { spawnSync } from "child_process";

const REPO_ROOT = path.join(__dirname, "..", "..", "..");
const UPGRADE_DIR = path.join(REPO_ROOT, "infra/deploymentDataMigration/v2.6_to_v2.7/upgrade");
const HARNESS = path.join(__dirname, "fixtures", "bucketRegistrationLayoutsHarness.py");

interface ReportLine {
    bucketId: string;
    outcome: string;
    retired?: boolean;
    error?: string;
    [field: string]: unknown;
}

interface StepRun {
    counts: Record<string, number>;
    layouts: Record<string, number>;
    reportLines: ReportLine[];
    updates: Array<Record<string, string>>;
    scans: number;
    stored: Record<string, string | null>;
    exitStatus: number;
    summary: string[];
}

interface MainRun {
    exit: number;
    stored: Record<string, string | null>;
    log: string[];
}

interface Results {
    moduleImports: string[];
    dryRun: StepRun;
    execute: StepRun;
    rerun: StepRun;
    deploymentStampedMeanwhile: StepRun;
    writeFails: StepRun;
    mainDryRun: MainRun;
    mainExecute: MainRun;
    mainExecuteWrongAccount: MainRun;
}

const SEEDED_LAYOUTS = {
    "id-root": null,
    "id-team1": null,
    "id-retired": null,
    "id-team2": "{databaseId}/{assetId}",
    "id-team3": "{assetId}",
    "id-odd": "projects/{assetId}",
};

const outcomes = (run: StepRun) =>
    Object.fromEntries(run.reportLines.map((line) => [line.bucketId, line.outcome]));

let results: Results;
let scratch: string;
beforeAll(() => {
    scratch = fs.mkdtempSync(path.join(os.tmpdir(), "bucket-registration-layouts-"));
    const run = spawnSync("python3", [HARNESS, UPGRADE_DIR, scratch], { encoding: "utf8" });
    if (run.status !== 0) {
        throw new Error(`the harness failed (${run.status}): ${run.stderr}`);
    }
    results = JSON.parse(run.stdout);
});
afterAll(() => {
    fs.rmSync(scratch, { recursive: true, force: true });
});

describe("the bucketRegistrationLayouts step", () => {
    it("imports no backend code", () => {
        expect(results.moduleImports).toEqual([]);
    });

    it("reports every registration in a dry run and writes nothing", () => {
        const run = results.dryRun;
        expect(run.updates).toEqual([]);
        expect(run.stored).toEqual(SEEDED_LAYOUTS);
        expect(run.scans).toBe(3);
        expect(outcomes(run)).toEqual({
            "id-root": "wouldStamp",
            "id-team1": "wouldStamp",
            "id-retired": "wouldStamp",
            "id-team2": "stored",
            "id-team3": "stored",
            "id-odd": "unknownLayout",
        });
        expect(run.layouts).toEqual({ "{assetId}": 5, "{databaseId}/{assetId}": 1 });
        expect(run.counts.registrations).toBe(6);
        expect(run.reportLines.find((line) => line.bucketId === "id-retired")?.retired).toBe(true);
    });

    it("stamps {assetId} only where no layout is stored, conditional on it still being absent", () => {
        const run = results.execute;
        expect(run.updates.map((update) => update.key).sort()).toEqual([
            "id-retired",
            "id-root",
            "id-team1",
        ]);
        for (const update of run.updates) {
            expect(update.expression).toBe("SET #l = :l");
            expect(update.condition).toBe(
                "attribute_exists(bucketId) AND attribute_not_exists(#l)"
            );
            expect(update.value).toBe("{assetId}");
        }
        expect(run.stored).toEqual({
            ...SEEDED_LAYOUTS,
            "id-root": "{assetId}",
            "id-team1": "{assetId}",
            "id-retired": "{assetId}",
        });
        expect(run.exitStatus).toBe(0);
        // A dry run and a real run report the same layouts.
        expect(run.layouts).toEqual(results.dryRun.layouts);
    });

    it("stamps nothing on a second run", () => {
        expect(results.rerun.updates).toEqual([]);
        expect(results.rerun.counts.stored).toBe(5);
    });

    it("never replaces a layout the deployment wrote between the read and the write", () => {
        const run = results.deploymentStampedMeanwhile;
        expect(outcomes(run)["id-team1"]).toBe("alreadyStamped");
        expect(run.exitStatus).toBe(0);
    });

    it("exits non-zero when a write fails, and reports the error", () => {
        const run = results.writeFails;
        expect(run.counts.failed).toBe(3);
        expect(run.exitStatus).toBe(1);
        expect(run.reportLines.find((line) => line.outcome === "failed")?.error).toBe(
            "AccessDeniedException"
        );
    });
});

describe("the main script runs the step", () => {
    const script = fs.readFileSync(path.join(UPGRADE_DIR, "v2.6_to_v2.7_migration.py"), "utf8");
    const main = script.slice(script.indexOf("def main("));
    const steps = Array.from(
        (/^STEP_CHOICES\s*=\s*\(([^)]*)\)/m.exec(script)?.[1] ?? "").matchAll(/'([A-Za-z]+)'/g)
    ).map((m) => m[1]);

    it("after orphanedTriggers and before bucketReadConstraints and the backfills, held by no step", () => {
        expect(steps.indexOf("bucketRegistrationLayouts")).toBe(
            steps.indexOf("orphanedTriggers") + 1
        );
        expect(steps.indexOf("bucketReadConstraints")).toBe(
            steps.indexOf("bucketRegistrationLayouts") + 1
        );
        const call = main.indexOf("rc = run_bucket_registration_layouts_step(");
        expect(call).toBeGreaterThan(main.indexOf("rc = run_orphaned_triggers_step("));
        expect(call).toBeLessThan(main.indexOf("rc = run_bucket_read_constraints_step("));
        expect(main).toContain("    if run_bucket_registration_layouts:\n");
        expect(main).not.toMatch(
            /run_bucket_registration_layouts and not location_keys_unfinished/
        );
        // A real run is confirmed against the account.
        expect(main).toMatch(/\bor run_bucket_registration_layouts\b[^\n]*,\n/);
    });

    it("as a dry run by default", () => {
        expect(results.mainDryRun.exit).toBe(0);
        expect(results.mainDryRun.stored).toEqual(SEEDED_LAYOUTS);
    });

    it("for real once the account is confirmed", () => {
        expect(results.mainExecute.exit).toBe(0);
        expect(results.mainExecute.stored["id-team1"]).toBe("{assetId}");
        expect(results.mainExecute.log.join("\n")).toContain("bucketRegistrationLayouts");
    });

    it("refuses a real run against another account and writes nothing", () => {
        expect(results.mainExecuteWrongAccount.exit).not.toBe(0);
        expect(results.mainExecuteWrongAccount.stored).toEqual(SEEDED_LAYOUTS);
    });
});
