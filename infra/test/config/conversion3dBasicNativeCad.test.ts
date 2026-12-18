/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Native CAD input of the 3D Basic Conversion pipeline (issue 2852):
 * `enableNativeCadInput`, `enableAutoCadRevitInput` and `nativeCad.useCodeBuild`. Each is absent = false
 * and otherwise a JSON boolean; native CAD needs the Batch tier, and AutoCAD and Revit need native CAD.
 * Every error names the key and the fix. The shipped config files carry the keys set to false and the
 * ConfigBuilder mirrors the defaults and the rules.
 */

import * as Config from "../../config/config";
import configJson from "../../config/config.json";
import commercialTemplate from "../../config/config.template.commercial.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";
import { makeDefaultConfig } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/defaults";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";

const PREFIX = "app.pipelines.useConversion3dBasic.";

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

describe("resolveConversion3dBasicNativeCad", () => {
    test("everything is off when the keys are absent, and the block is filled in", () => {
        const config = appWith({}, false);
        Config.resolveConversion3dBasicNativeCad(config);
        const block = config.app.pipelines.useConversion3dBasic;
        expect(block.enableNativeCadInput).toBe(false);
        expect(block.enableAutoCadRevitInput).toBe(false);
        expect(block.nativeCad).toEqual({ useCodeBuild: false });
    });

    test("null counts as absent", () => {
        const config = appWith(
            {
                enableNativeCadInput: null,
                enableAutoCadRevitInput: null,
                nativeCad: { useCodeBuild: null },
            },
            false
        );
        Config.resolveConversion3dBasicNativeCad(config);
        const block = config.app.pipelines.useConversion3dBasic;
        expect(block.enableNativeCadInput).toBe(false);
        expect(block.enableAutoCadRevitInput).toBe(false);
        expect(block.nativeCad.useCodeBuild).toBe(false);
        const nullBlock = appWith({ nativeCad: null }, false);
        Config.resolveConversion3dBasicNativeCad(nullBlock);
        expect(nullBlock.app.pipelines.useConversion3dBasic.nativeCad).toEqual({
            useCodeBuild: false,
        });
    });

    test("accepts native CAD with the Batch tier, with and without AutoCAD and Revit", () => {
        for (const autoCadRevit of [false, true]) {
            const config = appWith({
                enableNativeCadInput: true,
                enableAutoCadRevitInput: autoCadRevit,
                nativeCad: { useCodeBuild: true },
            });
            Config.resolveConversion3dBasicNativeCad(config);
            const block = config.app.pipelines.useConversion3dBasic;
            expect(block.enableNativeCadInput).toBe(true);
            expect(block.enableAutoCadRevitInput).toBe(autoCadRevit);
            expect(block.nativeCad.useCodeBuild).toBe(true);
        }
    });

    test.each(["enableNativeCadInput", "enableAutoCadRevitInput"])(
        "refuses a non-boolean %s and names the key",
        (key) => {
            for (const value of ["true", 1, 0, [], {}]) {
                expect(() =>
                    Config.resolveConversion3dBasicNativeCad(appWith({ [key]: value }))
                ).toThrow(
                    new RegExp(
                        `^Configuration Error: ${(PREFIX + key).replace(
                            /\./g,
                            "\\."
                        )} must be true or false`
                    )
                );
            }
        }
    );

    test("refuses a non-boolean nativeCad.useCodeBuild and a nativeCad that is not an object", () => {
        for (const value of ["true", 1, []]) {
            expect(() =>
                Config.resolveConversion3dBasicNativeCad(
                    appWith({ nativeCad: { useCodeBuild: value } })
                )
            ).toThrow(
                /^Configuration Error: app\.pipelines\.useConversion3dBasic\.nativeCad\.useCodeBuild must be true or false/
            );
        }
        for (const value of ["yes", 1, true, []]) {
            expect(() =>
                Config.resolveConversion3dBasicNativeCad(appWith({ nativeCad: value }))
            ).toThrow(
                /^Configuration Error: app\.pipelines\.useConversion3dBasic\.nativeCad must be an object/
            );
        }
    });

    test("native CAD without the Batch tier names both keys and the fix", () => {
        expect(() =>
            Config.resolveConversion3dBasicNativeCad(appWith({ enableNativeCadInput: true }, false))
        ).toThrow(
            /enableNativeCadInput requires app\.pipelines\.useConversion3dBasic\.batchTier\.enabled to be true.*Enable the Batch tier.*or set enableNativeCadInput to false/
        );
    });

    test("AutoCAD and Revit without native CAD names both keys and the fix", () => {
        expect(() =>
            Config.resolveConversion3dBasicNativeCad(appWith({ enableAutoCadRevitInput: true }))
        ).toThrow(
            /enableAutoCadRevitInput requires app\.pipelines\.useConversion3dBasic\.enableNativeCadInput to be true.*or set enableAutoCadRevitInput to false/
        );
    });

    test("the useCodeBuild flag alone is accepted while native CAD is off", () => {
        const config = appWith({ nativeCad: { useCodeBuild: true } }, false);
        expect(() => Config.resolveConversion3dBasicNativeCad(config)).not.toThrow();
    });
});

describe("the shipped config files and the ConfigBuilder", () => {
    test.each([
        ["config.json", configJson],
        ["config.template.commercial.json", commercialTemplate],
        ["config.template.govcloud.json", govcloudTemplate],
        ["config.template.eusovereign.json", eusovereignTemplate],
    ])("%s keeps native CAD off and the image build on the host", (_name, file: any) => {
        const block = file.app.pipelines.useConversion3dBasic;
        expect(block.enableNativeCadInput).toBe(false);
        expect(block.enableAutoCadRevitInput).toBe(false);
        expect(block.nativeCad).toEqual({ useCodeBuild: false });
    });

    test.each(["commercial", "govcloud", "eusovereign"] as const)(
        "the %s ConfigBuilder preset keeps native CAD off",
        (profile) => {
            const block = (makeDefaultConfig(profile) as any).app.pipelines.useConversion3dBasic;
            expect(block.enableNativeCadInput).toBe(false);
            expect(block.enableAutoCadRevitInput).toBe(false);
            expect(block.nativeCad.useCodeBuild).toBe(false);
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
        expect(fired((b) => (b.enableNativeCadInput = "true"))).toContain(
            "conversion-3dbasic-native-cad-boolean"
        );
        expect(fired((b) => (b.enableNativeCadInput = true))).toContain(
            "conversion-3dbasic-native-cad-needs-batch-tier"
        );
        expect(
            fired((b) => {
                b.enableNativeCadInput = true;
                b.batchTier.enabled = true;
            })
        ).toEqual([]);
        expect(fired((b) => (b.enableAutoCadRevitInput = true))).toContain(
            "conversion-3dbasic-autocad-revit-needs-native-cad"
        );
    });
});
