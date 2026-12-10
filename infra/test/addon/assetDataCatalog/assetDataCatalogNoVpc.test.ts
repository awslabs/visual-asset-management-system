/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The default commercial configuration, with the Asset Data Catalog add-on on, creates no VPC (owner
 * rule 2026-12-08: a default VPC requirement would flip the commercial default to off). The add-on
 * builds no resources yet, so this pins the principle against the whole app: the default synth holds no
 * `AWS::EC2::VPC`, and the same synth with the global VPC switched on does (the control).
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
