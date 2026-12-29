/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Asset Data Catalog add-on stack has no unsuppressed AwsSolutions finding in any partition, with the
 * deployment key on and off. The whole app is synthesized with the Nag pack on; only the findings whose
 * construct path lies inside the add-on stack are asserted, and a control proves the scan reads findings
 * (the same synth reports Nag annotations of other stacks as suppressed infos).
 */

import { TemplateName } from "../../support/templateSynth";
import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";
import { synthTemplate } from "../../support/templateSynth";
import { enableAssetDataCatalog } from "./support/assetDataCatalogSynth";
import { assetDataCatalogGlueDatabaseName } from "../../../lib/nestedStacks/addon/assetDataCatalog/assetDataCatalogNames";
import { buildTemplateConfig } from "../../support/templateSynth";

jest.setTimeout(900_000);

// The add-on suppresses the generic grant shapes (`suppressCdkNagErrorsByGrantReadWrite`: any `s3:` action,
// any table `index/*`), so cdk-nag cannot catch an accidental wildcard on these roles. `assetDataCatalogIam.test.ts`
// is the guard for the exact scopes.
const IN_ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;

const CELLS: [string, TemplateName, boolean][] = [
    ["commercial", "commercial", false],
    ["commercial with the shared key", "commercial", true],
    ["govcloud with the add-on on", "govcloud", false],
    ["govcloud with the add-on and the shared key on", "govcloud", true],
    ["eusovereign with the add-on on", "eusovereign", false],
];

describe("no unsuppressed AwsSolutions finding in the add-on stack", () => {
    test.each(CELLS)("%s", (_label, name, kms) => {
        const s = synthTemplate(name, {
            nag: true,
            mutate: (c: any) => {
                enableAssetDataCatalog(c);
                if (kms) c.app.useKmsCmkEncryption.enabled = true;
            },
            mutateKey: `assetDataCatalogNag-${kms ? "kms" : "plain"}`,
        });
        // The add-on stack is in the synth.
        expect(s.countOfType("AWS::Glue::Database")).toBe(1);
        // Anti-vacuous: Nag visited the stack (it logs each suppression it applied there).
        expect(s.infos.some((i) => IN_ADDON_STACK.test(i.path))).toBe(true);
        const findings = s.errors.filter((e) => IN_ADDON_STACK.test(e.path));
        expect(findings.map((e) => `${e.path}: ${e.message}`)).toEqual([]);
    });

    test("commercial with every Lambda in the global VPC", () => {
        const s = synthTemplate("commercial", {
            nag: true,
            mutate: (c: any) => {
                enableAssetDataCatalog(c);
                c.app.useGlobalVpc.enabled = true;
                c.app.useGlobalVpc.useForAllLambdas = true;
            },
            mutateKey: "assetDataCatalogNag-vpc",
        });
        expect(s.countOfType("AWS::Glue::Database")).toBe(1);
        expect(s.infos.some((i) => IN_ADDON_STACK.test(i.path))).toBe(true);
        const findings = s.errors.filter((e) => IN_ADDON_STACK.test(e.path));
        expect(findings.map((e) => `${e.path}: ${e.message}`)).toEqual([]);
    });

    test("commercial with the Fargate extractor", () => {
        const s = synthTemplate("commercial", {
            nag: true,
            mutate: (c: any) => {
                enableAssetDataCatalog(c);
                c.app.useGlobalVpc.enabled = true;
                c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
            },
            mutateKey: "assetDataCatalogNagFargate",
        });
        expect(s.infos.some((i) => IN_ADDON_STACK.test(i.path))).toBe(true);
        const findings = s.errors.filter((e) => IN_ADDON_STACK.test(e.path));
        expect(findings.map((e) => `${e.path}: ${e.message}`)).toEqual([]);
    });

    test.each([
        ["commercial", false],
        ["govcloud", true],
    ] as [TemplateName, boolean][])(
        "%s with every ROS 2 compute sub-switch on (the batch job definition and its own role, kms %s)",
        (name, kms) => {
            const s = synthTemplate(name, {
                nag: true,
                mutate: (c: any) => {
                    enableAssetDataCatalog(c);
                    c.app.useKmsCmkEncryption.enabled = kms;
                    c.app.useGlobalVpc.enabled = true;
                    const block = c.app.addons.useAssetDataCatalog;
                    for (const n of [
                        "cameraExtraction",
                        "pointCloudExtraction",
                        "conversion",
                        "rangeReads",
                    ])
                        block.ros2[n].enabled = true;
                    block.catalog.useFargateExtractor = true;
                },
                mutateKey: `assetDataCatalogNagRos2-${name}-${kms}`,
            });
            expect(s.countOfType("AWS::Batch::JobDefinition")).toBe(2);
            expect(s.infos.some((i) => IN_ADDON_STACK.test(i.path))).toBe(true);
            const findings = s.errors.filter((e) => IN_ADDON_STACK.test(e.path));
            expect(findings.map((e) => `${e.path}: ${e.message}`)).toEqual([]);
        }
    );

    test("commercial with the image built in CodeBuild, the Fargate extractor and the shared key", () => {
        const s = synthTemplate("commercial", {
            nag: true,
            mutate: (c: any) => {
                enableAssetDataCatalog(c);
                c.app.useKmsCmkEncryption.enabled = true;
                c.app.useGlobalVpc.enabled = true;
                c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
                c.app.addons.useAssetDataCatalog.catalog.useCodeBuild = true;
            },
            mutateKey: "assetDataCatalogNagCodeBuild",
        });
        expect(s.countOfType("AWS::CodeBuild::Project")).toBeGreaterThan(0);
        expect(s.infos.some((i) => IN_ADDON_STACK.test(i.path))).toBe(true);
        const findings = s.errors.filter((e) => IN_ADDON_STACK.test(e.path));
        expect(findings.map((e) => `${e.path}: ${e.message}`)).toEqual([]);
    });

    test("[control] the Glue table wildcard is raised and reported suppressed", () => {
        const s = synthTemplate("commercial", {
            nag: true,
            mutate: enableAssetDataCatalog,
            mutateKey: "assetDataCatalogNag-plain",
        });
        const db = assetDataCatalogGlueDatabaseName(
            buildTemplateConfig("commercial", enableAssetDataCatalog)
        );
        const pattern = new RegExp(
            `^CdkNagSuppression\\[Resource::arn:.*:glue:.*:table/${db}/\\*\\]: AwsSolutions-IAM5 was triggered but suppressed`
        );
        expect(
            s.infos.filter((i) => IN_ADDON_STACK.test(i.path) && pattern.test(i.message)).length
        ).toBeGreaterThan(0);
    });

    test("control: the scan reads the annotations of a Nag synth", () => {
        const s = assetDataCatalogSynth("commercial");
        expect(s.errors).toEqual([]);
        const nag = synthTemplate("commercial", { nag: true });
        expect(nag.infos.length).toBeGreaterThan(0);
    });
});
