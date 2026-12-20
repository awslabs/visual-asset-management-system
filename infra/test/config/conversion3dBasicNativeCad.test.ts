/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The NVIDIA converter block of the 3D Basic Conversion pipeline (issue 2852),
 * `app.pipelines.useConversion3dBasic.nvidiaCadConverter`: `enabled`, `enableAutoCadRevitInput`,
 * `cpuOnlyWithLicense`, `useCodeBuild` and `instanceTypes`. Each flag is absent = false and otherwise a
 * JSON boolean; the converter needs the Batch tier, and AutoCAD and Revit need the converter. The three
 * keys the block replaced fail with a message naming the new key. Every error names the key and the fix.
 * The shipped config files carry the block with the flags set to false and the ConfigBuilder mirrors the
 * defaults and the rules.
 */

import * as Config from "../../config/config";
import configJson from "../../config/config.json";
import commercialTemplate from "../../config/config.template.commercial.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";
import { makeDefaultConfig } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/defaults";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";

const PREFIX = "app.pipelines.useConversion3dBasic.";
const BLOCK = PREFIX + "nvidiaCadConverter.";

function appWith(block: Record<string, unknown>, batchTier = true): any {
    return {
        app: {
            pipelines: {
                useConversion3dBasic: {
                    enabled: true,
                    batchTier: { enabled: batchTier, maxMemoryGiB: 120 },
                    ...block,
                },
            },
        },
    };
}

const resolve = (config: any) => Config.resolveConversion3dBasicNvidiaCadConverter(config);

describe("resolveConversion3dBasicNvidiaCadConverter", () => {
    test("everything is off when the block is absent, and the block is filled in", () => {
        const config = appWith({}, false);
        resolve(config);
        expect(config.app.pipelines.useConversion3dBasic.nvidiaCadConverter).toEqual({
            enabled: false,
            enableAutoCadRevitInput: false,
            cpuOnlyWithLicense: false,
            useCodeBuild: false,
            instanceTypes: [...Config.DEFAULT_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES],
        });
    });

    test("null counts as absent, for the block and for each key", () => {
        const config = appWith(
            {
                nvidiaCadConverter: {
                    enabled: null,
                    enableAutoCadRevitInput: null,
                    cpuOnlyWithLicense: null,
                    useCodeBuild: null,
                    instanceTypes: null,
                },
            },
            false
        );
        resolve(config);
        const block = config.app.pipelines.useConversion3dBasic.nvidiaCadConverter;
        expect(block.enabled).toBe(false);
        expect(block.enableAutoCadRevitInput).toBe(false);
        expect(block.cpuOnlyWithLicense).toBe(false);
        expect(block.useCodeBuild).toBe(false);
        expect(block.instanceTypes.length).toBeGreaterThan(0);
        const nullBlock = appWith({ nvidiaCadConverter: null }, false);
        resolve(nullBlock);
        expect(nullBlock.app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled).toBe(false);
    });

    test("accepts the converter with the Batch tier, with and without AutoCAD and Revit and CPU-only", () => {
        for (const autoCadRevit of [false, true]) {
            for (const cpuOnly of [false, true]) {
                const config = appWith({
                    nvidiaCadConverter: {
                        enabled: true,
                        enableAutoCadRevitInput: autoCadRevit,
                        cpuOnlyWithLicense: cpuOnly,
                        useCodeBuild: true,
                    },
                });
                resolve(config);
                const block = config.app.pipelines.useConversion3dBasic.nvidiaCadConverter;
                expect(block.enabled).toBe(true);
                expect(block.enableAutoCadRevitInput).toBe(autoCadRevit);
                expect(block.cpuOnlyWithLicense).toBe(cpuOnly);
                expect(block.useCodeBuild).toBe(true);
            }
        }
    });

    test.each(["enabled", "enableAutoCadRevitInput", "cpuOnlyWithLicense", "useCodeBuild"])(
        "refuses a non-boolean %s and names the key",
        (key) => {
            for (const value of ["true", 1, 0, [], {}]) {
                expect(() => resolve(appWith({ nvidiaCadConverter: { [key]: value } }))).toThrow(
                    `Configuration Error: ${BLOCK + key} must be true or false`
                );
            }
        }
    );

    test("refuses a block that is not an object", () => {
        for (const value of ["yes", 1, true, []]) {
            expect(() => resolve(appWith({ nvidiaCadConverter: value }))).toThrow(
                /^Configuration Error: app\.pipelines\.useConversion3dBasic\.nvidiaCadConverter must be an object/
            );
        }
    });

    test("refuses instanceTypes that are not a non-empty array of instance type names", () => {
        for (const value of [[], "g5.4xlarge", [1], ["g5"], ["g5.4xlarge", ""], [null]]) {
            expect(() =>
                resolve(appWith({ nvidiaCadConverter: { instanceTypes: value } }))
            ).toThrow(
                /^Configuration Error: app\.pipelines\.useConversion3dBasic\.nvidiaCadConverter\.instanceTypes must be a non-empty array of EC2 instance type names/
            );
        }
        const config = appWith({ nvidiaCadConverter: { instanceTypes: ["g6e.4xlarge"] } });
        resolve(config);
        expect(config.app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes).toEqual([
            "g6e.4xlarge",
        ]);
    });

    test("the converter without the Batch tier names both keys and the fix", () => {
        expect(() => resolve(appWith({ nvidiaCadConverter: { enabled: true } }, false))).toThrow(
            /nvidiaCadConverter\.enabled requires app\.pipelines\.useConversion3dBasic\.batchTier\.enabled to be true.*Enable the Batch tier.*or set nvidiaCadConverter\.enabled to false/
        );
    });

    test("AutoCAD and Revit without the converter names both keys and the fix", () => {
        expect(() =>
            resolve(appWith({ nvidiaCadConverter: { enableAutoCadRevitInput: true } }))
        ).toThrow(
            /nvidiaCadConverter\.enableAutoCadRevitInput requires app\.pipelines\.useConversion3dBasic\.nvidiaCadConverter\.enabled to be true.*or set enableAutoCadRevitInput to false/
        );
    });

    test("the other flags alone are accepted while the converter is off", () => {
        const config = appWith(
            { nvidiaCadConverter: { useCodeBuild: true, cpuOnlyWithLicense: true } },
            false
        );
        expect(() => resolve(config)).not.toThrow();
    });

    test.each([
        ["enableNativeCadInput", true, "nvidiaCadConverter.enabled"],
        ["enableAutoCadRevitInput", false, "nvidiaCadConverter.enableAutoCadRevitInput"],
        ["nativeCad", { useCodeBuild: true }, "nvidiaCadConverter.useCodeBuild"],
    ])("a config that still has %s fails and names the new key", (oldKey, value, newKey) => {
        expect(() => resolve(appWith({ [oldKey]: value }))).toThrow(
            `Configuration Error: ${PREFIX + oldKey} was replaced by ${PREFIX + newKey}`
        );
    });
});

describe("the shipped config files and the ConfigBuilder", () => {
    test.each([
        ["config.json", configJson],
        ["config.template.commercial.json", commercialTemplate],
        ["config.template.govcloud.json", govcloudTemplate],
        ["config.template.eusovereign.json", eusovereignTemplate],
    ])(
        "%s keeps the converter off, on GPU instances, with the image built on the host",
        (_name, file: any) => {
            const block = file.app.pipelines.useConversion3dBasic;
            expect(block.enableNativeCadInput).toBeUndefined();
            expect(block.enableAutoCadRevitInput).toBeUndefined();
            expect(block.nativeCad).toBeUndefined();
            expect(block.nvidiaCadConverter).toMatchObject({
                enabled: false,
                enableAutoCadRevitInput: false,
                cpuOnlyWithLicense: false,
                useCodeBuild: false,
            });
        }
    );

    test.each([
        ["GovCloud", govcloudTemplate],
        ["EU Sovereign", eusovereignTemplate],
    ])("the %s template lists only 4xlarge and larger instance types", (_name, file: any) => {
        const types: string[] =
            file.app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes;
        expect(types.length).toBeGreaterThan(0);
        for (const type of types) {
            expect(type).toMatch(/^g[56]\.(4|8|16)xlarge$/);
        }
    });

    test.each(["commercial", "govcloud", "eusovereign"] as const)(
        "the %s ConfigBuilder preset keeps the converter off",
        (profile) => {
            const block = (makeDefaultConfig(profile) as any).app.pipelines.useConversion3dBasic;
            expect(block.nvidiaCadConverter.enabled).toBe(false);
            expect(block.nvidiaCadConverter.enableAutoCadRevitInput).toBe(false);
            expect(block.nvidiaCadConverter.cpuOnlyWithLicense).toBe(false);
            expect(block.nvidiaCadConverter.useCodeBuild).toBe(false);
        }
    );

    test("the ConfigBuilder rules fire where config.ts throws", () => {
        const fired = (mutate: (block: any) => void) => {
            const cfg: any = makeDefaultConfig("commercial");
            mutate(cfg.app.pipelines.useConversion3dBasic);
            return evaluateRules(cfg)
                .map((rule: any) => rule.id)
                .filter(
                    (id: string) =>
                        id.startsWith("conversion-3dbasic-native-cad") ||
                        id.startsWith("conversion-3dbasic-autocad")
                );
        };
        expect(fired(() => undefined)).toEqual([]);
        expect(fired((b) => (b.nvidiaCadConverter.enabled = "true"))).toContain(
            "conversion-3dbasic-native-cad-boolean"
        );
        expect(fired((b) => (b.nvidiaCadConverter.cpuOnlyWithLicense = "true"))).toContain(
            "conversion-3dbasic-native-cad-boolean"
        );
        expect(fired((b) => (b.nvidiaCadConverter.enabled = true))).toContain(
            "conversion-3dbasic-native-cad-needs-batch-tier"
        );
        expect(
            fired((b) => {
                b.nvidiaCadConverter.enabled = true;
                b.batchTier.enabled = true;
            })
        ).toEqual([]);
        expect(fired((b) => (b.nvidiaCadConverter.instanceTypes = []))).toContain(
            "conversion-3dbasic-native-cad-instance-types"
        );
        expect(fired((b) => (b.nvidiaCadConverter.instanceTypes = ["g5 4xlarge"]))).toContain(
            "conversion-3dbasic-native-cad-instance-types"
        );
        expect(fired((b) => (b.nvidiaCadConverter.instanceTypes = ["g5.4xlarge"]))).toEqual([]);
        expect(fired((b) => (b.nvidiaCadConverter.enableAutoCadRevitInput = true))).toContain(
            "conversion-3dbasic-autocad-revit-needs-native-cad"
        );
    });
});
