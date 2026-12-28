/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Cosmos3-Edge tier, the Cosmos 3 reasoning registrations and the Cosmos 2.x deprecation.
 *
 * - `edge4B` and `edgeReason4B` share one one-GPU compute environment whose pool is the intersection of
 *   their lists; `nano16B` and `nanoReason16B` share the Nano environment the same way, which leaves the
 *   Nano pool exactly as it was while only `nano16B` is enabled.
 * - Every enabled Cosmos Predict 2.5, Transfer 2.5 or Reason 2 key carries one synth warning naming the
 *   key, v2.8.0, v2.9.0 and its replacement; with none enabled there is none, and with
 *   `useNvidiaCosmos.enabled` off there is none either, because the family gate (#3171) then deploys
 *   no Cosmos 2.x model even when Cosmos 3 builds the nested stack.
 * - getConfig() rejects an empty shared pool, a type too small for the job, and an empty list, and fills
 *   in the new keys, disabled, for a configuration written before they existed.
 *
 * Pools and job definitions are asserted on the emitted resources; getConfig() rules through getConfig()
 * itself (the synth harness does not call it, see cosmos3SuperInstanceTypes.test.ts).
 */

import * as fs from "fs";
import { SynthResult, synthTemplate } from "../support/templateSynth";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import { newTestApp } from "../support/testApp";
import { makeDefaultConfig } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/defaults";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

const OMNI_KEYS = [
    "nano16B",
    "super64B",
    "superText2Image64B",
    "superImage2Video64B",
    "edge4B",
    "edgeReason4B",
    "nanoReason16B",
];
const EDGE_DEFAULT = ["g6e.2xlarge", "g6e.4xlarge", "g5.4xlarge", "g5.8xlarge"];
const NANO_DEFAULT = ["g6e.12xlarge", "g6e.24xlarge", "g6e.48xlarge"];

/** Enable Cosmos 3 with the named keys on, optionally overriding their instanceTypes. */
function cosmos3(keys: string[], overrides: Record<string, string[]> = {}) {
    return (c: any) => {
        c.app.useGlobalVpc.enabled = true;
        const omni = c.app.pipelines.useNvidiaCosmos3;
        omni.enabled = true;
        for (const name of OMNI_KEYS) {
            omni.modelsOmni[name].enabled = keys.includes(name);
            omni.modelsOmni[name].autoRegisterWithVAMS = false;
            if (overrides[name]) omni.modelsOmni[name].instanceTypes = overrides[name];
        }
    };
}

function pool(synth: SynthResult, idPattern: RegExp): string[] {
    const matches = synth
        .ofType("AWS::Batch::ComputeEnvironment")
        .filter((e) => idPattern.test(e.logicalId));
    expect(matches.length).toBe(1);
    return (matches[0].properties as any).ComputeResources.InstanceTypes;
}

/** The job definition of one Cosmos 3 model key (construct id `BatchJobDef-<modelKey>`). */
function jobDefinition(synth: SynthResult, modelKey: string): any {
    const matches = synth
        .ofType("AWS::Batch::JobDefinition")
        .filter((e) => e.logicalId.includes(`BatchJobDef${modelKey}`));
    expect(matches.length).toBe(1);
    return (matches[0].properties as any).ContainerProperties;
}

function env(container: any): Record<string, string> {
    return Object.fromEntries(
        (container.Environment as any[]).map((e) => [e.Name, String(e.Value)])
    );
}

describe("Cosmos3-Edge compute environment", () => {
    test("[control] Edge alone emits one Edge environment with edge4B's list", () => {
        const synth = synthTemplate("commercial", {
            mutate: cosmos3(["edge4B"]),
            mutateKey: "cosmos3-edge-only",
        });
        expect(pool(synth, /Cosmos3GpuComputeEnvEdge/)).toEqual(EDGE_DEFAULT);
    });

    test("the Edge job reserves one GPU and fits the smallest shipped type", () => {
        const synth = synthTemplate("commercial", {
            mutate: cosmos3(["edge4B"]),
            mutateKey: "cosmos3-edge-only",
        });
        const container = jobDefinition(synth, "edge4B");
        expect(container.ResourceRequirements).toEqual([{ Type: "GPU", Value: "1" }]);
        expect(container.Vcpus).toBe(Config.COSMOS3_EDGE_JOB_VCPUS);
        expect(container.Memory).toBe(Config.COSMOS3_EDGE_JOB_MEMORY_MIB);
        expect(Config.COSMOS3_EDGE_JOB_MEMORY_MIB).toBeLessThanOrEqual(
            Config.estimatedRegisteredMemoryMiB(65536)
        );
        expect(Config.COSMOS3_EDGE_JOB_VCPUS).toBeLessThanOrEqual(8);
        expect(env(container)).toMatchObject({ MODEL_VARIANT: "edge", NUM_GPUS: "1" });
        expect(env(container)).not.toHaveProperty("NCCL_SOCKET_IFNAME");
    });

    test("the reasoning key shares the Edge environment, pool by intersection", () => {
        const synth = synthTemplate("commercial", {
            mutate: cosmos3(["edge4B", "edgeReason4B"], { edgeReason4B: ["g6e.2xlarge"] }),
            mutateKey: "cosmos3-edge-and-reason-narrowed",
        });
        expect(pool(synth, /Cosmos3GpuComputeEnvEdge/)).toEqual(["g6e.2xlarge"]);
        const container = jobDefinition(synth, "edgeReason4B");
        expect(env(container)).toMatchObject({
            MODEL_VARIANT: "edge-reason",
            TASK_MODE: "reasoner",
            NUM_GPUS: "1",
        });
    });

    test("without an Edge key no Edge environment is emitted", () => {
        const synth = synthTemplate("commercial", {
            mutate: cosmos3(["nano16B"]),
            mutateKey: "cosmos3-nano-only",
        });
        expect(
            synth
                .ofType("AWS::Batch::ComputeEnvironment")
                .filter((e) => /Cosmos3GpuComputeEnvEdge/.test(e.logicalId))
        ).toEqual([]);
    });
});

describe("Cosmos 3 Nano environment with the reasoning key", () => {
    test("[control] nano16B alone keeps its own list", () => {
        const synth = synthTemplate("commercial", {
            mutate: cosmos3(["nano16B"]),
            mutateKey: "cosmos3-nano-only",
        });
        expect(pool(synth, /Cosmos3GpuComputeEnv(?!Edge|Super)/)).toEqual(NANO_DEFAULT);
    });

    test("equal lists leave the Nano pool unchanged", () => {
        const synth = synthTemplate("commercial", {
            mutate: cosmos3(["nano16B", "nanoReason16B"]),
            mutateKey: "cosmos3-nano-and-reason",
        });
        expect(pool(synth, /Cosmos3GpuComputeEnv(?!Edge|Super)/)).toEqual(NANO_DEFAULT);
        const container = jobDefinition(synth, "nanoReason16B");
        expect(container.ResourceRequirements).toEqual([
            { Type: "GPU", Value: String(Config.COSMOS3_NANO_GPU_COUNT) },
        ]);
        expect(env(container)).toMatchObject({
            MODEL_VARIANT: "nano-reason",
            TASK_MODE: "reasoner",
        });
    });

    test("a narrower reasoning list narrows the shared pool", () => {
        const synth = synthTemplate("commercial", {
            mutate: cosmos3(["nano16B", "nanoReason16B"], { nanoReason16B: ["g6e.24xlarge"] }),
            mutateKey: "cosmos3-nano-reason-narrowed",
        });
        expect(pool(synth, /Cosmos3GpuComputeEnv(?!Edge|Super)/)).toEqual(["g6e.24xlarge"]);
    });

    test("the reasoning key alone sizes the Nano pool", () => {
        const synth = synthTemplate("commercial", {
            mutate: cosmos3(["nanoReason16B"], { nanoReason16B: ["g6e.48xlarge"] }),
            mutateKey: "cosmos3-nano-reason-only",
        });
        expect(pool(synth, /Cosmos3GpuComputeEnv(?!Edge|Super)/)).toEqual(["g6e.48xlarge"]);
    });
});

describe("Cosmos 2.x deprecation warning", () => {
    function cosmos2(keys: string[]) {
        return (c: any) => {
            c.app.useGlobalVpc.enabled = true;
            const cosmos = c.app.pipelines.useNvidiaCosmos;
            cosmos.enabled = true;
            cosmos.useCodeBuild = true;
            for (const group of ["modelsPredict", "modelsTransfer", "modelsReason"]) {
                for (const [name, block] of Object.entries<any>(cosmos[group])) {
                    block.enabled = keys.includes(`${group}.${name}`);
                    block.autoRegisterWithVAMS = false;
                }
            }
        };
    }
    const deprecations = (synth: SynthResult) =>
        synth.warnings.filter((w) => w.message.includes("is deprecated in v2.8.0"));

    test("one warning per enabled key, naming the key, both releases and the replacement", () => {
        const keys = Config.COSMOS2_DEPRECATED_MODEL_KEYS.map((entry) => entry.key);
        const synth = synthTemplate("commercial", {
            mutate: cosmos2(keys),
            mutateKey: "cosmos2-all-deprecated-on",
        });
        const found = deprecations(synth);
        expect(found.length).toBe(keys.length);
        for (const { key, replacement } of Config.COSMOS2_DEPRECATED_MODEL_KEYS) {
            const message = found.find((w) => w.message.includes(`useNvidiaCosmos.${key} `));
            expect(message?.message).toContain("planned for removal in v2.9.0");
            expect(message?.message).toContain(replacement);
        }
    });

    test("a single enabled key warns once", () => {
        const synth = synthTemplate("commercial", {
            mutate: cosmos2(["modelsReason.reason2B"]),
            mutateKey: "cosmos2-reason2b-only",
        });
        expect(deprecations(synth).map((w) => w.message)).toEqual([
            expect.stringContaining("useNvidiaCosmos.modelsReason.reason2B "),
        ]);
    });

    test("with every Cosmos 2.x key off there is no deprecation warning", () => {
        const synth = synthTemplate("commercial", {
            mutate: cosmos3(["edge4B", "edgeReason4B", "nanoReason16B", "nano16B"]),
            mutateKey: "cosmos3-new-keys-no-cosmos2",
        });
        expect(deprecations(synth)).toEqual([]);
    });

    test("the shipped commercial template carries none", () => {
        expect(deprecations(synthTemplate("commercial"))).toEqual([]);
    });

    test("with the family off and Cosmos 3 on, enabled Transfer and Reason keys do not warn", () => {
        const synth = synthTemplate("commercial", {
            mutate: (c: any) => {
                cosmos3(["edge4B"])(c);
                cosmos2([
                    "modelsReason.reason2B",
                    "modelsReason.reason8B",
                    "modelsTransfer.transfer2B",
                ])(c);
                c.app.pipelines.useNvidiaCosmos.enabled = false;
            },
            mutateKey: "cosmos2-family-off-keys-on-cosmos3-on",
        });
        expect(deprecations(synth)).toEqual([]);
        // The family gate builds none of them: no Cosmos 2.x Batch job definition is emitted.
        expect(
            synth
                .ofType("AWS::Batch::JobDefinition")
                .filter((e) => /CosmosReason|CosmosTransfer|CosmosPredict/.test(e.logicalId))
        ).toEqual([]);
    });
});

describe("enabledDeprecatedCosmos2Keys follows the family gate", () => {
    const keysOn = (familyOn: boolean, cosmos3On: boolean) => ({
        useNvidiaCosmos: {
            enabled: familyOn,
            modelsPredict: { text2world2B_v2: { enabled: true } },
            modelsTransfer: { transfer2B: { enabled: true } },
            modelsReason: { reason2B: { enabled: true }, reason8B: { enabled: false } },
        },
        useNvidiaCosmos3: { enabled: cosmos3On },
    });

    test("[control] family on: every enabled key, Predict included", () => {
        expect(Config.enabledDeprecatedCosmos2Keys(keysOn(true, false)).map((e) => e.key)).toEqual([
            "modelsPredict.text2world2B_v2",
            "modelsTransfer.transfer2B",
            "modelsReason.reason2B",
        ]);
    });

    test("family off: none, with or without Cosmos 3", () => {
        expect(Config.enabledDeprecatedCosmos2Keys(keysOn(false, true))).toEqual([]);
        expect(Config.enabledDeprecatedCosmos2Keys(keysOn(false, false))).toEqual([]);
    });
});

describe("getConfig: the Edge tier, the reasoning keys and the deprecation", () => {
    function resolve(mutate: (c: any) => void): () => Config.Config {
        const config = JSON.parse(JSON.stringify(commercialTemplate));
        config.env.region = "us-east-1";
        config.env.account = "123456789012";
        config.app.baseStackName = "vamstest";
        config.app.useGlobalVpc.enabled = true;
        mutate(config);
        (fs.readFileSync as unknown as jest.Mock).mockImplementation(
            (p: string, ...rest: unknown[]) => {
                if (typeof p === "string" && p.endsWith("config.json")) {
                    return JSON.stringify(config);
                }
                return realReadFileSync(p, ...rest);
            }
        );
        return () => Config.getConfig(newTestApp());
    }

    function omni(keys: Record<string, string[] | true>) {
        return (c: any) => {
            const cosmos3 = c.app.pipelines.useNvidiaCosmos3;
            cosmos3.enabled = true;
            cosmos3.huggingFaceToken = "hf_synthOnlyTokenValueNotReal";
            for (const name of OMNI_KEYS) {
                cosmos3.modelsOmni[name].enabled = name in keys;
                const list = keys[name];
                if (Array.isArray(list)) cosmos3.modelsOmni[name].instanceTypes = list;
            }
        };
    }

    let warn: jest.SpyInstance;
    beforeEach(() => {
        warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
    });
    afterEach(() => warn.mockRestore());

    test("[control] the shipped Edge and reasoning defaults pass", () => {
        expect(
            resolve(omni({ edge4B: true, edgeReason4B: true, nanoReason16B: true }))
        ).not.toThrow();
    });

    test("Edge keys with no common type are rejected, naming both", () => {
        expect(resolve(omni({ edge4B: ["g6e.2xlarge"], edgeReason4B: ["g5.4xlarge"] }))).toThrow(
            /Edge keys share one.*edge4B=\[g6e\.2xlarge\]; edgeReason4B=\[g5\.4xlarge\]/
        );
    });

    test("Nano keys with no common type are rejected, naming both", () => {
        expect(
            resolve(omni({ nano16B: ["g6e.12xlarge"], nanoReason16B: ["g6e.24xlarge"] }))
        ).toThrow(
            /Nano keys share one.*nano16B=\[g6e\.12xlarge\]; nanoReason16B=\[g6e\.24xlarge\]/
        );
    });

    test("nanoReason16B on a one-GPU type is rejected", () => {
        expect(resolve(omni({ nanoReason16B: ["g6e.2xlarge"] }))).toThrow(
            /nanoReason16B\.instanceTypes includes g6e\.2xlarge, which has 1 GPU/
        );
    });

    test("an Edge type too small for the job is rejected", () => {
        expect(resolve(omni({ edge4B: ["g6e.xlarge"] }))).toThrow(
            /edge4B\.instanceTypes includes g6e\.xlarge .*asks for 6 vCPUs and 52000 MiB/
        );
    });

    test("an empty Edge list is rejected", () => {
        expect(resolve(omni({ edgeReason4B: [] }))).toThrow(
            /edgeReason4B\.instanceTypes must be a non-empty array/
        );
    });

    test("a configuration written before the new keys gets them, disabled", () => {
        const config = resolve((c) => {
            for (const name of ["edge4B", "edgeReason4B", "nanoReason16B"]) {
                delete c.app.pipelines.useNvidiaCosmos3.modelsOmni[name];
            }
        })();
        const models = config.app.pipelines.useNvidiaCosmos3.modelsOmni;
        expect(models.edge4B).toEqual(Config.defaultCosmos3EdgeAndReasoningModels().edge4B);
        expect(models.edgeReason4B.enabled).toBe(false);
        expect(models.nanoReason16B.instanceTypes).toEqual(NANO_DEFAULT);
    });

    test("each enabled Cosmos 2.x key warns once in getConfig()", () => {
        resolve((c) => {
            const cosmos = c.app.pipelines.useNvidiaCosmos;
            cosmos.enabled = true;
            cosmos.huggingFaceToken = "hf_synthOnlyTokenValueNotReal";
            cosmos.modelsPredict.text2world2B_v2.enabled = true;
            cosmos.modelsReason.reason8B.enabled = true;
        })();
        const messages = warn.mock.calls
            .map((call) => String(call[0]))
            .filter((m) => m.includes("is deprecated in v2.8.0"));
        expect(messages).toEqual([
            expect.stringContaining("useNvidiaCosmos.modelsPredict.text2world2B_v2 "),
            expect.stringContaining("useNvidiaCosmos.modelsReason.reason8B "),
        ]);
        expect(messages[1]).toContain("useNvidiaCosmos3.modelsOmni.nanoReason16B");
    });

    test("no Cosmos 2.x key on, no deprecation warning", () => {
        resolve(omni({ edge4B: true }))();
        expect(
            warn.mock.calls.filter((call) => String(call[0]).includes("is deprecated in v2.8.0"))
        ).toEqual([]);
    });

    test("family off with Cosmos 3 on: an enabled Reason key gives no deprecation warning", () => {
        resolve((c) => {
            omni({ edge4B: true })(c);
            const cosmos = c.app.pipelines.useNvidiaCosmos;
            cosmos.enabled = false;
            cosmos.modelsReason.reason2B.enabled = true;
        })();
        expect(
            warn.mock.calls.filter((call) => String(call[0]).includes("is deprecated in v2.8.0"))
        ).toEqual([]);
    });
});

describe("ConfigBuilder validation.ts mirrors the rules", () => {
    function builder(mutate: (c: any) => void) {
        const cfg: any = makeDefaultConfig("commercial");
        cfg.app.useGlobalVpc.enabled = true;
        cfg.app.pipelines.useNvidiaCosmos3.enabled = true;
        mutate(cfg);
        return evaluateRules(cfg).map((r) => r.id);
    }
    const omni = (c: any) => c.app.pipelines.useNvidiaCosmos3.modelsOmni;

    test("[control] the shipped defaults of the new keys raise none of the new rules", () => {
        const ids = builder((c) => {
            omni(c).edge4B.enabled = true;
            omni(c).edgeReason4B.enabled = true;
            omni(c).nanoReason16B.enabled = true;
        });
        expect(ids.filter((id) => /cosmos3-(edge|nano)/.test(id))).toEqual([]);
    });

    test("disjoint Edge lists", () => {
        const ids = builder((c) => {
            omni(c).edge4B.enabled = true;
            omni(c).edge4B.instanceTypes = ["g6e.2xlarge"];
            omni(c).edgeReason4B.enabled = true;
            omni(c).edgeReason4B.instanceTypes = ["g5.4xlarge"];
        });
        expect(ids).toContain("cosmos3-edge-instancetypes-disjoint");
    });

    test("disjoint Nano lists", () => {
        const ids = builder((c) => {
            omni(c).nano16B.enabled = true;
            omni(c).nano16B.instanceTypes = ["g6e.12xlarge"];
            omni(c).nanoReason16B.enabled = true;
            omni(c).nanoReason16B.instanceTypes = ["g6e.24xlarge"];
        });
        expect(ids).toContain("cosmos3-nano-instancetypes-disjoint");
    });

    test("an undersized Edge type and a one-GPU Nano reasoning type", () => {
        const ids = builder((c) => {
            omni(c).edge4B.enabled = true;
            omni(c).edge4B.instanceTypes = ["g6e.xlarge"];
            omni(c).nanoReason16B.enabled = true;
            omni(c).nanoReason16B.instanceTypes = ["g6e.2xlarge"];
        });
        expect(ids).toEqual(
            expect.arrayContaining([
                "cosmos3-edge-instancetypes-size",
                "cosmos3-nanoreason16b-instancetypes-gpu-count",
            ])
        );
    });

    test("a deprecation warning per enabled Cosmos 2.x key, as getConfig() gives", () => {
        const ids = builder((c) => {
            c.app.pipelines.useNvidiaCosmos.enabled = true;
            c.app.pipelines.useNvidiaCosmos.modelsTransfer.transfer2B.enabled = true;
            c.app.pipelines.useNvidiaCosmos.modelsReason.reason2B.enabled = true;
        });
        expect(ids.filter((id) => id.startsWith("cosmos2-deprecated-")).sort()).toEqual([
            "cosmos2-deprecated-reason2b",
            "cosmos2-deprecated-transfer2b",
        ]);
    });

    test("family off with Cosmos 3 on: an enabled Reason key raises no deprecation rule", () => {
        const ids = builder((c) => {
            c.app.pipelines.useNvidiaCosmos.enabled = false;
            c.app.pipelines.useNvidiaCosmos.modelsReason.reason2B.enabled = true;
            c.app.pipelines.useNvidiaCosmos.modelsTransfer.transfer2B.enabled = true;
        });
        expect(ids.filter((id) => id.startsWith("cosmos2-deprecated-"))).toEqual([]);
    });

    test("the ConfigBuilder key list matches config.ts", () => {
        const ids = builder((c) => {
            c.app.pipelines.useNvidiaCosmos.enabled = true;
            for (const { key } of Config.COSMOS2_DEPRECATED_MODEL_KEYS) {
                const [group, name] = key.split(".");
                c.app.pipelines.useNvidiaCosmos[group][name].enabled = true;
            }
        });
        expect(ids.filter((id) => id.startsWith("cosmos2-deprecated-")).sort()).toEqual(
            Config.COSMOS2_DEPRECATED_MODEL_KEYS.map(
                ({ key }) => `cosmos2-deprecated-${key.split(".").pop()!.toLowerCase()}`
            ).sort()
        );
    });
});
