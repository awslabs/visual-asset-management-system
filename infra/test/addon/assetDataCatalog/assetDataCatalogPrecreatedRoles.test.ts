/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Pre-created VAMS stack roles with the Asset Data Catalog add-on on (the form of
 * `test/security/precreatedVamsStackRolesSynth.test.ts`, whose cells enable no add-on).
 *
 * Report step: the synth completes and lists every add-on role. Deploy step: with every reported role
 * mapped, the add-on stack's template has no IAM role and no policy of the add-on names a mapped role.
 */

import * as crypto from "crypto";
import { SynthResult, synthTemplate } from "../../support/templateSynth";
import { enableAssetDataCatalog } from "./support/assetDataCatalogSynth";

jest.setTimeout(1_800_000);

const ADDON_ROLE_PATH = /\/AddonBuilder\/AssetDataCatalogBuilderNestedStack\//;
const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;

const precreatedName = (constructPath: string): string =>
    `pc-${crypto.createHash("sha256").update(constructPath).digest("hex").slice(0, 12)}`;

const synthPrecreated = (
    generateReportOnly: boolean,
    precreatedRoles: Record<string, string>
): SynthResult =>
    synthTemplate("commercial", {
        mutate: (c: any) => {
            enableAssetDataCatalog(c);
            c.app.iamRoleConfig = { ...(c.app.iamRoleConfig ?? {}), useCustomVamsStackRoles: true };
            c.iamRoleCustomizationJSON = { vamsStacks: { generateReportOnly, precreatedRoles } };
        },
        mutateKey: `assetDataCatalogPrecreated::${generateReportOnly ? "report" : "prevent"}`,
    });

describe("pre-created VAMS stack roles with the Asset Data Catalog add-on", () => {
    let report: SynthResult;
    let prevent: SynthResult;
    const mapping: Record<string, string> = {};

    beforeAll(() => {
        report = synthPrecreated(true, {});
        for (const role of report.policyReport?.roles ?? []) {
            mapping[role.roleConstructPath] = precreatedName(role.roleConstructPath);
        }
        prevent = synthPrecreated(false, mapping);
    });

    test("report step: the synth completes and lists every add-on role", () => {
        const roles = (report.policyReport?.roles ?? []).filter((r) =>
            ADDON_ROLE_PATH.test(r.roleConstructPath)
        );
        // The five functions, the launcher and the stack's custom resource role.
        expect(roles.length).toBeGreaterThanOrEqual(7);
        const paths = roles.map((r) => r.roleConstructPath);
        expect(paths.some((p) => p.endsWith("/assetDataCatalogReconcileSweep/ServiceRole"))).toBe(
            true
        );
        expect(paths.some((p) => p.includes("VamsAwsCustomResourceRole"))).toBe(true);
    });

    test("deploy step: with every reported role mapped, no policy is written onto an add-on role", () => {
        expect(prevent.ofType("AWS::IAM::Role").filter((r) => ADDON_STACK.test(r.stack))).toEqual(
            []
        );
        const names = new Set(Object.values(mapping));
        const named = prevent
            .ofType("AWS::IAM::Policy")
            .filter((p) => ADDON_STACK.test(p.stack))
            .filter((p) =>
                ((p.properties.Roles ?? []) as unknown[]).some(
                    (role) => typeof role === "string" && names.has(role)
                )
            )
            // CDK's own AwsCustomResource policy names the pre-created provider role.
            .filter((p) => !/CustomResourcePolicy[0-9A-F]{8}$/.test(p.logicalId));
        expect(named.map((p) => p.logicalId)).toEqual([]);
        // Control: the add-on's five handlers are in the template.
        const handlers = prevent
            .ofType("AWS::Lambda::Function")
            .filter(
                (f) =>
                    ADDON_STACK.test(f.stack) &&
                    String(f.properties.Handler).startsWith("handlers.addon.assetDataCatalog.")
            );
        expect(handlers.length).toBeGreaterThanOrEqual(5);
    });
});
