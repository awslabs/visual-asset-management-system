/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #2623, #2624: `vams-iam-role-bundle.json` from the whole app, the way an operator runs the two steps
 * of the pre-created roles workflow (precreatedVamsStackRolesSynth.test.ts): discovery with nothing
 * mapped, then mapped with every role of the report named.
 *
 * - The bundle exists only with `useCustomVamsStackRoles`; the report file CDK writes is unchanged.
 * - Partition comes from the synthesized ARNs in all three shipped templates.
 * - The roles passed to other services are named in discovery and in mapped mode.
 * - No token text, no `[object Object]`, and no `*` the report did not have.
 * - The same input gives the same bytes.
 */

import * as crypto from "crypto";
import { IamRoleBundle } from "../../lib/helper/iamRoleBundle";
import { SynthResult, TemplateName, synthTemplate } from "../support/templateSynth";

// Up to eight full-app synths.
jest.setTimeout(1_800_000);

/** Every pipeline the template has a switch for, on; Splat Toolbox builds in CodeBuild (no local Dockerfile). */
function everyPipeline(c: any): void {
    c.app.useGlobalVpc.enabled = true;
    for (const value of Object.values(c.app.pipelines ?? {}) as any[]) {
        if (value && typeof value === "object" && "enabled" in value) value.enabled = true;
    }
    if (c.app.pipelines.useSplatToolbox) c.app.pipelines.useSplatToolbox.useCodeBuild = true;
}

interface Cell {
    name: string;
    template: TemplateName;
    partition: string;
    mutate?: (c: any) => void;
}

const CELLS: Cell[] = [
    { name: "commercial", template: "commercial", partition: "aws" },
    { name: "govcloud", template: "govcloud", partition: "aws-us-gov" },
    { name: "eusovereign", template: "eusovereign", partition: "aws-eusc" },
    {
        name: "commercial-every-pipeline",
        template: "commercial",
        partition: "aws",
        mutate: everyPipeline,
    },
];

const precreatedName = (constructPath: string): string =>
    `pc-${crypto.createHash("sha256").update(constructPath).digest("hex").slice(0, 12)}`;

function synthCell(
    cell: Cell,
    generateReportOnly: boolean,
    precreatedRoles: Record<string, string>,
    keySuffix = ""
): SynthResult {
    return synthTemplate(cell.template, {
        mutate: (c) => {
            cell.mutate?.(c);
            c.app.iamRoleConfig = { ...(c.app.iamRoleConfig ?? {}), useCustomVamsStackRoles: true };
            c.iamRoleCustomizationJSON = { vamsStacks: { generateReportOnly, precreatedRoles } };
        },
        mutateKey: `${cell.name}::bundle::${generateReportOnly ? "report" : "prevent"}${keySuffix}`,
        // The determinism check needs a second real synth, not the cached first one.
        sharedCache: keySuffix === "" ? undefined : false,
    });
}

describe.each(CELLS)("IAM role bundle, $name", (cell) => {
    let discovery: SynthResult;
    let mapped: SynthResult;
    const mapping: Record<string, string> = {};

    beforeAll(() => {
        discovery = synthCell(cell, true, {});
        for (const role of discovery.policyReport?.roles ?? []) {
            if (role.missing)
                mapping[role.roleConstructPath] = precreatedName(role.roleConstructPath);
        }
        mapped = synthCell(cell, false, mapping);
    });

    const bundleOf = (s: SynthResult): IamRoleBundle => s.iamRoleBundle!;

    test("both steps write a complete bundle for the synthesized partition", () => {
        for (const [synth, mode] of [
            [discovery, "discovery"],
            [mapped, "mapped"],
        ] as const) {
            const bundle = bundleOf(synth);
            expect(bundle).toBeDefined();
            expect(bundle.schemaVersion).toBe(1);
            expect(bundle.mode).toBe(mode);
            expect(bundle.status).toBe("complete");
            expect(bundle.partialReasons).toEqual([]);
            expect(bundle.partition).toBe(cell.partition);
            expect(bundle.reportFile).toBe("iam-policy-report.json");
            expect(bundle.cdkLibVersion).toMatch(/^\d+\.\d+\.\d+/);
        }
    });

    test("the bundle lists exactly the roles of the report", () => {
        for (const synth of [discovery, mapped]) {
            const fromReport = (synth.policyReport?.roles ?? [])
                .map((r) => r.roleConstructPath)
                .sort((a, b) => a.localeCompare(b));
            expect(bundleOf(synth).roles.map((r) => r.path)).toEqual(fromReport);
        }
        const discoveryRoles = bundleOf(discovery).roles;
        expect(discoveryRoles.filter((r) => r.status === "to-create").length).toBeGreaterThan(50);
        expect(discoveryRoles.filter((r) => r.status === "to-create" && r.mappedName)).toEqual([]);
        const mappedRoles = bundleOf(mapped).roles;
        expect(mappedRoles.filter((r) => r.status === "to-create")).toEqual([]);
        for (const role of mappedRoles.filter((r) => r.status === "mapped")) {
            expect(role.mappedName).toBe(mapping[role.path]);
        }
    });

    test("the roles passed to other services are named, in discovery and in mapped mode", () => {
        for (const synth of [discovery, mapped]) {
            const passed = bundleOf(synth).passedRoles;
            const byGrantee = (suffix: string) => passed.filter((p) => p.passedBy.endsWith(suffix));
            expect(byGrantee("pipelineService/ServiceRole").map((p) => p.passedRolePath)).toEqual([
                expect.stringMatching(/\/lambdaPipelineRole$/),
            ]);
            expect(byGrantee("workflowService/ServiceRole").map((p) => p.passedRolePath)).toEqual([
                expect.stringMatching(/\/VAMSWorkflowIAMRole$/),
            ]);
        }
        // Mapped: every passed role has a path and the name its path was mapped to.
        const passed = bundleOf(mapped).passedRoles;
        expect(passed.length).toBeGreaterThan(1);
        for (const p of passed) {
            expect(p.passedRolePath).not.toBeNull();
            expect(p.mappedName).toBe(mapping[p.passedRolePath!]);
        }
        // Discovery has no names yet.
        for (const p of bundleOf(discovery).passedRoles) {
            expect(p.mappedName).toBeNull();
        }
    });

    test("no token text, no [object Object], and the report has none either", () => {
        for (const synth of [discovery, mapped]) {
            const text = synth.iamRoleBundleText!;
            expect(text).not.toMatch(/\$\{Token\[/);
            expect(text).not.toContain("[object Object]");
            expect(JSON.stringify(synth.policyReport)).not.toContain("[object Object]");
        }
    });

    test("DynamoDB index tokens that resolve to nothing are listed, with a kind", () => {
        const unresolved = bundleOf(discovery).statements.flatMap((s) => s.unresolved);
        expect(
            unresolved.filter((u) => u.kind === "dynamodb-index-no-value").length
        ).toBeGreaterThan(100);
        for (const u of unresolved) {
            expect(u.kind).toMatch(/^[a-z][a-z0-9-]+$/);
            expect(typeof u.ref).toBe("string");
        }
    });

    test("nothing is widened: a * in the bundle is a * in the report", () => {
        const report = discovery.policyReport!.roles;
        for (const statement of bundleOf(discovery).statements) {
            const wildcard = statement.resolved.some((r) => r.resources.includes("*"));
            if (!wildcard) continue;
            const role = report.find((r) => r.roleConstructPath === statement.rolePath)!;
            const original: any = (role.identityPolicyStatements as any[])[statement.index];
            expect([original.Resource].flat()).toContain("*");
        }
    });

    test("the passed-role statement still names no role in the report (the gap the bundle fills)", () => {
        const report = discovery.policyReport!.roles;
        const pipeline = report.find((r) =>
            r.roleConstructPath.endsWith("pipelineService/ServiceRole")
        );
        const text = JSON.stringify(pipeline!.identityPolicyStatements);
        expect(text).toMatch(/arn:\(PARTITION\):iam::\d+:role"/);
    });
});

describe("IAM role bundle, bytes and switch", () => {
    const cell = CELLS[0];

    test("two synths of one input write the same bytes", () => {
        const first = synthCell(cell, true, {});
        const second = synthCell(cell, true, {}, "::again");
        expect(second.iamRoleBundleText).toBe(first.iamRoleBundleText);
    });

    test("with the switch off, no bundle and no report are written", () => {
        const off = synthTemplate("commercial", {
            mutate: (c) => {
                c.app.iamRoleConfig = {
                    ...(c.app.iamRoleConfig ?? {}),
                    useCustomVamsStackRoles: false,
                };
            },
            mutateKey: "bundle::off",
        });
        expect(off.iamRoleBundleText).toBeUndefined();
        expect(off.policyReport).toBeUndefined();
    });

    test("the every-pipeline cell lists the Batch queue and job definition names, never as tokens", () => {
        const synth = synthCell(CELLS[3], true, {});
        const kinds = new Set(
            bundleOf(synth).statements.flatMap((s) => s.unresolved.map((u) => u.kind))
        );
        expect(kinds.has("batch-job-queue-name") || kinds.has("batch-job-definition-name")).toBe(
            true
        );
        expect(synth.iamRoleBundleText).not.toMatch(/\$\{Token\[/);
    });

    function bundleOf(s: SynthResult): IamRoleBundle {
        return s.iamRoleBundle!;
    }
});
