/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * GPU pipelines in the AWS GovCloud (US) and AWS European Sovereign Cloud partitions. Neither GovCloud
 * Region offers G5, G6e, P5e or P4de, AWS GovCloud (US-West) offers P5 and AWS GovCloud (US-East) does
 * not, and G6 is the European Sovereign Cloud's only accelerated family. So:
 *
 *  * getConfig() refuses a GPU instance type list that names no type the Region offers, which is what the
 *    NVIDIA model tiers sized for G6e, G5 or P5 ship with there, with a message naming the key and the fix
 *    (the rows below are the expected set, written out rather than read from config.ts, so a row dropped
 *    from the table fails here);
 *  * a list that names an offered type is accepted, with a warning for the types the Region does not offer
 *    and, for a model tier, for offered types outside the families it is sized for;
 *  * the restricted templates list only offered types for the pipelines that can run there (Isaac Lab,
 *    Image to 3D, and the P5 tiers in GovCloud), and Isaac Lab and the Gaussian splat toolbox default to
 *    offered types when the config names none;
 *  * the ConfigBuilder mirrors each error and warning with the same words.
 */

import * as fs from "fs";
import { Template } from "aws-cdk-lib/assertions";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import { newTestApp } from "../support/testApp";
import { makePipelineHarness } from "../support/pipelineConstructHarness";
import { synthTemplate } from "../support/templateSynth";
import { SplatToolboxConstruct } from "../../lib/nestedStacks/pipelines/3dRecon/splatToolbox/constructs/splatToolbox-construct";
import { makeDefaultConfig } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/defaults";
import {
    GPU_FAMILIES_OFFERED_BY_REGION as BUILDER_OFFERED_BY_REGION,
    RESTRICTED_PARTITION_SPLAT_TOOLBOX_INSTANCE_TYPES as BUILDER_RESTRICTED_SPLAT,
    RULES,
    SPLAT_TOOLBOX_INSTANCE_TYPES as BUILDER_SPLAT,
    evaluateRules,
} from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

let warnSpy: jest.SpyInstance;
beforeEach(() => {
    warnSpy = jest.spyOn(console, "warn").mockImplementation(() => undefined);
});
afterEach(() => {
    warnSpy.mockRestore();
    // Restored to delegating rather than cleared, or a later synth in this process reads nothing.
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(realReadFileSync);
});

/** The GPU offering warnings getConfig() printed, without the other configuration warnings. */
const gpuWarnings = (): string[] =>
    warnSpy.mock.calls
        .map((call) => String(call[0]))
        .filter((m) => /^Configuration Warning: app\.pipelines\.\S+\.instanceTypes names /.test(m));

const PARTITION_OF: Record<string, string> = {
    "us-east-1": "aws",
    "eu-west-1": "aws",
    "us-west-1": "aws",
    "ap-southeast-1": "aws",
    "af-south-1": "aws",
    "us-gov-west-1": "aws-us-gov",
    "us-gov-east-1": "aws-us-gov",
    "eusc-de-east-1": "aws-eusc",
};
const LABEL: Record<string, string> = {
    aws: "commercial partition",
    "aws-us-gov": "AWS GovCloud (US) partition",
    "aws-eusc": "AWS European Sovereign Cloud partition",
};
const TEMPLATE_FOR: Record<string, unknown> = {
    "us-east-1": commercialTemplate,
    "eu-west-1": commercialTemplate,
    "us-west-1": commercialTemplate,
    "ap-southeast-1": commercialTemplate,
    "af-south-1": commercialTemplate,
    "us-gov-west-1": govcloudTemplate,
    "us-gov-east-1": govcloudTemplate,
    "eusc-de-east-1": eusovereignTemplate,
};
const where = (region: string) => `${region} (${LABEL[PARTITION_OF[region]]})`;

/** A deployable config from the Region's template, as configPartitionValidation.test.ts builds it. */
function loadConfig(region: string, mutate?: (c: any) => void): () => Config.Config {
    const config = JSON.parse(JSON.stringify(TEMPLATE_FOR[region]));
    config.env.region = region;
    config.env.account = "123456789012";
    config.app.baseStackName = "vamstest";
    if (config.app.useAlb?.enabled) {
        config.app.useAlb.domainHost = "vams.example.com";
        config.app.useAlb.certificateArn = `arn:${PARTITION_OF[region]}:acm:${region}:123456789012:certificate/11111111-2222-3333-4444-555555555555`;
    }
    mutate?.(config);
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (p: string, ...rest: unknown[]) => {
            if (typeof p === "string" && p.endsWith("config.json")) return JSON.stringify(config);
            return realReadFileSync(p, ...rest);
        }
    );
    return () => Config.getConfig(newTestApp());
}

const hfArn = (region: string) =>
    `arn:${PARTITION_OF[region]}:secretsmanager:${region}:123456789012:secret:vams-hf-token-AbCdEf`;

/** The path of a model tier under app.pipelines; a one-model block (tier "") is the tier itself. */
const blockPath = (pipeline: string, tier: string): string =>
    tier ? `${pipeline}.${tier}` : pipeline;

/** The model object of `tier` in `block`; a one-model block is its own model. */
const modelOf = (block: any, tier: string): any => {
    if (!tier) return block;
    const [group, model] = tier.split(".");
    return block[group][model];
};

/** Turns on `tier` of `pipeline`, with a Hugging Face token secret ARN of the Region's partition. */
function enableTier(c: any, pipeline: string, tier: string, region: string, alone = true) {
    const block = c.app.pipelines[pipeline];
    block.enabled = true;
    block.huggingFaceToken = "";
    block.huggingFaceTokenSecretArn = hfArn(region);
    if (alone) {
        for (const group of Object.keys(block).filter((k) => k.startsWith("models"))) {
            for (const model of Object.keys(block[group])) block[group][model].enabled = false;
        }
    }
    const model = modelOf(block, tier);
    model.enabled = true;
    // FoundationFlow deploys only with its licence acknowledgement.
    if ("acceptNvidiaNonCommercialLicense" in model) model.acceptNvidiaNonCommercialLicense = true;
}

const listOf = (region: string, pipeline: string, tier: string): string[] =>
    modelOf((TEMPLATE_FOR[region] as any).app.pipelines[pipeline], tier).instanceTypes;

/** The refusal of a model tier whose sized-for families the Region does not offer. */
const tierRefusal = (
    pipeline: string,
    tier: string,
    families: string,
    region: string,
    elsewhere?: string
) => {
    const path = `app.pipelines.${blockPath(pipeline, tier)}`;
    return (
        `${path} is enabled while deploying to ${where(
            region
        )}. AWS does not offer the ${families} ` +
        `GPU instances this model tier is sized for there${
            elsewhere ? ` (${elsewhere} offers them)` : ""
        }, and its instanceTypes (${listOf(region, pipeline, tier).join(", ")}) name no type the ` +
        `Region offers, so AWS Batch could never start its jobs there. Set ${path}.enabled to false${
            elsewhere ? `, or deploy to ${elsewhere}` : ""
        }. A list that names a GPU type the Region offers is accepted with a warning, because VAMS has ` +
        `not run this tier on one.`
    );
};

/** The GPU families of each Region, as read (written out, so a row dropped from config.ts fails here). */
const OFFERED_BY_REGION: Record<string, string[]> = {
    "ap-northeast-1": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p3dn",
        "p4d",
        "p4de",
        "p5",
        "p5en",
        "p6-b300",
    ],
    "ap-northeast-2": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5en",
        "p6-b300",
    ],
    "ap-northeast-3": ["g4dn", "g6e"],
    "ap-south-1": [
        "g4dn",
        "g5",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
    ],
    "ap-southeast-1": ["g4dn", "g5g", "p4de"],
    "ap-southeast-2": ["g4dn", "g5", "g6", "g6f", "g7", "g7e", "gr6", "gr6f", "p4d", "p5", "p5e"],
    "ca-central-1": ["g4dn", "g5", "g6", "g6f", "g7", "g7e", "gr6", "gr6f", "p4d", "p5", "p5en"],
    "eu-central-1": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p4de",
        "p5",
    ],
    "eu-north-1": [
        "g4dn",
        "g5",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
    ],
    "eu-west-1": ["g4dn", "g5", "p3dn", "p4d"],
    "eu-west-2": [
        "g4dn",
        "g5",
        "g6",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5e",
        "p6-b300",
    ],
    "eu-west-3": ["g4dn", "g5", "g6", "gr6", "p5", "p6-b200"],
    "sa-east-1": ["g4dn", "g5", "g6", "g6f", "g7", "gr6", "gr6f", "p4d", "p5", "p5e", "p6-b300"],
    "us-east-1": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p3dn",
        "p4d",
        "p4de",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
        "p6-b300",
    ],
    "us-east-2": [
        "g4dn",
        "g5",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
    ],
    "us-west-1": ["g4dn", "p5", "p5en"],
    "us-west-2": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p3dn",
        "p4d",
        "p4de",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
        "p6-b300",
        "p7-rubin",
    ],
    "us-gov-west-1": ["g4dn", "g6", "g7", "gr6", "p3dn", "p4d", "p5", "p5en", "p6-b200"],
    "us-gov-east-1": ["g4dn", "g6", "gr6", "p3dn", "p6-b200", "p6-b300"],
    "eusc-de-east-1": ["g6"],
};

const ALL_RESTRICTED = ["us-gov-west-1", "us-gov-east-1", "eusc-de-east-1"];
const NOT_IN_GOVCLOUD_EAST_OR_EUSC = ["us-gov-east-1", "eusc-de-east-1"];

/** [pipeline, tier, families, Regions that refuse the shipped list, restricted Regions that accept it]. */
const TIERS: Array<[string, string, string, string[], string[]]> = [
    ["useNvidiaCosmos", "modelsPredict.text2world2B_v2", "G6e and G5", ALL_RESTRICTED, []],
    ["useNvidiaCosmos", "modelsPredict.video2world2B_v2", "G6e and G5", ALL_RESTRICTED, []],
    [
        "useNvidiaCosmos",
        "modelsPredict.text2world14B_v2",
        "G6e and P5",
        NOT_IN_GOVCLOUD_EAST_OR_EUSC,
        ["us-gov-west-1"],
    ],
    [
        "useNvidiaCosmos",
        "modelsPredict.video2world14B_v2",
        "G6e and P5",
        NOT_IN_GOVCLOUD_EAST_OR_EUSC,
        ["us-gov-west-1"],
    ],
    [
        "useNvidiaCosmos",
        "modelsTransfer.transfer2B",
        "G6e and P5",
        NOT_IN_GOVCLOUD_EAST_OR_EUSC,
        ["us-gov-west-1"],
    ],
    ["useNvidiaCosmos", "modelsReason.reason2B", "G6e and G5", ALL_RESTRICTED, []],
    ["useNvidiaCosmos", "modelsReason.reason8B", "G6e", ALL_RESTRICTED, []],
    ["useNvidiaCosmos3", "modelsOmni.nano16B", "G6e", ALL_RESTRICTED, []],
    [
        "useNvidiaCosmos3",
        "modelsOmni.super64B",
        "P5, P5e and P4de",
        NOT_IN_GOVCLOUD_EAST_OR_EUSC,
        ["us-gov-west-1"],
    ],
    [
        "useNvidiaCosmos3",
        "modelsOmni.superText2Image64B",
        "P5 and P5e",
        NOT_IN_GOVCLOUD_EAST_OR_EUSC,
        ["us-gov-west-1"],
    ],
    [
        "useNvidiaCosmos3",
        "modelsOmni.superImage2Video64B",
        "P5, P5e and P4de",
        NOT_IN_GOVCLOUD_EAST_OR_EUSC,
        ["us-gov-west-1"],
    ],
    ["useNvidiaCosmos3", "modelsOmni.edge4B", "G6e and G5", ALL_RESTRICTED, []],
    ["useNvidiaCosmos3", "modelsOmni.edgeReason4B", "G6e and G5", ALL_RESTRICTED, []],
    ["useNvidiaCosmos3", "modelsOmni.nanoReason16B", "G6e", ALL_RESTRICTED, []],
    ["useNvidiaGr00t", "modelsFinetune.gr00tN1_7_3B", "G6e", ALL_RESTRICTED, []],
    // One model, so the block is the tier.
    ["useNvidiaFoundationFlow", "", "G6, G5 and G6e", [], ALL_RESTRICTED],
];

/** The P5 tiers refused in AWS GovCloud (US-East) name US-West, which offers P5. */
const elsewhereFor = (families: string, region: string) =>
    region === "us-gov-east-1" && /\bP5\b/.test(families) ? "us-gov-west-1" : undefined;

const REFUSED = TIERS.flatMap(([pipeline, tier, families, refused]) =>
    refused.map((region) => [pipeline, tier, families, region] as const)
);
const ACCEPTED = TIERS.flatMap(([pipeline, tier, , , accepted]) =>
    accepted.map((region) => [pipeline, tier, region] as const)
);

/** Operator lists of an offered type for a tier sized for families the Region does not offer. */
const UNTESTED: Array<[string, string, string, string[], string]> = [
    ["useNvidiaGr00t", "modelsFinetune.gr00tN1_7_3B", "us-gov-west-1", ["p5.48xlarge"], "G6e"],
    ["useNvidiaCosmos", "modelsReason.reason2B", "us-gov-west-1", ["g6.12xlarge"], "G6e and G5"],
    ["useNvidiaCosmos3", "modelsOmni.nano16B", "us-gov-west-1", ["p5.48xlarge"], "G6e"],
    [
        "useNvidiaCosmos",
        "modelsPredict.text2world2B_v2",
        "eusc-de-east-1",
        ["g6.12xlarge"],
        "G6e and G5",
    ],
];
const untestedWarning = (block: string, listed: string[], families: string) =>
    `Configuration Warning: app.pipelines.${block}.instanceTypes names ${listed.join(
        ", "
    )}, outside ` +
    `the ${families} GPU families this model tier is sized for. VAMS has not run the tier on them: check ` +
    `that each carries the GPU count and memory the tier needs, and evaluate the tier in a ` +
    `non-production deployment.`;
/** A commercial Region's warning for one configured type its compute environment leaves out. */
const droppedWarning = (block: string, type: string, region: string) =>
    `Configuration Warning: app.pipelines.${block}.instanceTypes names ${type}, which ${where(
        region
    )} does not offer, so its compute environment leaves it out. AWS Batch sets a compute environment ` +
    `that lists a type its Region does not offer to INVALID, and then it starts no job on any of its types.`;
const unofferedWarning = (block: string, unoffered: string[], region: string) =>
    `Configuration Warning: app.pipelines.${block}.instanceTypes names ${unoffered.join(
        ", "
    )}, which ` +
    `${where(
        region
    )} does not offer. AWS Batch can set a compute environment that lists a type its ` +
    `Region does not offer to INVALID, and then it starts no job on any of its types. Remove them.`;

// The lists the v2.7.x restricted templates shipped, which an upgraded config.json still carries.
const V27_ISAAC_LAB = [
    "g6.4xlarge",
    "g6.8xlarge",
    "g6.16xlarge",
    "gr6.4xlarge",
    "gr6.8xlarge",
    "g6e.2xlarge",
    "g6e.4xlarge",
    "g6e.8xlarge",
    "g5.4xlarge",
    "g5.8xlarge",
    "g5.16xlarge",
];
const V27_IMAGE_TO_3D = [
    "g6e.xlarge",
    "g6e.2xlarge",
    "g6e.4xlarge",
    "g6.2xlarge",
    "g6.4xlarge",
    "g6.8xlarge",
    "g5.2xlarge",
    "g5.4xlarge",
    "g5.8xlarge",
];

describe("getConfig() checks GPU instance type lists against the Region's offerings", () => {
    test.each(REFUSED)(
        "%s.%s (%s) with its shipped list is refused in %s",
        (pipeline, tier, families, region) => {
            const run = loadConfig(region, (c) => enableTier(c, pipeline, tier, region));
            expect(run).toThrow(
                new Error(
                    "Configuration Error: " +
                        tierRefusal(
                            pipeline,
                            tier,
                            families,
                            region,
                            elsewhereFor(families, region)
                        )
                )
            );
        }
    );

    test.each(ACCEPTED)(
        "%s.%s deploys in %s with the template's P5 list",
        (pipeline, tier, region) => {
            const run = loadConfig(region, (c) => enableTier(c, pipeline, tier, region));
            expect(run).not.toThrow();
            expect(gpuWarnings()).toEqual([]);
        }
    );

    test.each(TIERS.map(([pipeline, tier]) => [pipeline, tier] as const))(
        "%s.%s with its shipped list deploys in us-east-1, which offers every family it names",
        (pipeline, tier) => {
            const config = loadConfig("us-east-1", (c) => {
                c.app.useGlobalVpc.enabled = true;
                enableTier(c, pipeline, tier, "us-east-1");
            })();
            expect(gpuWarnings()).toEqual([]);
            // The Region offers every type the list names, so the list is used as given.
            expect(modelOf((config.app.pipelines as any)[pipeline], tier).instanceTypes).toEqual(
                listOf("us-east-1", pipeline, tier)
            );
        }
    );

    test.each(
        TIERS.filter(([pipeline, tier]) => {
            const list = listOf("eu-west-1", pipeline, tier);
            const kept = list.filter((t) =>
                OFFERED_BY_REGION["eu-west-1"].includes(t.split(".")[0])
            );
            return kept.length > 0 && kept.length < list.length;
        }).map(([pipeline, tier]) => [pipeline, tier] as const)
    )(
        "%s.%s with its shipped list in eu-west-1, which lacks some of its types, loses those types",
        (pipeline, tier) => {
            const list = listOf("eu-west-1", pipeline, tier);
            const offeredHere = (t: string) =>
                OFFERED_BY_REGION["eu-west-1"].includes(t.split(".")[0]);
            const config = loadConfig("eu-west-1", (c) => {
                c.app.useGlobalVpc.enabled = true;
                enableTier(c, pipeline, tier, "eu-west-1");
            })();
            expect(modelOf((config.app.pipelines as any)[pipeline], tier).instanceTypes).toEqual(
                list.filter(offeredHere)
            );
            expect(gpuWarnings().filter((m) => m.includes("leaves it out"))).toEqual(
                list
                    .filter((t) => !offeredHere(t))
                    .map((t) => droppedWarning(blockPath(pipeline, tier), t, "eu-west-1"))
            );
        }
    );

    test.each(UNTESTED)(
        "%s.%s in %s with %j is accepted with a warning that VAMS has not run it there",
        (pipeline, tier, region, list, families) => {
            const run = loadConfig(region, (c) => {
                enableTier(c, pipeline, tier, region);
                modelOf(c.app.pipelines[pipeline], tier).instanceTypes = list;
            });
            expect(run).not.toThrow();
            expect(gpuWarnings()).toEqual([
                untestedWarning(`${blockPath(pipeline, tier)}`, list, families),
            ]);
        }
    );

    // The warning is for the GovCloud and EU Sovereign templates (#3081); a commercial Region does not give it.
    test("a commercial list outside the families a tier is sized for gets no sized-for warning", () => {
        const types = ["g6.12xlarge"];
        loadConfig("us-east-1", (c) => {
            c.app.useGlobalVpc.enabled = true;
            enableTier(c, "useNvidiaCosmos", "modelsReason.reason2B", "us-east-1");
            c.app.pipelines.useNvidiaCosmos.modelsReason.reason2B.instanceTypes = types;
        })();
        expect(gpuWarnings()).toEqual([]);
        expect(
            warnSpy.mock.calls.map((call) => String(call[0])).filter((m) => m.includes("sized for"))
        ).toEqual([]);
        const cfg = makeDefaultConfig("commercial");
        cfg.env.region = "us-east-1";
        cfg.app.useGlobalVpc.enabled = true;
        enableTier(cfg, "useNvidiaCosmos", "modelsReason.reason2B", "us-east-1");
        cfg.app.pipelines.useNvidiaCosmos.modelsReason.reason2B.instanceTypes = types;
        expect(evaluateRules(cfg).map((r) => r.id)).not.toContain(
            "gpu-model-tier-untested-types-useNvidiaCosmos.modelsReason.reason2B"
        );
    });

    test("all refused lists are reported in one error", () => {
        const run = loadConfig("eusc-de-east-1", (c) => {
            enableTier(c, "useNvidiaCosmos", "modelsTransfer.transfer2B", "eusc-de-east-1");
            enableTier(c, "useNvidiaCosmos", "modelsReason.reason8B", "eusc-de-east-1", false);
        });
        expect(run).toThrow(
            new Error(
                [
                    tierRefusal(
                        "useNvidiaCosmos",
                        "modelsTransfer.transfer2B",
                        "G6e and P5",
                        "eusc-de-east-1"
                    ),
                    tierRefusal(
                        "useNvidiaCosmos",
                        "modelsReason.reason8B",
                        "G6e",
                        "eusc-de-east-1"
                    ),
                ]
                    .map((m) => "Configuration Error: " + m)
                    .join("\n")
            )
        );
    });

    test("a pipeline list that names no offered type is refused", () => {
        const run = loadConfig("us-gov-west-1", (c) => {
            c.app.pipelines.useIsaacLabTraining.enabled = true;
            c.app.pipelines.useIsaacLabTraining.acceptNvidiaEula = true;
            c.app.pipelines.useIsaacLabTraining.instanceTypes = ["g6e.2xlarge", "g5.4xlarge"];
        });
        expect(run).toThrow(
            new Error(
                "Configuration Error: app.pipelines.useIsaacLabTraining.instanceTypes (g6e.2xlarge, " +
                    `g5.4xlarge) names no type that ${where(
                        "us-gov-west-1"
                    )} offers, so AWS Batch could ` +
                    "never start its jobs there. List types of the GPU families the Region offers (G4dn, " +
                    "G6, G7, Gr6, P3dn, P4d, P5, P5en and P6-B200), or set " +
                    "app.pipelines.useIsaacLabTraining.enabled to false."
            )
        );
    });

    test("a P5 tier list that names only unoffered types in US-West is refused as a list", () => {
        const run = loadConfig("us-gov-west-1", (c) => {
            enableTier(c, "useNvidiaCosmos", "modelsTransfer.transfer2B", "us-gov-west-1");
            c.app.pipelines.useNvidiaCosmos.modelsTransfer.transfer2B.instanceTypes = [
                "g6e.48xlarge",
            ];
        });
        expect(run).toThrow(
            /^Configuration Error: app\.pipelines\.useNvidiaCosmos\.modelsTransfer\.transfer2B\.instanceTypes \(g6e\.48xlarge\) names no type that us-gov-west-1/
        );
    });

    test.each([
        [
            "us-gov-west-1",
            [
                "g6e.2xlarge",
                "g6e.4xlarge",
                "g6e.8xlarge",
                "g5.4xlarge",
                "g5.8xlarge",
                "g5.16xlarge",
            ],
        ],
        [
            "eusc-de-east-1",
            [
                "gr6.4xlarge",
                "gr6.8xlarge",
                "g6e.2xlarge",
                "g6e.4xlarge",
                "g6e.8xlarge",
                "g5.4xlarge",
                "g5.8xlarge",
                "g5.16xlarge",
            ],
        ],
    ])(
        "an upgraded %s config keeps its v2.7.x Isaac Lab and Image to 3D lists, with a warning",
        (region, isaacUnoffered) => {
            const run = loadConfig(region, (c) => {
                Object.assign(c.app.pipelines.useIsaacLabTraining, {
                    enabled: true,
                    acceptNvidiaEula: true,
                    instanceTypes: [...V27_ISAAC_LAB],
                });
                Object.assign(c.app.pipelines.useImageTo3d, {
                    enabled: true,
                    huggingFaceTokenSecretArn: hfArn(region),
                    instanceTypes: [...V27_IMAGE_TO_3D],
                });
            });
            expect(run().app.pipelines.useIsaacLabTraining.instanceTypes).toEqual(V27_ISAAC_LAB);
            expect(gpuWarnings()).toEqual([
                unofferedWarning("useIsaacLabTraining", isaacUnoffered, region),
                unofferedWarning(
                    "useImageTo3d",
                    V27_IMAGE_TO_3D.filter((t) => !t.startsWith("g6.")),
                    region
                ),
            ]);
        }
    );

    test("an upgraded GovCloud config keeps its v2.7.x P5 tier list in US-West, with a warning", () => {
        const run = loadConfig("us-gov-west-1", (c) => {
            enableTier(c, "useNvidiaCosmos", "modelsPredict.text2world14B_v2", "us-gov-west-1");
            c.app.pipelines.useNvidiaCosmos.modelsPredict.text2world14B_v2.instanceTypes = [
                "g6e.48xlarge",
                "p5.48xlarge",
            ];
        });
        expect(run).not.toThrow();
        expect(gpuWarnings()).toEqual([
            unofferedWarning(
                "useNvidiaCosmos.modelsPredict.text2world14B_v2",
                ["g6e.48xlarge"],
                "us-gov-west-1"
            ),
        ]);
    });

    test("a tier whose pipeline is off is not checked", () => {
        const run = loadConfig("eusc-de-east-1", (c) => {
            enableTier(c, "useNvidiaGr00t", "modelsFinetune.gr00tN1_7_3B", "eusc-de-east-1");
            c.app.pipelines.useNvidiaGr00t.enabled = false;
        });
        expect(run).not.toThrow();
    });

    test("the offering table holds the families read for each Region, and the ConfigBuilder copies it", () => {
        expect(Config.GPU_FAMILIES_OFFERED_BY_REGION).toEqual(OFFERED_BY_REGION);
        expect(BUILDER_OFFERED_BY_REGION).toEqual(OFFERED_BY_REGION);
    });

    test("every GPU list is checked, and each model tier names the families it is sized for", () => {
        const sized: Record<string, string[]> = {
            "G6e and G5": ["g6e", "g5"],
            "G6, G5 and G6e": ["g6", "g5", "g6e"],
            "G6e and P5": ["g6e", "p5"],
            G6e: ["g6e"],
            "P5, P5e and P4de": ["p5", "p5e", "p4de"],
            "P5 and P5e": ["p5", "p5e"],
        };
        expect(Config.GPU_INSTANCE_TYPE_LISTS.map((e) => [e.block, e.sizedFor ?? null])).toEqual([
            ["useConversion3dBasic.nvidiaCadConverter", null],
            ["useIsaacLabTraining", null],
            ["useImageTo3d", null],
            ...TIERS.map(([pipeline, tier, families]) => [
                `${blockPath(pipeline, tier)}`,
                sized[families],
            ]),
        ]);
    });
});

describe("the restricted templates list only offered GPU types", () => {
    const pipelinesOf = (t: unknown) => (t as any).app.pipelines;

    test.each([
        [
            "GovCloud",
            govcloudTemplate,
            ["g6.4xlarge", "g6.8xlarge", "g6.16xlarge", "gr6.4xlarge", "gr6.8xlarge"],
        ],
        ["EU Sovereign", eusovereignTemplate, ["g6.4xlarge", "g6.8xlarge", "g6.16xlarge"]],
    ])("%s: Isaac Lab and Image to 3D", (_name, template, isaacLab) => {
        expect(pipelinesOf(template).useIsaacLabTraining.instanceTypes).toEqual(isaacLab);
        expect(pipelinesOf(template).useImageTo3d.instanceTypes).toEqual([
            "g6.2xlarge",
            "g6.4xlarge",
            "g6.8xlarge",
        ]);
    });

    test("GovCloud: the P5 tiers list p5.48xlarge alone", () => {
        const p = pipelinesOf(govcloudTemplate);
        for (const list of [
            p.useNvidiaCosmos.modelsPredict.text2world14B_v2.instanceTypes,
            p.useNvidiaCosmos.modelsPredict.video2world14B_v2.instanceTypes,
            p.useNvidiaCosmos.modelsTransfer.transfer2B.instanceTypes,
            p.useNvidiaCosmos3.modelsOmni.super64B.instanceTypes,
            p.useNvidiaCosmos3.modelsOmni.superText2Image64B.instanceTypes,
            p.useNvidiaCosmos3.modelsOmni.superImage2Video64B.instanceTypes,
        ]) {
            expect(list).toEqual(["p5.48xlarge"]);
        }
    });

    test.each([
        ["us-gov-west-1", "GovCloud"],
        ["us-gov-east-1", "GovCloud"],
        ["eusc-de-east-1", "EU Sovereign"],
    ])("Isaac Lab and Image to 3D deploy from the %s template (%s) with no warning", (region) => {
        const run = loadConfig(region, (c) => {
            c.app.pipelines.useIsaacLabTraining.enabled = true;
            c.app.pipelines.useIsaacLabTraining.acceptNvidiaEula = true;
            c.app.pipelines.useImageTo3d.enabled = true;
            c.app.pipelines.useImageTo3d.huggingFaceTokenSecretArn = hfArn(region);
        });
        expect(run).not.toThrow();
        expect(gpuWarnings()).toEqual([]);
    });
});

describe("partition defaults when the config names no instance types", () => {
    test.each([
        ["us-east-1", [...Config.DEFAULT_ISAAC_LAB_INSTANCE_TYPES]],
        [
            "us-gov-west-1",
            ["g6.4xlarge", "g6.8xlarge", "g6.16xlarge", "gr6.4xlarge", "gr6.8xlarge"],
        ],
        ["eusc-de-east-1", ["g6.4xlarge", "g6.8xlarge", "g6.16xlarge"]],
    ])("Isaac Lab in %s", (region, expected) => {
        const config = loadConfig(region, (c) => {
            delete c.app.pipelines.useIsaacLabTraining.instanceTypes;
        })();
        expect(config.app.pipelines.useIsaacLabTraining.instanceTypes).toEqual(expected);
    });

    test("each restricted Isaac Lab default is its template's list", () => {
        expect(Config.defaultIsaacLabInstanceTypes({ partition: "aws-us-gov" })).toEqual(
            (govcloudTemplate as any).app.pipelines.useIsaacLabTraining.instanceTypes
        );
        expect(Config.defaultIsaacLabInstanceTypes({ partition: "aws-eusc" })).toEqual(
            (eusovereignTemplate as any).app.pipelines.useIsaacLabTraining.instanceTypes
        );
        expect(Config.defaultIsaacLabInstanceTypes(undefined)).toEqual([
            ...Config.DEFAULT_ISAAC_LAB_INSTANCE_TYPES,
        ]);
    });

    const splatComputeEnvironmentTypes = (partition: string, region: string): string[] => {
        const h = makePipelineHarness(`SplatPartition${region.replace(/-/g, "")}`, (c) => {
            c.env.partition = partition;
            c.env.region = region;
            c.app.pipelines.useSplatToolbox.autoRegisterWithVAMS = false;
        });
        // The constructor syncs the pinned upstream sources over the network; mark them synced.
        (SplatToolboxConstruct as any).syncedCommit = SplatToolboxConstruct.GITHUB_REPO_COMMIT_HASH;
        new SplatToolboxConstruct(h.stack, "SplatToolboxPipeline", {
            config: h.config,
            storageResources: h.storage,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
            codeBuildImage: h.codeBuildImage,
        });
        const environments = Object.values(
            Template.fromStack(h.stack).findResources("AWS::Batch::ComputeEnvironment")
        ) as any[];
        expect(environments).toHaveLength(1);
        return environments[0].Properties.ComputeResources.InstanceTypes;
    };

    test.each([
        ["aws", "us-east-1", ["g5.4xlarge", "g5.8xlarge", "g6.4xlarge", "g6.8xlarge"]],
        // eu-west-1 offers G5 and no G6 (#3089); a Region missing from the table keeps the whole list.
        ["aws", "eu-west-1", ["g5.4xlarge", "g5.8xlarge"]],
        ["aws", "af-south-1", ["g5.4xlarge", "g5.8xlarge", "g6.4xlarge", "g6.8xlarge"]],
        ["aws-us-gov", "us-gov-west-1", ["g6.4xlarge", "g6.8xlarge"]],
        ["aws-us-gov", "us-gov-east-1", ["g6.4xlarge", "g6.8xlarge"]],
        ["aws-eusc", "eusc-de-east-1", ["g6.4xlarge", "g6.8xlarge"]],
    ])("the Gaussian splat toolbox compute environment in %s %s", (partition, region, expected) => {
        expect(splatComputeEnvironmentTypes(partition, region)).toEqual(expected);
    });

    test("the ConfigBuilder copies the Gaussian splat toolbox lists", () => {
        expect(BUILDER_SPLAT).toEqual([...Config.DEFAULT_SPLAT_TOOLBOX_INSTANCE_TYPES]);
        expect(BUILDER_RESTRICTED_SPLAT).toEqual([
            ...Config.RESTRICTED_PARTITION_SPLAT_TOOLBOX_INSTANCE_TYPES,
        ]);
    });
});

describe("every GPU compute environment lists only types the Region offers", () => {
    const OFFERED: Record<string, readonly string[]> = {
        govcloud: Config.GPU_FAMILIES_OFFERED_BY_REGION["us-gov-west-1"],
        eusovereign: Config.GPU_FAMILIES_OFFERED_BY_REGION["eusc-de-east-1"],
    };
    const hfArnOf = (c: any) =>
        `arn:${c.env.partition}:secretsmanager:${c.env.region}:123456789012:secret:vams-hf-token-AbCdEf`;

    /**
     * Every GPU pipeline the Region can run, on. In GovCloud the Cosmos pipeline enables only Transfer and
     * Cosmos 3 only a Super tier, so the Cosmos Predict and Cosmos 3 Nano environments that no enabled
     * model uses are synthesized too.
     */
    const allAcceptedOn = (c: any) => {
        const p = c.app.pipelines;
        Object.assign(p.useIsaacLabTraining, {
            enabled: true,
            acceptNvidiaEula: true,
            useCodeBuild: true,
        });
        Object.assign(p.useSplatToolbox, { enabled: true, useCodeBuild: true });
        Object.assign(p.useImageTo3d, { enabled: true, huggingFaceTokenSecretArn: hfArnOf(c) });
        if (c.env.partition !== "aws-us-gov") return;
        Object.assign(p.useNvidiaCosmos, { enabled: true, huggingFaceTokenSecretArn: hfArnOf(c) });
        p.useNvidiaCosmos.modelsTransfer.transfer2B.enabled = true;
        Object.assign(p.useNvidiaCosmos3, { enabled: true, huggingFaceTokenSecretArn: hfArnOf(c) });
        p.useNvidiaCosmos3.modelsOmni.super64B.enabled = true;
    };

    test.each(["govcloud", "eusovereign"] as const)("%s", (name) => {
        const synth = synthTemplate(name, { mutate: allAcceptedOn, mutateKey: "f2-gpu-offered" });
        const environments = synth
            .ofType("AWS::Batch::ComputeEnvironment")
            .map((ce) => ce.properties?.ComputeResources?.InstanceTypes ?? []);
        const gpuTypes = environments.flat().filter((t: string) => /^[gp]\d/.test(t));
        // Positive control: the cell synthesizes the GPU environments it enables.
        expect(environments.length).toBeGreaterThanOrEqual(name === "govcloud" ? 7 : 3);
        expect(gpuTypes.filter((t: string) => !OFFERED[name].includes(t.split(".")[0]))).toEqual(
            []
        );
    });
});

describe("ConfigBuilder validation.ts mirrors the checks", () => {
    const blocks = [
        "useConversion3dBasic.nvidiaCadConverter",
        "useIsaacLabTraining",
        "useImageTo3d",
        ...TIERS.map(([pipeline, tier]) => `${blockPath(pipeline, tier)}`),
    ];
    const presetFor = (region: string) =>
        makeDefaultConfig(region.startsWith("eusc") ? "eusovereign" : "govcloud");
    const strip = (m: string) => m.replace(/^Configuration (Error|Warning): /, "");

    test("an error and a warning per GPU list, and an untested-types warning per model tier", () => {
        const ids = RULES.map((r) => r.id)
            .filter(
                (id) => id.startsWith("gpu-instance-types-") || id.startsWith("gpu-model-tier-")
            )
            .sort();
        expect(ids).toEqual(
            [
                ...blocks.flatMap((b) => [
                    `gpu-instance-types-not-offered-${b}`,
                    `gpu-instance-types-partly-offered-${b}`,
                ]),
                ...TIERS.map(
                    ([pipeline, tier]) =>
                        `gpu-model-tier-untested-types-${blockPath(pipeline, tier)}`
                ),
            ].sort()
        );
    });

    test.each(REFUSED)(
        "%s.%s (%s) with its shipped list is an error in %s, in getConfig()'s words",
        (pipeline, tier, families, region) => {
            const cfg = presetFor(region);
            cfg.env.region = region;
            enableTier(cfg, pipeline, tier, region);
            const fired = evaluateRules(cfg).filter((r) => r.id.startsWith("gpu-"));
            expect(fired.map((r) => [r.id, r.severity, r.message])).toEqual([
                [
                    `gpu-instance-types-not-offered-${blockPath(pipeline, tier)}`,
                    "error",
                    tierRefusal(pipeline, tier, families, region, elsewhereFor(families, region)),
                ],
            ]);
        }
    );

    test.each(ACCEPTED)("%s.%s raises no GPU rule in %s", (pipeline, tier, region) => {
        const cfg = presetFor(region);
        cfg.env.region = region;
        enableTier(cfg, pipeline, tier, region);
        expect(evaluateRules(cfg).filter((r) => r.id.startsWith("gpu-"))).toEqual([]);
    });

    test.each(UNTESTED)(
        "%s.%s in %s with %j is the untested-types warning only",
        (pipeline, tier, region, list, families) => {
            const cfg = presetFor(region);
            cfg.env.region = region;
            enableTier(cfg, pipeline, tier, region);
            modelOf(cfg.app.pipelines[pipeline], tier).instanceTypes = list;
            const fired = evaluateRules(cfg).filter((r) => r.id.startsWith("gpu-"));
            expect(fired.map((r) => [r.id, r.severity, r.message])).toEqual([
                [
                    `gpu-model-tier-untested-types-${blockPath(pipeline, tier)}`,
                    "warning",
                    strip(untestedWarning(`${blockPath(pipeline, tier)}`, list, families)),
                ],
            ]);
        }
    );

    test("a v2.7.x Isaac Lab list in GovCloud is the partly-offered warning", () => {
        const cfg = presetFor("us-gov-west-1");
        cfg.env.region = "us-gov-west-1";
        Object.assign(cfg.app.pipelines.useIsaacLabTraining, {
            enabled: true,
            acceptNvidiaEula: true,
            instanceTypes: [...V27_ISAAC_LAB],
        });
        const fired = evaluateRules(cfg).filter((r) => r.id.startsWith("gpu-"));
        expect(fired.map((r) => [r.id, r.severity, r.message])).toEqual([
            [
                "gpu-instance-types-partly-offered-useIsaacLabTraining",
                "warning",
                strip(
                    unofferedWarning(
                        "useIsaacLabTraining",
                        V27_ISAAC_LAB.filter((t) => !/^(g6|gr6)\./.test(t)),
                        "us-gov-west-1"
                    )
                ),
            ],
        ]);
    });

    test("silent while the region is unset", () => {
        const cfg = makeDefaultConfig("govcloud");
        cfg.env.region = null;
        enableTier(cfg, "useNvidiaGr00t", "modelsFinetune.gr00tN1_7_3B", "us-gov-west-1");
        expect(evaluateRules(cfg).filter((r) => r.id.startsWith("gpu-"))).toEqual([]);
    });
});

/**
 * Commercial Regions (#3089). VAMS's own default lists, the ones a config does not name, take only the types
 * the Region offers, with a warning per type left out, and a pipeline whose default list leaves nothing is
 * refused naming the key to set. A list the config names is used as given, with #3081's warning.
 */
describe("VAMS's default GPU lists in commercial Regions", () => {
    const SPLAT = "The Gaussian splat toolbox compute environment (app.pipelines.useSplatToolbox)";
    const ISAAC =
        "The Isaac Lab compute environment (app.pipelines.useIsaacLabTraining.instanceTypes is not set)";
    const CAD =
        "The native CAD converter compute environment " +
        "(app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes is not set)";
    const leftOut = (subject: string, region: string) => (type: string) =>
        `Configuration Warning: ${subject} leaves ${type} out of VAMS's default GPU instance types, ` +
        `because ${where(region)} does not offer it.`;
    const defaultWarnings = (): string[] =>
        warnSpy.mock.calls
            .map((call) => String(call[0]))
            .filter((m) => / out of VAMS's default GPU instance types, /.test(m));

    const splatOn = (c: any) => {
        c.app.useGlobalVpc.enabled = true;
        Object.assign(c.app.pipelines.useSplatToolbox, { enabled: true, useCodeBuild: true });
    };
    const isaacOnWithoutList = (c: any) => {
        c.app.useGlobalVpc.enabled = true;
        Object.assign(c.app.pipelines.useIsaacLabTraining, {
            enabled: true,
            acceptNvidiaEula: true,
            useCodeBuild: true,
        });
        delete c.app.pipelines.useIsaacLabTraining.instanceTypes;
    };

    test("the Gaussian splat toolbox in eu-west-1 keeps its G5 types, with a warning per G6 type", () => {
        const run = loadConfig("eu-west-1", splatOn);
        expect(run).not.toThrow();
        expect(defaultWarnings()).toEqual(
            ["g6.4xlarge", "g6.8xlarge"].map(leftOut(SPLAT, "eu-west-1"))
        );
        expect(Config.splatToolboxInstanceTypes({ partition: "aws", region: "eu-west-1" })).toEqual(
            ["g5.4xlarge", "g5.8xlarge"]
        );
    });

    test("the Gaussian splat toolbox in us-east-1, which offers G5 and G6, has no warning", () => {
        expect(loadConfig("us-east-1", splatOn)).not.toThrow();
        expect(defaultWarnings()).toEqual([]);
    });

    const SPLAT_REFUSAL =
        "app.pipelines.useSplatToolbox is enabled while deploying to " +
        `${where("us-west-1")}, which offers none of VAMS's default GPU instance types for it ` +
        "(g5.4xlarge, g5.8xlarge, g6.4xlarge, g6.8xlarge), so AWS Batch could never start its jobs " +
        "there. Set app.pipelines.useSplatToolbox.enabled to false.";

    test("the Gaussian splat toolbox in us-west-1, which offers neither, is refused", () => {
        expect(loadConfig("us-west-1", splatOn)).toThrow(
            new Error("Configuration Error: " + SPLAT_REFUSAL)
        );
    });

    test("Isaac Lab with no instanceTypes in eu-west-1 takes the G5 types, with a warning per type left out", () => {
        const config = loadConfig("eu-west-1", isaacOnWithoutList)();
        expect(config.app.pipelines.useIsaacLabTraining.instanceTypes).toEqual([
            "g5.4xlarge",
            "g5.8xlarge",
            "g5.16xlarge",
        ]);
        expect(defaultWarnings()).toEqual(
            Config.DEFAULT_ISAAC_LAB_INSTANCE_TYPES.filter((t) => !t.startsWith("g5.")).map(
                leftOut(ISAAC, "eu-west-1")
            )
        );
        expect(gpuWarnings()).toEqual([]);
    });

    test("Isaac Lab with no instanceTypes in us-west-1, where its default list leaves nothing, is refused", () => {
        expect(loadConfig("us-west-1", isaacOnWithoutList)).toThrow(
            new Error(
                "Configuration Error: app.pipelines.useIsaacLabTraining is enabled while deploying to " +
                    `${where(
                        "us-west-1"
                    )}, which offers none of VAMS's default GPU instance types for ` +
                    `it (${Config.DEFAULT_ISAAC_LAB_INSTANCE_TYPES.join(
                        ", "
                    )}), so AWS Batch could ` +
                    "never start its jobs there. Set app.pipelines.useIsaacLabTraining.instanceTypes to " +
                    "GPU types the Region offers, or set app.pipelines.useIsaacLabTraining.enabled to false."
            )
        );
    });

    test("the native CAD converter with no instanceTypes in us-west-1 is refused, naming the key", () => {
        expect(
            loadConfig("us-west-1", (c) => {
                c.app.useGlobalVpc.enabled = true;
                const block = c.app.pipelines.useConversion3dBasic;
                block.enabled = true;
                block.batchTier = { ...block.batchTier, enabled: true };
                block.nvidiaCadConverter = { ...block.nvidiaCadConverter, enabled: true };
                delete block.nvidiaCadConverter.instanceTypes;
            })
        ).toThrow(
            /^Configuration Error: app\.pipelines\.useConversion3dBasic\.nvidiaCadConverter is enabled while deploying to us-west-1 \(commercial partition\), which offers none of VAMS's default GPU instance types for it .* Set app\.pipelines\.useConversion3dBasic\.nvidiaCadConverter\.instanceTypes to GPU types the Region offers, or set app\.pipelines\.useConversion3dBasic\.nvidiaCadConverter\.enabled to false\.$/
        );
    });

    test("Isaac Lab off with no instanceTypes prints no warning", () => {
        loadConfig("eu-west-1", (c) => {
            isaacOnWithoutList(c);
            c.app.pipelines.useIsaacLabTraining.enabled = false;
        })();
        expect(defaultWarnings()).toEqual([]);
    });

    test("the native CAD converter with no instanceTypes in eu-west-1 takes the G5 types", () => {
        const config = loadConfig("eu-west-1", (c) => {
            c.app.useGlobalVpc.enabled = true;
            const block = c.app.pipelines.useConversion3dBasic;
            block.enabled = true;
            block.batchTier = { ...block.batchTier, enabled: true };
            block.nvidiaCadConverter = { ...block.nvidiaCadConverter, enabled: true };
            delete block.nvidiaCadConverter.instanceTypes;
        })();
        expect(config.app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes).toEqual([
            "g5.2xlarge",
            "g5.4xlarge",
            "g5.8xlarge",
            "g5.16xlarge",
        ]);
        expect(defaultWarnings()).toEqual(
            ["g6.2xlarge", "g6.4xlarge", "g6.8xlarge", "g6.16xlarge"].map(leftOut(CAD, "eu-west-1"))
        );
    });

    test("a configured list in eu-west-1 loses the types the Region does not offer, one warning per type", () => {
        const shipped = (commercialTemplate as any).app.pipelines.useIsaacLabTraining.instanceTypes;
        const config = loadConfig("eu-west-1", (c) => {
            isaacOnWithoutList(c);
            c.app.pipelines.useIsaacLabTraining.instanceTypes = [...shipped];
        })();
        expect(config.app.pipelines.useIsaacLabTraining.instanceTypes).toEqual([
            "g5.4xlarge",
            "g5.8xlarge",
            "g5.16xlarge",
        ]);
        expect(gpuWarnings()).toEqual(
            shipped
                .filter((t: string) => !t.startsWith("g5."))
                .map((t: string) => droppedWarning("useIsaacLabTraining", t, "eu-west-1"))
        );
        expect(defaultWarnings()).toEqual([]);
    });

    test("a configured type the table does not show for the Region is left out while the list names an offered one", () => {
        const config = loadConfig("eu-west-1", (c) => {
            isaacOnWithoutList(c);
            c.app.pipelines.useIsaacLabTraining.instanceTypes = ["g5.4xlarge", "g6.4xlarge"];
        })();
        expect(config.app.pipelines.useIsaacLabTraining.instanceTypes).toEqual(["g5.4xlarge"]);
        expect(gpuWarnings()).toEqual([
            droppedWarning("useIsaacLabTraining", "g6.4xlarge", "eu-west-1"),
        ]);
    });

    test("a configured list in us-east-1, which offers every type it names, is used as given", () => {
        const shipped = (commercialTemplate as any).app.pipelines.useIsaacLabTraining.instanceTypes;
        const config = loadConfig("us-east-1", (c) => {
            isaacOnWithoutList(c);
            c.app.pipelines.useIsaacLabTraining.instanceTypes = [...shipped];
        })();
        expect(config.app.pipelines.useIsaacLabTraining.instanceTypes).toEqual(shipped);
        expect(gpuWarnings()).toEqual([]);
    });

    test("GovCloud keeps a partly offered configured list as given, with #3081's warning", () => {
        const config = loadConfig("us-gov-west-1", (c) => {
            Object.assign(c.app.pipelines.useIsaacLabTraining, {
                enabled: true,
                acceptNvidiaEula: true,
                instanceTypes: ["g6.4xlarge", "g5.4xlarge"],
            });
        })();
        expect(config.app.pipelines.useIsaacLabTraining.instanceTypes).toEqual([
            "g6.4xlarge",
            "g5.4xlarge",
        ]);
        expect(gpuWarnings()).toEqual([
            unofferedWarning("useIsaacLabTraining", ["g5.4xlarge"], "us-gov-west-1"),
        ]);
    });

    const NOT_IN_TABLE =
        "app.pipelines.useIsaacLabTraining.instanceTypes (g6.4xlarge, g6.8xlarge) names no type that " +
        `${where(
            "eu-west-1"
        )} offers in VAMS's Region table, and is used as given. If AWS does not offer ` +
        "them there, AWS Batch can never start its jobs: list types of the GPU families the Region offers " +
        "(G4dn, G5, P3dn and P4d), or set app.pipelines.useIsaacLabTraining.enabled to false.";

    test("a commercial config list naming no type the table shows is used as given, with a warning", () => {
        const config = loadConfig("eu-west-1", (c) => {
            isaacOnWithoutList(c);
            c.app.pipelines.useIsaacLabTraining.instanceTypes = ["g6.4xlarge", "g6.8xlarge"];
        })();
        expect(config.app.pipelines.useIsaacLabTraining.instanceTypes).toEqual([
            "g6.4xlarge",
            "g6.8xlarge",
        ]);
        expect(
            warnSpy.mock.calls
                .map((call) => String(call[0]))
                .filter((m) => m.includes("Region table"))
        ).toEqual(["Configuration Warning: " + NOT_IN_TABLE]);
    });

    test("a Region missing from the table keeps VAMS's default lists whole, with no warning", () => {
        const config = loadConfig("af-south-1", (c) => {
            splatOn(c);
            isaacOnWithoutList(c);
        })();
        expect(config.app.pipelines.useIsaacLabTraining.instanceTypes).toEqual([
            ...Config.DEFAULT_ISAAC_LAB_INSTANCE_TYPES,
        ]);
        expect(defaultWarnings()).toEqual([]);
        expect(
            Config.splatToolboxInstanceTypes({ partition: "aws", region: "af-south-1" })
        ).toEqual([...Config.DEFAULT_SPLAT_TOOLBOX_INSTANCE_TYPES]);
    });

    test("the unused Cosmos compute environment's fallback takes the offered types, or stays whole", () => {
        const fallback = ["g6e.12xlarge", "g5.12xlarge", "g5.48xlarge"];
        expect(
            Config.unusedCosmosInstanceTypes({ partition: "aws", region: "eu-west-1" }, fallback)
        ).toEqual(["g5.12xlarge", "g5.48xlarge"]);
        expect(
            Config.unusedCosmosInstanceTypes({ partition: "aws", region: "us-west-1" }, fallback)
        ).toEqual(fallback);
        expect(Config.unusedCosmosInstanceTypes({ partition: "aws-us-gov" }, fallback)).toEqual([
            ...Config.RESTRICTED_PARTITION_UNUSED_COSMOS_INSTANCE_TYPES,
        ]);
    });

    test("the ConfigBuilder refuses the Gaussian splat toolbox in us-west-1 in getConfig()'s words", () => {
        const fired = (region: string) => {
            const cfg = makeDefaultConfig("commercial");
            cfg.env.region = region;
            cfg.app.useGlobalVpc.enabled = true;
            cfg.app.pipelines.useSplatToolbox.enabled = true;
            return evaluateRules(cfg).filter((r) => r.id.startsWith("gpu-splat-"));
        };
        expect(fired("us-west-1").map((r) => [r.id, r.severity, r.message])).toEqual([
            ["gpu-splat-toolbox-not-offered", "error", SPLAT_REFUSAL],
        ]);
        expect(fired("eu-west-1")).toEqual([]);
        expect(fired("us-east-1")).toEqual([]);
    });

    test("the ConfigBuilder warns about a commercial list naming no type the table shows", () => {
        const cfg = makeDefaultConfig("commercial");
        cfg.env.region = "eu-west-1";
        Object.assign(cfg.app.pipelines.useIsaacLabTraining, {
            enabled: true,
            acceptNvidiaEula: true,
            instanceTypes: ["g6.4xlarge", "g6.8xlarge"],
        });
        const fired = evaluateRules(cfg).filter((r) => r.id.startsWith("gpu-"));
        expect(fired.map((r) => [r.id, r.severity, r.message])).toEqual([
            ["gpu-instance-types-partly-offered-useIsaacLabTraining", "warning", NOT_IN_TABLE],
        ]);
    });

    test("the ConfigBuilder says a commercial list's unoffered types are left out", () => {
        const cfg = makeDefaultConfig("commercial");
        cfg.env.region = "eu-west-1";
        Object.assign(cfg.app.pipelines.useIsaacLabTraining, {
            enabled: true,
            acceptNvidiaEula: true,
            instanceTypes: ["g5.4xlarge", "g6.4xlarge", "g6e.2xlarge"],
        });
        const fired = evaluateRules(cfg).filter((r) => r.id.startsWith("gpu-"));
        expect(fired.map((r) => [r.id, r.severity, r.message])).toEqual([
            [
                "gpu-instance-types-partly-offered-useIsaacLabTraining",
                "warning",
                `app.pipelines.useIsaacLabTraining.instanceTypes names g6.4xlarge, g6e.2xlarge, which ${where(
                    "eu-west-1"
                )} does not offer, so its compute environment leaves them out. AWS Batch sets a compute ` +
                    "environment that lists a type its Region does not offer to INVALID, and then it starts no " +
                    "job on any of its types.",
            ],
        ]);
    });
});

/**
 * Checks on a configured list after the commercial partition leaves out the types the Region does not offer:
 * a check on the pool runs on the list its compute environment gets, a check on each type on the list as
 * written.
 */
describe("checks on a configured GPU list that a commercial Region reduces", () => {
    const cadOn = (types: string[]) => (c: any) => {
        c.app.useGlobalVpc.enabled = true;
        const block = c.app.pipelines.useConversion3dBasic;
        block.enabled = true;
        block.batchTier = { ...block.batchTier, enabled: true, maxMemoryGiB: 120 };
        block.nvidiaCadConverter = {
            ...block.nvidiaCadConverter,
            enabled: true,
            cpuOnlyWithLicense: false,
            instanceTypes: types,
        };
    };
    const CAD_KEY = "app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes";

    test("the converter's memory check runs on the list without the types eu-west-1 does not offer", () => {
        expect(loadConfig("eu-west-1", cadOn(["g5.4xlarge", "g6.16xlarge"]))).toThrow(
            new Error(
                `Configuration Error: ${CAD_KEY}, without the types ${where(
                    "eu-west-1"
                )} does not offer (g6.16xlarge), has no instance type with the memory for the largest job ` +
                    "(120 GiB, batchTier.maxMemoryGiB), which needs an instance of at least 128 GiB. Add a " +
                    "larger type such as g5.8xlarge or lower batchTier.maxMemoryGiB; otherwise those jobs wait " +
                    "in RUNNABLE until the state timeout."
            )
        );
    });

    test("a reduced converter list that still has the memory is accepted", () => {
        const config = loadConfig("eu-west-1", cadOn(["g5.8xlarge", "g6.16xlarge"]))();
        expect(config.app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes).toEqual([
            "g5.8xlarge",
        ]);
    });

    test("the ConfigBuilder's converter memory rule sees the reduced list", () => {
        const fired = (types: string[]) => {
            const cfg = makeDefaultConfig("commercial");
            cfg.env.region = "eu-west-1";
            cadOn(types)(cfg);
            return evaluateRules(cfg).map((r) => r.id);
        };
        expect(fired(["g5.4xlarge", "g6.16xlarge"])).toContain(
            "conversion-3dbasic-native-cad-instance-fitness"
        );
        expect(fired(["g5.8xlarge", "g6.16xlarge"])).not.toContain(
            "conversion-3dbasic-native-cad-instance-fitness"
        );
    });

    test("a non-GPU type in the converter list is refused by getConfig and flagged by the ConfigBuilder", () => {
        expect(loadConfig("eu-west-1", cadOn(["g5.8xlarge", "c5.4xlarge"]))).toThrow(
            /includes c5\.4xlarge, which is outside the g and p GPU instance families/
        );
        const cfg = makeDefaultConfig("commercial");
        cfg.env.region = "eu-west-1";
        cadOn(["g5.8xlarge", "c5.4xlarge"])(cfg);
        expect(evaluateRules(cfg).map((r) => r.id)).toContain(
            "conversion-3dbasic-native-cad-instance-fitness"
        );
    });

    // A per-type check (can this type ever hold the job) reads the list as written, in getConfig and the
    // ConfigBuilder alike, so a type the Region drops does not hide a type that could never run the job.
    const nanoOn = (types: string[]) => (c: any) => {
        c.app.useGlobalVpc.enabled = true;
        enableTier(c, "useNvidiaCosmos3", "modelsOmni.nano16B", "eu-west-1");
        c.app.pipelines.useNvidiaCosmos3.modelsOmni.nano16B.instanceTypes = types;
    };

    test("a Cosmos 3 Nano type with too few GPUs is refused although eu-west-1 drops it", () => {
        expect(loadConfig("eu-west-1", nanoOn(["g5.12xlarge", "g6.4xlarge"]))).toThrow(
            /nano16B\.instanceTypes includes g6\.4xlarge, which has 1 GPU\(s\)/
        );
        const cfg = makeDefaultConfig("commercial");
        cfg.env.region = "eu-west-1";
        nanoOn(["g5.12xlarge", "g6.4xlarge"])(cfg);
        expect(evaluateRules(cfg).map((r) => r.id)).toContain(
            "cosmos3-nano16b-instancetypes-gpu-count"
        );
    });

    test("a FoundationFlow type too small for the pair job is refused although eu-west-1 drops it", () => {
        const ffOn = (c: any) => {
            c.app.useGlobalVpc.enabled = true;
            enableTier(c, "useNvidiaFoundationFlow", "", "eu-west-1");
            c.app.pipelines.useNvidiaFoundationFlow.instanceTypes = ["g5.2xlarge", "g6.xlarge"];
        };
        expect(loadConfig("eu-west-1", ffOn)).toThrow(
            /useNvidiaFoundationFlow\.instanceTypes includes g6\.xlarge \(4 vCPUs/
        );
        const cfg = makeDefaultConfig("commercial");
        cfg.env.region = "eu-west-1";
        ffOn(cfg);
        expect(evaluateRules(cfg).map((r) => r.id)).toContain("foundationflow-instancetypes-size");
    });

    const gr00tOn = (region: string, types: string[]) => (c: any) => {
        c.app.useGlobalVpc.enabled = true;
        enableTier(c, "useNvidiaGr00t", "modelsFinetune.gr00tN1_7_3B", region);
        c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.instanceTypes = types;
    };
    const gr00tRuleFires = (region: string, types: string[]) => {
        const cfg = makeDefaultConfig("commercial");
        cfg.env.region = region;
        gr00tOn(region, types)(cfg);
        return evaluateRules(cfg)
            .map((r) => r.id)
            .includes("gr00t-instancetypes-gpu-memory-gr00tN1_7_3B");
    };

    test("a GPU type GR00T N1.7 cannot run on is refused although eu-west-1 drops it", () => {
        expect(
            loadConfig("eu-west-1", gr00tOn("eu-west-1", ["p4d.24xlarge", "g6.4xlarge"]))
        ).toThrow(
            /gr00tN1_7_3B\.instanceTypes includes g6\.4xlarge \(NVIDIA L4, 24 GB\)\. GR00T N1\.7/
        );
        expect(gr00tRuleFires("eu-west-1", ["p4d.24xlarge", "g6.4xlarge"])).toBe(true);
    });

    test("a GR00T N1.7 list that loses a type eu-west-1 does not offer is not refused", () => {
        const config = loadConfig(
            "eu-west-1",
            gr00tOn("eu-west-1", ["g6e.4xlarge", "p4d.24xlarge"])
        )();
        expect(
            config.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.instanceTypes
        ).toEqual(["p4d.24xlarge"]);
        expect(gr00tRuleFires("eu-west-1", ["g6e.4xlarge", "p4d.24xlarge"])).toBe(false);
    });

    const supersOn = (c: any) => {
        c.app.useGlobalVpc.enabled = true;
        enableTier(c, "useNvidiaCosmos3", "modelsOmni.super64B", "ap-southeast-1");
        enableTier(c, "useNvidiaCosmos3", "modelsOmni.superText2Image64B", "ap-southeast-1", false);
    };

    test("Cosmos 3 Super variants that share no type once ap-southeast-1 reduces a list: the error says so", () => {
        expect(loadConfig("ap-southeast-1", supersOn)).toThrow(
            new Error(
                "Configuration Error: the enabled useNvidiaCosmos3.modelsOmni Super variants share one AWS " +
                    "Batch compute environment, and their instanceTypes have no type in common: " +
                    "super64B=[p4de.24xlarge]; superText2Image64B=[p5.48xlarge, p5e.48xlarge]. These are the " +
                    "lists after VAMS left out the types ap-southeast-1 does not offer (super64B: p5.48xlarge, " +
                    "p5e.48xlarge). Give them at least one instance type in common, or enable only one Super " +
                    "variant per deployment."
            )
        );
    });

    test("the ConfigBuilder refuses the same Super pair in ap-southeast-1, and accepts it in us-east-1", () => {
        const fired = (region: string) => {
            const cfg = makeDefaultConfig("commercial");
            cfg.env.region = region;
            supersOn(cfg);
            return evaluateRules(cfg).map((r) => r.id);
        };
        expect(fired("ap-southeast-1")).toContain("cosmos3-super-instancetypes-disjoint");
        expect(fired("us-east-1")).not.toContain("cosmos3-super-instancetypes-disjoint");
    });

    // The Cosmos 3 Edge keys (edge4B, edgeReason4B) and Nano keys (nano16B, nanoReason16B) share one
    // compute environment per tier, like the Super variants.
    const cosmos3On = (region: string, lists: Record<string, string[]>) => (c: any) => {
        c.app.useGlobalVpc.enabled = true;
        Object.keys(lists).forEach((model, i) =>
            enableTier(c, "useNvidiaCosmos3", `modelsOmni.${model}`, region, i === 0)
        );
        for (const [model, types] of Object.entries(lists)) {
            c.app.pipelines.useNvidiaCosmos3.modelsOmni[model].instanceTypes = types;
        }
    };
    const cosmos3Rules = (region: string, lists: Record<string, string[]>) => {
        const cfg = makeDefaultConfig("commercial");
        cfg.env.region = region;
        cosmos3On(region, lists)(cfg);
        return evaluateRules(cfg).map((r) => r.id);
    };

    test("a Cosmos 3 Edge type too small for the job is refused although eu-west-1 drops it", () => {
        const lists = { edge4B: ["g5.4xlarge", "g6e.xlarge"] };
        expect(loadConfig("eu-west-1", cosmos3On("eu-west-1", lists))).toThrow(
            /edge4B\.instanceTypes includes g6e\.xlarge \(4 vCPUs/
        );
        expect(cosmos3Rules("eu-west-1", lists)).toContain("cosmos3-edge-instancetypes-size");
    });

    test("a Cosmos 3 Nano Reason type with too few GPUs is refused although eu-west-1 drops it", () => {
        const lists = { nanoReason16B: ["g5.12xlarge", "g6.4xlarge"] };
        expect(loadConfig("eu-west-1", cosmos3On("eu-west-1", lists))).toThrow(
            /nanoReason16B\.instanceTypes includes g6\.4xlarge, which has 1 GPU\(s\)/
        );
        expect(cosmos3Rules("eu-west-1", lists)).toContain(
            "cosmos3-nanoreason16b-instancetypes-gpu-count"
        );
    });

    test("Cosmos 3 Edge keys that share no type once eu-west-1 reduces a list: refused by both, with the reason", () => {
        const lists = { edge4B: ["g5.4xlarge", "g6e.4xlarge"], edgeReason4B: ["g6e.4xlarge"] };
        expect(loadConfig("eu-west-1", cosmos3On("eu-west-1", lists))).toThrow(
            new RegExp(
                "the enabled useNvidiaCosmos3\\.modelsOmni Edge keys share one AWS Batch compute " +
                    "environment, and their instanceTypes have no type in common: " +
                    "edge4B=\\[g5\\.4xlarge\\]; edgeReason4B=\\[g6e\\.4xlarge\\]\\. These are the lists after " +
                    "VAMS left out the types eu-west-1 does not offer \\(edge4B: g6e\\.4xlarge\\)\\."
            )
        );
        expect(cosmos3Rules("eu-west-1", lists)).toContain("cosmos3-edge-instancetypes-disjoint");
        expect(loadConfig("us-east-1", cosmos3On("us-east-1", lists))).not.toThrow();
        expect(cosmos3Rules("us-east-1", lists)).not.toContain(
            "cosmos3-edge-instancetypes-disjoint"
        );
    });
});
