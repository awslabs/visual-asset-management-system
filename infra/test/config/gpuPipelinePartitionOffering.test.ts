/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * GPU pipelines in the AWS GovCloud (US) and AWS European Sovereign Cloud partitions. Neither GovCloud
 * Region offers G5, G6e, P5e or P4de, AWS GovCloud (US-West) offers P5 and AWS GovCloud (US-East) does
 * not, and G6 is the European Sovereign Cloud's only accelerated family. So:
 *
 *  * an NVIDIA model tier sized for families the Region does not offer is refused by getConfig() there,
 *    with a message naming the tier and the fix (the rows below are the expected set, written out
 *    rather than read from config.ts, so a row dropped from the table fails here);
 *  * the restricted templates list only offered types for the pipelines that can run there (Isaac Lab,
 *    Image to 3D, and the P5 tiers in GovCloud), and Isaac Lab and the Gaussian splat toolbox default
 *    to offered types when the config names none;
 *  * the ConfigBuilder mirrors each refusal as an error rule with the same words.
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
    RULES,
    evaluateRules,
} from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

afterEach(() => {
    // Restored to delegating rather than cleared, or a later synth in this process reads nothing.
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(realReadFileSync);
});

const PARTITION_OF: Record<string, string> = {
    "us-east-1": "aws",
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
    "us-gov-west-1": govcloudTemplate,
    "us-gov-east-1": govcloudTemplate,
    "eusc-de-east-1": eusovereignTemplate,
};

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

/** Turns on `tier` of `pipeline`, alone, with a Hugging Face token secret ARN of the Region's partition. */
function enableTier(c: any, pipeline: string, tier: string, region: string) {
    const block = c.app.pipelines[pipeline];
    block.enabled = true;
    block.huggingFaceToken = "";
    block.huggingFaceTokenSecretArn = `arn:${PARTITION_OF[region]}:secretsmanager:${region}:123456789012:secret:vams-hf-token-AbCdEf`;
    for (const group of Object.keys(block).filter((k) => k.startsWith("models"))) {
        for (const model of Object.keys(block[group])) block[group][model].enabled = false;
    }
    const [group, model] = tier.split(".");
    block[group][model].enabled = true;
}

const expectedMessage = (pipeline: string, tier: string, families: string, region: string) => {
    const path = `app.pipelines.${pipeline}.${tier}`;
    return (
        `${path} is enabled while deploying to ${region} (${
            LABEL[PARTITION_OF[region]]
        }). AWS does ` +
        `not offer the ${families} GPU instances this model tier is sized for in that Region, so AWS ` +
        `Batch could never start its jobs and they would wait in RUNNABLE with no error. Set ` +
        `${path}.enabled to false.`
    );
};

const ALL_RESTRICTED = ["us-gov-west-1", "us-gov-east-1", "eusc-de-east-1"];
const NOT_IN_GOVCLOUD_EAST_OR_EUSC = ["us-gov-east-1", "eusc-de-east-1"];

/** [pipeline, tier, families, Regions that refuse it, restricted Regions that accept it]. */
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
    ["useNvidiaGr00t", "modelsFinetune.gr00tN1_5_3B", "G6e", ALL_RESTRICTED, []],
];

const REFUSED = TIERS.flatMap(([pipeline, tier, families, refused]) =>
    refused.map((region) => [pipeline, tier, families, region] as const)
);
const ACCEPTED = TIERS.flatMap(([pipeline, tier, , , accepted]) =>
    accepted.map((region) => [pipeline, tier, region] as const)
);

describe("getConfig() refuses NVIDIA model tiers the Region cannot run", () => {
    test.each(REFUSED)("%s.%s (%s) is refused in %s", (pipeline, tier, families, region) => {
        const run = loadConfig(region, (c) => enableTier(c, pipeline, tier, region));
        expect(run).toThrow(
            new Error("Configuration Error: " + expectedMessage(pipeline, tier, families, region))
        );
    });

    test.each(ACCEPTED)(
        "%s.%s deploys in %s with the template's P5 list",
        (pipeline, tier, region) => {
            const run = loadConfig(region, (c) => enableTier(c, pipeline, tier, region));
            expect(run).not.toThrow();
        }
    );

    test.each(TIERS.map(([pipeline, tier]) => [pipeline, tier] as const))(
        "%s.%s is not refused in the commercial partition",
        (pipeline, tier) => {
            const run = loadConfig("us-east-1", (c) => enableTier(c, pipeline, tier, "us-east-1"));
            expect(run).not.toThrow(/GPU instances this model tier is sized for/);
        }
    );

    test("a tier whose pipeline is off is not refused", () => {
        const run = loadConfig("eusc-de-east-1", (c) => {
            enableTier(c, "useNvidiaGr00t", "modelsFinetune.gr00tN1_5_3B", "eusc-de-east-1");
            c.app.pipelines.useNvidiaGr00t.enabled = false;
        });
        expect(run).not.toThrow();
    });

    test("the table refuses exactly the expected tiers and locations", () => {
        const fromConfig = Config.GPU_MODEL_TIERS_NOT_OFFERED.map((e) => ({
            pipeline: e.pipeline,
            tier: e.tier,
            families: e.families,
            partitions: [...e.partitions].sort(),
            regions: [...e.regions].sort(),
        }));
        const expected = TIERS.map(([pipeline, tier, families, refused]) => ({
            pipeline,
            tier,
            families,
            partitions: refused.length === 3 ? ["aws-eusc", "aws-us-gov"] : ["aws-eusc"],
            regions: refused.length === 3 ? [] : ["us-gov-east-1"],
        }));
        expect(fromConfig).toEqual(expected);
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
        ["eusc-de-east-1", "EU Sovereign"],
    ])("Isaac Lab and Image to 3D deploy from the %s template (%s)", (region) => {
        const run = loadConfig(region, (c) => {
            c.app.pipelines.useIsaacLabTraining.enabled = true;
            c.app.pipelines.useIsaacLabTraining.acceptNvidiaEula = true;
            c.app.pipelines.useImageTo3d.enabled = true;
            c.app.pipelines.useImageTo3d.huggingFaceTokenSecretArn = `arn:${PARTITION_OF[region]}:secretsmanager:${region}:123456789012:secret:vams-hf-token-AbCdEf`;
        });
        expect(run).not.toThrow();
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
        expect(Config.defaultIsaacLabInstanceTypes("aws-us-gov")).toEqual(
            (govcloudTemplate as any).app.pipelines.useIsaacLabTraining.instanceTypes
        );
        expect(Config.defaultIsaacLabInstanceTypes("aws-eusc")).toEqual(
            (eusovereignTemplate as any).app.pipelines.useIsaacLabTraining.instanceTypes
        );
        expect(Config.defaultIsaacLabInstanceTypes(undefined)).toEqual([
            ...Config.DEFAULT_ISAAC_LAB_INSTANCE_TYPES,
        ]);
    });

    const splatComputeEnvironmentTypes = (partition: string): string[] => {
        const h = makePipelineHarness(`SplatPartition${partition.replace(/-/g, "")}`, (c) => {
            c.env.partition = partition;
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
        ["aws", ["g5.4xlarge", "g5.8xlarge", "g6.4xlarge", "g6.8xlarge"]],
        ["aws-us-gov", ["g6.4xlarge", "g6.8xlarge"]],
        ["aws-eusc", ["g6.4xlarge", "g6.8xlarge"]],
    ])("the Gaussian splat toolbox compute environment in %s", (partition, expected) => {
        expect(splatComputeEnvironmentTypes(partition)).toEqual(expected);
    });
});

describe("every GPU compute environment lists only types the Region offers", () => {
    // GPU families offered in us-gov-west-1 (Amazon EC2 instance type offerings, read 2026-12-24) and in
    // eusc-de-east-1 (the Amazon EC2 instance types by Region page). CPU types are not checked.
    const OFFERED: Record<string, string[]> = {
        govcloud: ["g4dn", "g6", "g7", "gr6", "p3dn", "p4d", "p5", "p5en", "p6-b200"],
        eusovereign: ["g6"],
    };
    const hfArn = (c: any) =>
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
        Object.assign(p.useImageTo3d, { enabled: true, huggingFaceTokenSecretArn: hfArn(c) });
        if (c.env.partition !== "aws-us-gov") return;
        Object.assign(p.useNvidiaCosmos, { enabled: true, huggingFaceTokenSecretArn: hfArn(c) });
        p.useNvidiaCosmos.modelsTransfer.transfer2B.enabled = true;
        Object.assign(p.useNvidiaCosmos3, { enabled: true, huggingFaceTokenSecretArn: hfArn(c) });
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

describe("ConfigBuilder validation.ts mirrors the refusals", () => {
    const ruleId = (pipeline: string, tier: string) =>
        `gpu-model-tier-not-offered-${pipeline}-${tier}`;

    test("one rule per refused tier, and no other", () => {
        const ids = RULES.map((r) => r.id)
            .filter((id) => id.startsWith("gpu-model-tier-not-offered-"))
            .sort();
        expect(ids).toEqual(TIERS.map(([pipeline, tier]) => ruleId(pipeline, tier)).sort());
    });

    const presetFor = (region: string) =>
        makeDefaultConfig(region.startsWith("eusc") ? "eusovereign" : "govcloud");

    test.each(REFUSED)(
        "%s.%s (%s) is an error in %s, in getConfig()'s words",
        (pipeline, tier, families, region) => {
            const cfg = presetFor(region);
            cfg.env.region = region;
            enableTier(cfg, pipeline, tier, region);
            const fired = evaluateRules(cfg).filter((r) => r.id === ruleId(pipeline, tier));
            expect(fired).toHaveLength(1);
            expect(fired[0].severity).toBe("error");
            expect(fired[0].message).toBe(expectedMessage(pipeline, tier, families, region));
        }
    );

    test.each(ACCEPTED)("%s.%s raises no such rule in %s", (pipeline, tier, region) => {
        const cfg = presetFor(region);
        cfg.env.region = region;
        enableTier(cfg, pipeline, tier, region);
        const ids = evaluateRules(cfg).map((r) => r.id);
        expect(ids.filter((id) => id.startsWith("gpu-model-tier-not-offered-"))).toEqual([]);
    });

    test("silent while the region is unset", () => {
        const cfg = makeDefaultConfig("govcloud");
        cfg.env.region = null;
        enableTier(cfg, "useNvidiaGr00t", "modelsFinetune.gr00tN1_5_3B", "us-gov-west-1");
        const ids = evaluateRules(cfg).map((r) => r.id);
        expect(ids).not.toContain(ruleId("useNvidiaGr00t", "modelsFinetune.gr00tN1_5_3B"));
    });
});
