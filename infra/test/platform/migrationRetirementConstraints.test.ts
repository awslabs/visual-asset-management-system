/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The v2.6 to v2.7 migration's `systemPipelineRetirement` report also lists the stored role and user
 * constraints whose criteria name a retired GLOBAL pipeline or workflow id (#2107). A line on a retired id
 * grants nothing usable once the built-in is archived. The report only reads: the real report functions run
 * here against a fake constraints table (fixtures/retirementConstraintReportHarness.py, standard library
 * only) and the table receives no write.
 */

import * as path from "path";
import { spawnSync } from "child_process";

const REPO_ROOT = path.join(__dirname, "..", "..", "..");
const UPGRADE_DIR = path.join(REPO_ROOT, "infra/deploymentDataMigration/v2.6_to_v2.7/upgrade");
const HARNESS = path.join(__dirname, "fixtures", "retirementConstraintReportHarness.py");

let result: {
    naming: Array<Record<string, any>>;
    limited: Array<Record<string, any>>;
    writes: number;
    log: string[];
    failedScan: { rc: number; log: string[]; tables: string[]; writes: number };
};

beforeAll(() => {
    const run = spawnSync("python3", [HARNESS, UPGRADE_DIR], { encoding: "utf8" });
    if (run.status !== 0) {
        throw new Error(`the harness failed (${run.status}): ${run.stderr}`);
    }
    result = JSON.parse(run.stdout);
});

describe("the retirement report lists constraints naming a retired pipeline", () => {
    it("finds every constraint that names a retired id, across pages and both criteria lists", () => {
        expect(result.naming.map((c) => c.constraintId).sort()).toEqual([
            "broken#group#broken",
            "names-cad-in-list#group#cad",
            "names-retired#group#labelers",
        ]);
    });

    it("names the role, the field and the retired id", () => {
        const labelers = result.naming.find(
            (c) => c.constraintId === "names-retired#group#labelers"
        )!;
        expect(labelers.role).toBe("labelers");
        expect(labelers.criteria).toEqual([
            {
                field: "pipelineId",
                operator: "equals",
                retiredIds: ["genai-metadata-3d-labeling-obj-glb-fbx-ply-stl-usd"],
            },
        ]);
        const cad = result.naming.find((c) => c.constraintId === "names-cad-in-list#group#cad")!;
        expect(cad.criteria[0].retiredIds).toEqual(["metadata-extraction-cad-mesh"]);
    });

    it("leaves out constraints that name no retired id", () => {
        const ids = result.naming.map((c) => c.constraintId);
        expect(ids).not.toContain("other-pipeline#group#other");
        expect(ids).not.toContain("asset-rule#group#other");
    });

    it("lists a constraint it cannot read instead of skipping it", () => {
        const broken = result.naming.find((c) => c.constraintId === "broken#group#broken")!;
        expect(broken.unreadable).toContain("criteriaAnd");
        expect(broken.criteria).toEqual([]);
    });

    it("honours the row limit", () => {
        expect(result.limited.length).toBeLessThanOrEqual(2);
    });

    it("prints the findings with the action and writes nothing", () => {
        const log = result.log.join("\n");
        expect(log).toContain("constraints naming a retired pipeline or workflow: 3");
        expect(log).toContain("role labelers");
        expect(log).toContain("ACTION REQUIRED (nothing is changed automatically)");
        expect(log).toContain("grants nothing usable");
        expect(log).toContain("names only part of a retired id");
        expect(result.writes).toBe(0);
    });
});

describe("a constraints table the step cannot read", () => {
    it("scans the constraints table after the other listings", () => {
        const tables = result.failedScan.tables;
        expect(tables[tables.length - 1]).toBe("vams-test-constraintsStorageTable");
        expect(
            tables.filter((t) => t !== "vams-test-constraintsStorageTable").length
        ).toBeGreaterThan(0);
    });

    it("still prints the other listings and reports the failure on its own", () => {
        const log = result.failedScan.log.join("\n");
        expect(log).toContain("Retired built-in definitions (GLOBAL):");
        expect(log).toContain(
            "constraints naming a retired pipeline or workflow: could not be listed"
        );
        expect(log).not.toContain("Nothing to do");
    });

    it("exits 1 and writes nothing", () => {
        expect(result.failedScan.rc).toBe(1);
        expect(result.failedScan.writes).toBe(0);
    });
});
