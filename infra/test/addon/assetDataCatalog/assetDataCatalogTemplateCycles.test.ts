/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * No synthesized template has a resource cycle (what CloudFormation refuses at change-set creation as
 * "Circular dependency between resources"), and the add-on's two schedule rules have fixed, unique,
 * short names that their invoke permissions name by an ARN built from the name.
 */

import { ALL_TEMPLATES, Resource, TemplateName, synthTemplate } from "../../support/templateSynth";
import { findCycles } from "../../support/templateCycles";
import { assetDataCatalogSynth, disableAssetDataCatalog } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;
const inAddon = (resources: Resource[]) => resources.filter((r) => ADDON_STACK.test(r.stack));

describe("the cycle check reads references", () => {
    test("finds a cycle through Ref, GetAtt, Sub and DependsOn, and none in a chain", () => {
        const cyc = (a: any, b: any) => ({ Resources: { A: a, B: b } });
        expect(
            findCycles(cyc({ Properties: { X: { Ref: "B" } } }, { DependsOn: "A" }))
        ).toHaveLength(1);
        expect(
            findCycles(
                cyc({ Properties: { X: { "Fn::GetAtt": ["B", "Arn"] } } }, { DependsOn: ["A"] })
            )
        ).toHaveLength(1);
        expect(
            findCycles(
                cyc(
                    { Properties: { X: { "Fn::Sub": "x/${B.Arn}" } } },
                    { Properties: { Y: { Ref: "A" } } }
                )
            )
        ).toHaveLength(1);
        expect(
            findCycles(cyc({ Properties: { X: { Ref: "B" } } }, { Properties: { Y: "z" } }))
        ).toEqual([]);
    });

    test("finds the earlier cycle shape: a rule that depends on a permission naming the rule by GetAtt", () => {
        const template = {
            Resources: {
                Rule: { Type: "AWS::Events::Rule", DependsOn: ["Perm"] },
                Perm: {
                    Type: "AWS::Lambda::Permission",
                    Properties: { SourceArn: { "Fn::GetAtt": ["Rule", "Arn"] } },
                },
            },
        };
        expect(findCycles(template)).toHaveLength(1);
    });
});

describe.each(ALL_TEMPLATES)("the full-app synth with the add-on on, %s", (name: TemplateName) => {
    test("no template of any stack has a resource cycle", () => {
        const s = assetDataCatalogSynth(name);
        const entries = Object.entries(s.templates);
        expect(entries.length).toBeGreaterThan(10);
        // The add-on's nested template is among those checked.
        expect(entries.some(([key]) => ADDON_STACK.test(key))).toBe(true);
        const found = entries.flatMap(([key, template]) =>
            findCycles(template).map((cycle) => `${key}: ${cycle.join(" -> ")}`)
        );
        expect(found).toEqual([]);
    });
});

// A synth and jest cannot prove a change set is valid; a live change set is the final proof. This is the
// offline check over every emitted template of the cells that change the add-on's IAM and VPC.
const CYCLE_CELLS: [string, TemplateName, (c: any) => void][] = [
    ["add-on off", "commercial", (c: any) => disableAssetDataCatalog(c)],
    ["shared key on", "commercial", (c: any) => (c.app.useKmsCmkEncryption.enabled = true)],
    [
        "every Lambda in the VPC, key on, Fargate extractor",
        "commercial",
        (c: any) => {
            c.app.useKmsCmkEncryption.enabled = true;
            c.app.useGlobalVpc.enabled = true;
            c.app.useGlobalVpc.useForAllLambdas = true;
            c.app.useGlobalVpc.addVpcEndpoints = true;
            c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
        },
    ],
    [
        "govcloud, key on, every Lambda in the VPC",
        "govcloud",
        (c: any) => {
            c.app.useKmsCmkEncryption.enabled = true;
            c.app.useGlobalVpc.enabled = true;
            c.app.useGlobalVpc.useForAllLambdas = true;
        },
    ],
];

describe.each(CYCLE_CELLS)("no resource cycle: %s", (label, name, mutate) => {
    test("no template of any stack has a resource cycle", () => {
        const s = synthTemplate(name, { mutate, mutateKey: `catalogCycle::${label}` });
        const entries = Object.entries(s.templates);
        expect(entries.length).toBeGreaterThan(10);
        const found = entries.flatMap(([key, template]) =>
            findCycles(template).map((cycle) => `${key}: ${cycle.join(" -> ")}`)
        );
        expect(found).toEqual([]);
    });
});

describe("the schedule rules' names", () => {
    test.each(ALL_TEMPLATES)(
        "are fixed, unique and within 64 characters with a long base name on %s",
        (name) => {
            const s = assetDataCatalogSynth(name, {
                mutate: (c: any) => {
                    c.app.baseStackName = "a-rather-long-base-name-of-thirty";
                },
                mutateKey: "longBaseName",
            });
            const rules = inAddon(s.ofType("AWS::Events::Rule"));
            expect(rules).toHaveLength(2);
            const names = rules.map((r) => r.properties.Name);
            for (const n of names) {
                expect(typeof n).toBe("string");
                expect(n.length).toBeLessThanOrEqual(64);
                expect(n).toMatch(/^[A-Za-z0-9-]+$/);
            }
            expect(new Set(names).size).toBe(2);
            // Each permission names its rule by the ARN built from the name, with the partition as a reference.
            const permissions = inAddon(s.ofType("AWS::Lambda::Permission")).filter(
                (p) => p.properties.Principal === "events.amazonaws.com"
            );
            expect(permissions).toHaveLength(2);
            for (const rule of rules) {
                const own = permissions.filter((p) =>
                    JSON.stringify(p.properties.SourceArn).includes(rule.properties.Name)
                );
                expect(own).toHaveLength(1);
                expect(JSON.stringify(own[0].properties.SourceArn)).toContain(
                    '"Ref":"AWS::Partition"'
                );
                expect(JSON.stringify(own[0].properties.SourceArn)).not.toContain("Fn::GetAtt");
            }
        }
    );
});
