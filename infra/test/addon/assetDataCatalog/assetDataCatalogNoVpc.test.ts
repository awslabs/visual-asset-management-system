/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The default commercial configuration, with the Asset Data Catalog add-on on, creates no VPC (owner
 * rule 2026-12-08: a default VPC requirement would flip the commercial default to off). This pins the
 * principle against the whole app: the default synth holds no `AWS::EC2::VPC`, NAT gateway or interface
 * endpoint, and the same synth with the global VPC switched on does (the control). It also holds every
 * template of the default synth, the add-on stack included, under the CloudFormation per-template
 * ceilings (DD-2): 500 resources and 1,000,000 bytes, the size held to the 900,000-byte budget of
 * `apiStackCeilings.test.ts`.
 */

import { buildTemplateConfig, synthTemplate } from "../../support/templateSynth";

jest.setTimeout(900_000);

describe("the default commercial configuration needs no VPC", () => {
    test("the default commercial configuration has the add-on on and the global VPC off", () => {
        const cfg = buildTemplateConfig("commercial");
        expect(cfg.app.addons.useAssetDataCatalog.enabled).toBe(true);
        expect(cfg.app.useGlobalVpc.enabled).toBe(false);
    });

    test("the control: the global VPC on creates a VPC", () => {
        const withVpc = synthTemplate("commercial", {
            mutate: (c) => {
                c.app.useGlobalVpc.enabled = true;
            },
            mutateKey: "edhFootprintVpcOnly",
        });
        expect(withVpc.countOfType("AWS::EC2::VPC")).toBeGreaterThan(0);
    });

    test("the default synth creates no VPC", () => {
        expect(synthTemplate("commercial").countOfType("AWS::EC2::VPC")).toBe(0);
    });
});

describe("the default commercial configuration stays under the CloudFormation ceilings", () => {
    const CFN_RESOURCES_PER_TEMPLATE = 500;
    const TEMPLATE_BODY_BUDGET = 900_000;

    const sizes = () =>
        Object.entries(synthTemplate("commercial").templates).map(([name, template]) => ({
            name,
            resources: Object.keys((template as any).Resources ?? {}).length,
            bytes: JSON.stringify(template).length,
        }));

    test("the add-on stack is in the synth and is small", () => {
        const addon = sizes().filter((t) => /AssetDataCatalogBuilderNestedStack/.test(t.name));
        expect(addon).toHaveLength(1);
        // The data plane (Glue database and table, partition index, results bucket and policy, workgroup,
        // log group, custom resource role and provider), the compute (five functions, the launcher, six
        // queues, mappings, two schedules, five alarms and their roles) and the catalog pipeline (ten functions
        // and their roles, the state machine, the registration): 103 resources against a ceiling of 500. The
        // band flags a doubling long before the ceiling.
        expect(addon[0].resources).toBeGreaterThan(5);
        expect(addon[0].resources).toBeLessThan(200);
    });

    test("no template reaches a CloudFormation ceiling", () => {
        for (const t of sizes()) {
            expect({ name: t.name, ok: t.resources < CFN_RESOURCES_PER_TEMPLATE }).toEqual({
                name: t.name,
                ok: true,
            });
            expect({ name: t.name, ok: t.bytes < TEMPLATE_BODY_BUDGET }).toEqual({
                name: t.name,
                ok: true,
            });
        }
    });

    test("the default synth has no NAT gateway and no interface endpoint", () => {
        const s = synthTemplate("commercial");
        expect(s.countOfType("AWS::EC2::NatGateway")).toBe(0);
        expect(s.ofType("AWS::EC2::VPCEndpoint")).toEqual([]);
    });
});
