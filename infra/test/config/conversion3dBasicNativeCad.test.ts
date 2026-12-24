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

    test.each([
        ["aws", [...Config.DEFAULT_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES]],
        ["aws-us-gov", ["g6.4xlarge", "g6.8xlarge", "g6.16xlarge"]],
        ["aws-eusc", ["g6.4xlarge", "g6.8xlarge", "g6.16xlarge"]],
    ])(
        "in the %s partition, an absent or null instanceTypes takes the partition's default",
        (partition, expected) => {
            for (const block of [{}, { nvidiaCadConverter: { instanceTypes: null } }]) {
                const config = { ...appWith(block), env: { partition } };
                config.app.pipelines.useConversion3dBasic.nvidiaCadConverter = {
                    ...(block as any).nvidiaCadConverter,
                    enabled: true,
                };
                const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
                try {
                    resolve(config);
                    expect(warn).not.toHaveBeenCalled();
                } finally {
                    warn.mockRestore();
                }
                expect(
                    config.app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes
                ).toEqual(expected);
            }
        }
    );

    test("the restricted-partition default is the list the GovCloud and EU Sovereign templates ship", () => {
        expect([...Config.RESTRICTED_PARTITION_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES]).toEqual(
            (govcloudTemplate as any).app.pipelines.useConversion3dBasic.nvidiaCadConverter
                .instanceTypes
        );
        expect([...Config.RESTRICTED_PARTITION_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES]).toEqual(
            (eusovereignTemplate as any).app.pipelines.useConversion3dBasic.nvidiaCadConverter
                .instanceTypes
        );
        expect(Config.defaultNvidiaCadConverterInstanceTypes(undefined)).toEqual([
            ...Config.DEFAULT_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES,
        ]);
    });

    test("a list the config names is kept as written in every partition", () => {
        for (const partition of ["aws", "aws-us-gov", "aws-eusc"]) {
            const config = {
                ...appWith({ nvidiaCadConverter: { instanceTypes: ["g5.8xlarge"] } }),
                env: { partition },
            };
            resolve(config);
            expect(
                config.app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes
            ).toEqual(["g5.8xlarge"]);
        }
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

    describe("instance type fitness (GPU mode, converter enabled)", () => {
        const enabledApp = (instanceTypes: string[], maxMemoryGiB = 120, cpuOnly = false) => {
            const config = appWith({
                nvidiaCadConverter: { enabled: true, cpuOnlyWithLicense: cpuOnly, instanceTypes },
            });
            config.app.pipelines.useConversion3dBasic.batchTier.maxMemoryGiB = maxMemoryGiB;
            return config;
        };

        test("refuses a list with no type that has the memory for the largest rung", () => {
            expect(() => resolve(enabledApp(["g5.2xlarge"]))).toThrow(
                /instanceTypes has no instance type with the memory for the largest job \(120 GiB/
            );
            expect(() => resolve(enabledApp(["g5.4xlarge", "g6.4xlarge"]))).toThrow(
                /at least 128 GiB/
            );
            expect(() => resolve(enabledApp(["g5.xlarge"], 30))).toThrow(/at least 32 GiB/);
        });

        test("refuses a type outside the g and p families", () => {
            expect(() => resolve(enabledApp(["m5.large", "g5.8xlarge"]))).toThrow(
                /includes m5\.large, which is outside the g and p GPU instance families/
            );
        });

        test("accepts a list that holds one type with the memory, and the 30 GiB rung on a 2xlarge", () => {
            resolve(enabledApp(["g5.2xlarge", "g5.8xlarge"]));
            resolve(enabledApp(["g5.2xlarge"], 30));
            resolve(enabledApp(["g6e.4xlarge"]));
        });

        test("accepts an unlisted g or p type with a warning", () => {
            const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
            try {
                resolve(enabledApp(["g7e.2xlarge"]));
                expect(warn).toHaveBeenCalledWith(expect.stringContaining("g7e.2xlarge"));
            } finally {
                warn.mockRestore();
            }
        });

        test("is not checked when CPU-only is chosen or the converter is off", () => {
            resolve(enabledApp(["m5.large"], 120, true));
            resolve(
                appWith({ nvidiaCadConverter: { enabled: false, instanceTypes: ["m5.large"] } })
            );
        });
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
    ])("the %s template lists only g6 4xlarge and larger instance types", (_name, file: any) => {
        // AWS GovCloud (US-West) offers no G5 instance type in any Availability Zone, and no source shows
        // G5 in the EU Sovereign Cloud; G6 2xlarge to 16xlarge is offered in every GovCloud (US-West) AZ.
        const types: string[] =
            file.app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes;
        expect(types).toEqual(["g6.4xlarge", "g6.8xlarge", "g6.16xlarge"]);
    });

    test.each([
        ["GovCloud", govcloudTemplate],
        ["EU Sovereign", eusovereignTemplate],
    ])(
        "the %s template list passes the converter's checks with the converter on",
        (_name, file: any) => {
            const config = JSON.parse(JSON.stringify(file));
            const block = config.app.pipelines.useConversion3dBasic;
            block.batchTier.enabled = true;
            block.nvidiaCadConverter.enabled = true;
            const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
            try {
                expect(() => resolve(config)).not.toThrow();
                expect(warn).not.toHaveBeenCalled();
            } finally {
                warn.mockRestore();
            }
            expect(block.nvidiaCadConverter.instanceTypes).toEqual([
                "g6.4xlarge",
                "g6.8xlarge",
                "g6.16xlarge",
            ]);
        }
    );

    test.each(["govcloud", "eusovereign"] as const)(
        "the %s ConfigBuilder preset lists the same g6 instance types as its template",
        (profile) => {
            const cfg: any = makeDefaultConfig(profile);
            const block = cfg.app.pipelines.useConversion3dBasic;
            expect(block.nvidiaCadConverter.instanceTypes).toEqual([
                "g6.4xlarge",
                "g6.8xlarge",
                "g6.16xlarge",
            ]);
            block.batchTier.enabled = true;
            block.nvidiaCadConverter.enabled = true;
            const fired = evaluateRules(cfg)
                .map((rule: any) => rule.id)
                .filter((id: string) => id.startsWith("conversion-3dbasic-native-cad"));
            expect(fired).toEqual([]);
        }
    );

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
        expect(fired((b) => (b.nvidiaCadConverter.instanceTypes = ["g5.8xlarge"]))).toEqual([]);
        const enabledWith = (types: string[], maxMemoryGiB = 120, cpuOnly = false) =>
            fired((b) => {
                b.nvidiaCadConverter.enabled = true;
                b.nvidiaCadConverter.cpuOnlyWithLicense = cpuOnly;
                b.batchTier.enabled = true;
                b.batchTier.maxMemoryGiB = maxMemoryGiB;
                b.nvidiaCadConverter.instanceTypes = types;
            });
        expect(enabledWith(["g5.2xlarge"])).toContain(
            "conversion-3dbasic-native-cad-instance-fitness"
        );
        expect(enabledWith(["m5.large"], 30)).toContain(
            "conversion-3dbasic-native-cad-instance-fitness"
        );
        expect(enabledWith(["g5.2xlarge"], 30)).toEqual([]);
        expect(enabledWith(["g5.2xlarge", "g5.8xlarge"])).toEqual([]);
        expect(enabledWith(["g5.2xlarge"], 120, true)).toEqual([]);
        expect(fired((b) => (b.nvidiaCadConverter.enableAutoCadRevitInput = true))).toContain(
            "conversion-3dbasic-autocad-revit-needs-native-cad"
        );
    });
});
