/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The v2.7 to v2.8 GR00T N1.5 retirement report (`gr00t_n1_5_retirement_report.py`, issues #3170 and #3201) lists
 * what still names the retired built-in `nvidia-gr00t-finetune-n1-5-3b` so the operator can re-point it to GR00T
 * N1.7. It only reads. The real report runs here against fake tables (fixtures/gr00tN15RetirementReportHarness.py,
 * standard library only) that page two rows at a time, and every call it makes is recorded.
 */

import * as fs from "fs";
import * as path from "path";
import { spawnSync } from "child_process";

const REPO_ROOT = path.join(__dirname, "..", "..", "..");
const UPGRADE_DIR = path.join(REPO_ROOT, "infra/deploymentDataMigration/v2.7_to_v2.8/upgrade");
const HARNESS = path.join(__dirname, "fixtures", "gr00tN15RetirementReportHarness.py");
const RETIRED = "nvidia-gr00t-finetune-n1-5-3b";

let result: Record<string, any>;

/** One unfinished run the report lists. */
interface InflightExecution {
    executionId: string;
    workflow: string;
    status: string;
}

beforeAll(() => {
    const run = spawnSync("python3", ["-B", HARNESS, UPGRADE_DIR], { encoding: "utf8" });
    if (run.status !== 0) {
        throw new Error(`the harness failed (${run.status}): ${run.stderr}`);
    }
    result = JSON.parse(run.stdout);
});

describe("the GR00T N1.5 retirement report", () => {
    it("reports the retired GLOBAL pipeline and workflow rows and the pipeline's function", () => {
        expect(result.report.definitions).toEqual([
            expect.objectContaining({
                kind: "pipeline",
                id: RETIRED,
                present: true,
                archived: false,
            }),
            expect.objectContaining({
                kind: "workflow",
                id: RETIRED,
                present: true,
                archived: false,
            }),
        ]);
        expect(result.report.definitions[0].lambdaName).toBe(
            "vams-test-vamsExecuteGr00tFinetunePipeline-n15"
        );
    });

    it("maps each shipped N1.5 template to its N1.7 template, and names one it cannot map", () => {
        expect(result.report.templates).toEqual([
            { templateId: "gr00t-finetune-default", replacement: "gr00t-n1-7-finetune-default" },
            { templateId: "gr00t-evaluate-default", replacement: "gr00t-n1-7-evaluate-default" },
            { templateId: "my-own-template", replacement: "" },
        ]);
    });

    it("lists the unfinished runs of the retired workflow and of every workflow with an N1.5 step", () => {
        expect(
            (result.report.inflightExecutions as InflightExecution[]).map((e) => [
                e.executionId,
                e.workflow,
                e.status,
            ])
        ).toEqual([
            ["run-1", `GLOBAL:${RETIRED}`, "RUNNING"],
            ["run-op-1", "db1:train-then-eval", "IN_PROGRESS"],
            // An archived workflow's run that is still going reaches the N1.5 queue too.
            ["run-op-archived", "db2:archived-old", "RUNNING"],
        ]);
        // Finished runs, the N1.7 built-in's run and a run of a workflow on N1.7 only are left out.
        const ids = (result.report.inflightExecutions as InflightExecution[]).map(
            (e) => e.executionId
        );
        for (const id of ["run-0", "run-op-0", "run-n17", "run-op-n17"]) {
            expect([id, ids.includes(id)]).toEqual([id, false]);
        }
    });

    it("still lists the retired workflow's runs when the workflow table cannot be read", () => {
        expect(result.refusedWorkflows.errors).toEqual(["definitions", "referencingWorkflows"]);
        expect(result.refusedWorkflows.inflight).toEqual(["run-1"]);
    });

    it("lists every workflow whose steps name the retired pipeline, across pages, with the step numbers", () => {
        expect(result.report.referencingWorkflows).toEqual([
            { databaseId: "db1", workflowId: "train-then-eval", archived: false, steps: [2, 3] },
            { databaseId: "db2", workflowId: "archived-old", archived: true, steps: [1] },
        ]);
    });

    it("lists the triggers on the retired workflow and those whose default templates name it", () => {
        expect(
            result.report.namingTriggers.map((t: any) => [
                t.workflow,
                t.defaultTemplateId,
                t.reasons,
            ])
        ).toEqual([
            [`GLOBAL:${RETIRED}`, "", ["on-retired-workflow"]],
            [
                "db1:train-then-eval",
                "gr00t-finetune-default",
                ["default-template-names-retired-pipeline"],
            ],
            // A trigger configuration stored as a JSON string is read too.
            [
                "db1:json-config",
                "gr00t-evaluate-default",
                ["default-template-names-retired-pipeline"],
            ],
        ]);
    });

    it("lists a pipeline of another database whose Lambda target is the retired function", () => {
        expect(
            result.report.pipelinesUsingRetiredLambda.map(
                (p: any) => `${p.databaseId}:${p.pipelineId}`
            )
        ).toEqual(["db1:my-gr00t-copy"]);
    });

    it("lists constraints naming the whole retired id, and one it cannot read, but not a partial pattern", () => {
        expect(result.report.namingConstraints.map((c: any) => c.constraintId)).toEqual([
            "n15-only#group#robots",
            "in-list#group#ml",
            "broken#group#broken",
        ]);
        expect(result.report.namingConstraints[2].unreadable).toContain("criteriaAnd");
    });

    it("prints each finding with the action to take and the N1.7 replacement", () => {
        const log = result.log.join("\n");
        expect(log).toContain("read-only; nothing was written");
        expect(log).toContain("Workflows whose steps name the retired pipeline: 2");
        expect(log).toContain(`replace each step with GLOBAL:nvidia-gr00t-finetune-n1-7-3b`);
        expect(log).toContain("gr00t-finetune-default  -> gr00t-n1-7-finetune-default");
        expect(log).toContain("let each one finish, or abort it, before you deploy v2.8");
        expect(log).toContain(
            "Unfinished runs of the retired workflow and of workflows with a step on the retired pipeline: 3"
        );
        expect(log).toContain("run-op-1  db1:train-then-eval  IN_PROGRESS");
        expect(log).not.toContain("Nothing to do");
        expect(result.needsAction).toBe(true);
    });

    it("only reads: GetItem, Query and Scan, and no write of any kind", () => {
        expect(result.writes).toEqual([]);
        expect(result.operations).toEqual(["GetItem", "Query", "Scan"]);
    });

    it("imports without boto3, which only the command line loads", () => {
        expect(result.importedWithoutBoto3).toBe(true);
    });

    it("honours the row limit", () => {
        expect(result.limited.inflightExecutions.length).toBeLessThanOrEqual(1);
        expect(result.limited.referencingWorkflows.length).toBeLessThanOrEqual(1);
        expect(result.limited.namingConstraints.length).toBeLessThanOrEqual(1);
    });

    it("says there is nothing to do once everything is archived or re-pointed", () => {
        expect(result.clean.needsAction).toBe(false);
        expect(result.clean.errors).toEqual({});
        expect(result.clean.log.join("\n")).toContain(
            "Nothing to do: nothing names the retired GR00T N1.5 pipeline or workflow."
        );
    });

    it("reports a table it cannot read on its own and keeps the other listings", () => {
        expect(Object.keys(result.refused.errors)).toEqual(["namingTriggers"]);
        expect(result.refused.referencingWorkflows).toBe(2);
        expect(result.refused.namingConstraints).toBe(3);
        expect(result.refused.log.join("\n")).toContain("namingTriggers: could not be listed");
        expect(result.refused.log.join("\n")).not.toContain("Nothing to do");
    });
});

describe("the report's command line", () => {
    it("exits 0 with a complete report and writes it to --report-file", () => {
        expect(result.cli.ok).toBe(0);
        expect(result.cli.writtenReferencingWorkflows).toBe(2);
    });

    it("exits 1 when a read fails, and when a table can be neither named nor resolved", () => {
        expect(result.cli.refused).toBe(1);
        expect(result.cli.noPrefix).toBe(1);
        expect(result.cli.noPrefixLog.join("\n")).toContain("no --resource-prefix is set");
    });
});

describe("the v2.7 to v2.8 migration README", () => {
    const readme = fs.readFileSync(
        path.join(UPGRADE_DIR, "v2.7_to_v2.8_migration_README.md"),
        "utf8"
    );

    it("documents the report and every AWS action it calls", () => {
        expect(readme).toContain("gr00t_n1_5_retirement_report.py");
        for (const action of [
            "dynamodb:GetItem",
            "dynamodb:Query",
            "dynamodb:Scan",
            "ssm:GetParametersByPath",
        ]) {
            expect([action, readme.includes(action)]).toEqual([action, true]);
        }
        // The report is read-only: neither its section nor its IAM row names a write action. The
        // usage metrics tools (#3103) in the same README do write, under their own section and rows.
        const reportSection = readme.split(/^## /m).find((s) => s.startsWith("GR00T N1.5")) ?? "";
        const reportRow =
            readme.split("\n").find((l) => l.startsWith("| `gr00t_n1_5_retirement_report.py`")) ??
            "";
        expect(reportSection.length).toBeGreaterThan(0);
        expect(reportRow.length).toBeGreaterThan(0);
        for (const text of [reportSection, reportRow]) {
            expect(text).not.toMatch(/dynamodb:(PutItem|UpdateItem|DeleteItem|BatchWriteItem)/);
        }
    });

    it("is indexed from the migration overview", () => {
        const overview = fs.readFileSync(
            path.join(REPO_ROOT, "infra/deploymentDataMigration/README.md"),
            "utf8"
        );
        expect(overview).toContain("./v2.7_to_v2.8/upgrade/v2.7_to_v2.8_migration_README.md");
    });
});
