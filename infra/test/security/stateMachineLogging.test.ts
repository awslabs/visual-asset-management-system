/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #345: no VAMS Step Functions state machine writes execution data (state input and output) to
 * CloudWatch Logs. Every machine logs every state transition (level ALL) with
 * `includeExecutionData: false`, through `stateMachineLogs()` in `lib/helper/stateMachineLogging.ts`.
 *
 * Two guards:
 * - a synth guard: every `AWS::StepFunctions::StateMachine` in every cell has level ALL, execution
 *   data off and a log destination. The cells turn every pipeline on, so a pipeline added later with
 *   `includeExecutionData: true` (or with no `logs`) fails here.
 * - a source guard: no `includeExecutionData: true` and no `logs: {` literal under `lib/`, so a
 *   machine behind a switch no cell turns on still goes through the helper.
 *
 * The backend builds the workflow machines at runtime; its twin of this guard is
 * `backend/tests/common/workflows/test_stepfunctions_builder_logging.py`.
 */

import * as fs from "fs";
import * as path from "path";
import { SynthResult, TemplateName, synthTemplate } from "../support/templateSynth";

jest.setTimeout(1_800_000);

/** Every pipeline the template has a switch for, on; Splat Toolbox builds in CodeBuild (no local Dockerfile). */
function everyPipeline(c: any): void {
    // The restricted templates ship no Video SOP/BOM model id; a synth with the pipeline on needs one.
    const sopBom = c.app.pipelines?.useGenAiVideoSopBom;
    if (sopBom && !sopBom.bedrockModelId) {
        sopBom.bedrockModelId =
            c.env.partition === "aws-us-gov"
                ? "us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0"
                : "eu.anthropic.claude-sonnet-4-5-20250929-v1:0";
    }
    c.app.useGlobalVpc.enabled = true;
    for (const value of Object.values(c.app.pipelines ?? {}) as any[]) {
        if (value && typeof value === "object" && "enabled" in value) value.enabled = true;
    }
    if (c.app.pipelines.useSplatToolbox) c.app.pipelines.useSplatToolbox.useCodeBuild = true;
    if (c.app.pipelines.usePointCloudLabeling)
        c.app.pipelines.usePointCloudLabeling.useCodeBuild = true;
}

interface Cell {
    name: string;
    template: TemplateName;
    mutate?: (c: any) => void;
}

const CELLS: Cell[] = [
    { name: "commercial", template: "commercial" },
    { name: "govcloud", template: "govcloud" },
    { name: "eusovereign", template: "eusovereign" },
    { name: "commercial-every-pipeline", template: "commercial", mutate: everyPipeline },
    { name: "govcloud-every-pipeline", template: "govcloud", mutate: everyPipeline },
    { name: "eusovereign-every-pipeline", template: "eusovereign", mutate: everyPipeline },
];

/** The waiter state machine of a `cr.Provider` with an isComplete handler (AWS CDK-managed). */
const WAITER_MACHINE = /waiterstatemachine[0-9A-F]{8}$/;

describe.each(CELLS)("state machine logging, $name", (cell) => {
    let synth: SynthResult;

    beforeAll(() => {
        synth = cell.mutate
            ? synthTemplate(cell.template, {
                  mutate: cell.mutate,
                  mutateKey: `smlog::${cell.name}`,
              })
            : synthTemplate(cell.template);
    });

    test("every state machine logs level ALL with execution data off", () => {
        const machines = synth.ofType("AWS::StepFunctions::StateMachine");
        // A cell that built no machines would pass the loop below for the wrong reason.
        expect(machines.length).toBeGreaterThanOrEqual(cell.mutate ? 15 : 2);
        const offenders = machines
            .filter((m) => {
                const logging = m.properties.LoggingConfiguration;
                if (WAITER_MACHINE.test(m.logicalId)) {
                    // The AWS CDK custom resource framework's own waiter machine (CodeBuild image builds). It
                    // logs nothing by default (`disableWaiterStateMachineLogging`), which is stricter than
                    // ALL without data; it must never log execution data.
                    return (
                        logging?.IncludeExecutionData === true ||
                        (logging && logging.Level !== "OFF" && logging.Level !== undefined)
                    );
                }
                return (
                    !logging ||
                    logging.Level !== "ALL" ||
                    logging.IncludeExecutionData !== false ||
                    !(logging.Destinations ?? []).length
                );
            })
            .map((m) => `${m.stack}:${m.logicalId}`);
        expect(offenders).toEqual([]);
    });
});

describe("state machine logging source guard", () => {
    const LIB = path.join(__dirname, "..", "..", "lib");

    function* tsFiles(dir: string): Generator<string> {
        for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
            const full = path.join(dir, entry.name);
            if (entry.isDirectory()) yield* tsFiles(full);
            else if (entry.name.endsWith(".ts")) yield full;
        }
    }

    test("no construct sets includeExecutionData true", () => {
        const offenders = [...tsFiles(LIB)].filter((file) =>
            /includeExecutionData\s*:\s*true/.test(fs.readFileSync(file, "utf-8"))
        );
        expect(offenders).toEqual([]);
    });

    test("every sfn.StateMachine passes its logs through stateMachineLogs()", () => {
        const offenders: string[] = [];
        for (const file of tsFiles(LIB)) {
            const source = fs.readFileSync(file, "utf-8");
            const count = (source.match(/new sfn\.StateMachine\(/g) ?? []).length;
            if (count === 0) continue;
            const helperUses = (source.match(/logs:\s*stateMachineLogs\(/g) ?? []).length;
            if (helperUses < count) offenders.push(path.relative(LIB, file));
        }
        expect(offenders).toEqual([]);
    });

    test("the helper itself is the only place that sets includeExecutionData", () => {
        const holders = [...tsFiles(LIB)]
            .filter((file) => /includeExecutionData\s*:/.test(fs.readFileSync(file, "utf-8")))
            .map((file) => path.relative(LIB, file));
        expect(holders).toEqual(["helper/stateMachineLogging.ts"]);
    });
});
