/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #2170: the documented workflow for pre-created VAMS stack roles synthesizes the whole app
 * (`deployment/configuration-reference.md`, "VAMS stack role customization").
 *
 * - Report step (`generateReportOnly: true`): the synth completes and writes the IAM policy report.
 *   It used to stop on a CDK Nag suppression of a pipeline role's `DefaultPolicy`, which AWS CDK does
 *   not create for customized roles (the commercial template, with SYSTEM GenAI metadata on by
 *   default, and any of the pipelines the every-pipeline cell turns on).
 * - Deploy step (`generateReportOnly: false`, every role of the report mapped): the synth completes
 *   with no `AWS::IAM::Role`. It used to crash in the REST API CloudWatch role reuse in every template.
 *
 * Each cell runs both steps the way an operator does: the deploy step maps exactly the roles the
 * report step listed, so the two must agree. CDK's own `AwsCustomResource` policies still name the
 * pre-created provider role; no VAMS construct's policy does.
 */

import * as crypto from "crypto";
import { Resource, SynthResult, TemplateName, synthTemplate } from "../support/templateSynth";

// Eight full-app synths, ~30-60 s each.
jest.setTimeout(1_800_000);

/** Every pipeline the template has a switch for, on; Splat Toolbox builds in CodeBuild (no local Dockerfile). */
function everyPipeline(c: any): void {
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
    /** Fewer templates than this means the cell did not build what it names (e.g. the pipelines). */
    minTemplates: number;
}

const CELLS: Cell[] = [
    { name: "commercial", template: "commercial", minTemplates: 20 },
    { name: "govcloud", template: "govcloud", minTemplates: 17 },
    { name: "eusovereign", template: "eusovereign", minTemplates: 16 },
    {
        name: "commercial-every-pipeline",
        template: "commercial",
        mutate: everyPipeline,
        minTemplates: 35,
    },
];

/** A made-up pre-created role name for one construct path. */
const precreatedName = (constructPath: string): string =>
    `pc-${crypto.createHash("sha256").update(constructPath).digest("hex").slice(0, 12)}`;

function synthPrecreated(
    cell: Cell,
    generateReportOnly: boolean,
    precreatedRoles: Record<string, string>
): SynthResult {
    return synthTemplate(cell.template, {
        mutate: (c) => {
            cell.mutate?.(c);
            c.app.iamRoleConfig = { ...(c.app.iamRoleConfig ?? {}), useCustomVamsStackRoles: true };
            c.iamRoleCustomizationJSON = { vamsStacks: { generateReportOnly, precreatedRoles } };
        },
        mutateKey: `${cell.name}::precreated::${generateReportOnly ? "report" : "prevent"}`,
    });
}

/** `AWS::IAM::Policy` resources whose `Roles` name a pre-created role (a literal, not a `Ref`). */
function policiesNamingRoles(s: SynthResult, names: Set<string>): Resource[] {
    return s.where("AWS::IAM::Policy", (r) =>
        ((r.properties.Roles ?? []) as unknown[]).some(
            (role) => typeof role === "string" && names.has(role)
        )
    );
}

/** CDK's `AwsCustomResource` attaches its policy to the provider role itself (tracked separately). */
const AWS_CUSTOM_RESOURCE_POLICY = /CustomResourcePolicy[0-9A-F]{8}$/;

describe.each(CELLS)("pre-created VAMS stack roles, $name", (cell) => {
    let report: SynthResult | undefined;
    let reportError: unknown;
    let prevent: SynthResult | undefined;
    let preventError: unknown;
    const mapping: Record<string, string> = {};

    beforeAll(() => {
        try {
            report = synthPrecreated(cell, true, {});
        } catch (e) {
            reportError = e;
            return;
        }
        for (const role of report.policyReport?.roles ?? []) {
            mapping[role.roleConstructPath] = precreatedName(role.roleConstructPath);
        }
        try {
            prevent = synthPrecreated(cell, false, mapping);
        } catch (e) {
            preventError = e;
        }
    });

    test("report step: the synth completes and writes the IAM policy report", () => {
        expect(reportError).toBeUndefined();
        const roles = report!.policyReport?.roles ?? [];
        expect(roles.length).toBeGreaterThan(50);
        // Nothing mapped yet, and the roles are still in the templates (discovery mode). The report also
        // lists the service-linked roles the tables' scaling targets name, which are never "missing".
        expect(roles.filter((role) => role.missing === false)).toEqual([]);
        expect(roles.filter((role) => role.missing === true).length).toBeGreaterThan(50);
        expect(report!.countOfType("AWS::IAM::Role")).toBeGreaterThan(50);
    });

    test("report step: the report lists the REST API CloudWatch role and no reuse-decision role", () => {
        expect(reportError).toBeUndefined();
        const paths: string[] = (report!.policyReport?.roles ?? []).map(
            (role) => role.roleConstructPath
        );
        expect(paths.filter((p) => /\/RestApiGateway\/Api\/CloudWatchRole$/.test(p))).toHaveLength(
            1
        );
        expect(paths.filter((p) => p.includes("ApiCloudWatchRoleDecision"))).toEqual([]);
    });

    test("deploy step: with every reported role mapped, the synth emits no IAM role", () => {
        expect(reportError).toBeUndefined();
        expect(preventError).toBeUndefined();
        expect(Object.keys(mapping).length).toBeGreaterThan(50);
        expect(prevent!.countOfType("AWS::IAM::Role")).toBe(0);
        // The control for the count above: the deploy synth emitted the app, not an empty assembly.
        expect(prevent!.countOfType("AWS::Lambda::Function")).toBeGreaterThan(50);
        expect(Object.keys(prevent!.templates).length).toBeGreaterThanOrEqual(cell.minTemplates);
        const roles = prevent!.policyReport?.roles ?? [];
        expect(roles.filter((role) => role.missing)).toEqual([]);
        // The deploy step needs exactly the roles the report step listed.
        expect(roles.map((role) => role.roleConstructPath).sort()).toEqual(
            Object.keys(mapping).sort()
        );
    });

    test("deploy step: the API Gateway account setting names the pre-created CloudWatch role", () => {
        expect(preventError).toBeUndefined();
        const cloudWatchRolePath = Object.keys(mapping).find((p) =>
            /\/RestApiGateway\/Api\/CloudWatchRole$/.test(p)
        )!;
        const accounts = prevent!.ofType("AWS::ApiGateway::Account");
        expect(accounts).toHaveLength(1);
        expect(SynthResult.flatten(accounts[0].properties.CloudWatchRoleArn)).toMatch(
            new RegExp(`:role/${mapping[cloudWatchRolePath]}$`)
        );
        expect(
            prevent!.where("AWS::CloudFormation::CustomResource", (r) =>
                r.logicalId.startsWith("ApiCloudWatchRoleDecision")
            )
        ).toEqual([]);
    });

    test("deploy step: no VAMS policy names a pre-created role", () => {
        expect(preventError).toBeUndefined();
        const named = policiesNamingRoles(prevent!, new Set(Object.values(mapping)));
        const vamsOwned = named
            .filter((r) => !AWS_CUSTOM_RESOURCE_POLICY.test(r.logicalId))
            .map((r) => r.logicalId);
        expect(vamsOwned).toEqual([]);
    });
});
