/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * GR00T N1.7 beside GR00T N1.5 (issue #3170).
 *
 * `Gr00tBuilderNestedStack` creates one fine-tune construct per enabled `modelsFinetune` key. Turning N1.7 on adds
 * resources only: every resource of an N1.5-only synth keeps its logical id and type, the N1.7 vamsExecute function
 * carries `GR00T_MODEL_VERSION` (the N1.5 one does not), each model's custom-named state machine log group is its
 * own, and with `useCodeBuild` each model gets its own repository and build project. With N1.5 enabled the nested
 * stack carries the deprecation warning `vams:gr00tN1_5_3BDeprecated`.
 *
 * `getConfig()` backfills a missing `gr00tN1_7_3B` block as off, checks the N1.7 block like the N1.5 one (plus
 * `maxVCpus`), and logs the N1.5 deprecation. It reads `config/config.json` from disk, so those tests serve a chosen
 * template through a mocked `fs.readFileSync`, as `gr00tInstanceTypeGpuMemory.test.ts` does.
 */

import * as fs from "fs";
import * as cdk from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as events from "aws-cdk-lib/aws-events";
import * as kms from "aws-cdk-lib/aws-kms";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as s3 from "aws-cdk-lib/aws-s3";
import { Annotations, Match, Template } from "aws-cdk-lib/assertions";
import * as Config from "../../config/config";
import * as Service from "../../lib/helper/service-helper";
import * as s3AssetBuckets from "../../lib/helper/s3AssetBuckets";
import { storageResources } from "../../lib/nestedStacks/storage/storageBuilder-nestedStack";
import { Gr00tBuilderNestedStack } from "../../lib/nestedStacks/pipelines/genAi/nvidia/gr00t/gr00tBuilder-nestedStack";
import commercialTemplate from "../../config/config.template.commercial.json";
import { newTestApp } from "../support/testApp";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";
import { makeDefaultConfig } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/defaults";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

const ACCOUNT = "123456789012";
const REGION = "us-east-1";
const SECRET_ARN = `arn:aws:secretsmanager:${REGION}:${ACCOUNT}:secret:test/hf-token-AbCdEf`; // pragma: allowlist secret - a test ARN, not a secret

type Models = { n15: boolean; n17: boolean; codeBuild?: boolean };

const mockConfig = (models: Models): Config.Config => {
    const config = JSON.parse(JSON.stringify(commercialTemplate)) as Config.Config;
    config.env.account = ACCOUNT;
    config.env.region = REGION;
    config.env.partition = "aws";
    config.env.coreStackName = "vams-test-us-east-1";
    config.app.baseStackName = "vams-test";
    config.app.useGlobalVpc.enabled = true;
    config.app.useGlobalVpc.useForAllLambdas = false;
    config.enableCdkNag = false;
    config.resourceNamesSSMParamPrefix = "/vams-test-us-east-1/resourceNames";
    const gr00t = config.app.pipelines.useNvidiaGr00t;
    gr00t.enabled = true;
    gr00t.huggingFaceTokenSecretArn = SECRET_ARN;
    gr00t.useCodeBuild = models.codeBuild ?? true;
    gr00t.modelsFinetune.gr00tN1_5_3B.enabled = models.n15;
    gr00t.modelsFinetune.gr00tN1_7_3B.enabled = models.n17;
    gr00t.modelsFinetune.gr00tN1_5_3B.autoRegisterWithVAMS = false;
    gr00t.modelsFinetune.gr00tN1_7_3B.autoRegisterWithVAMS = false;
    return config;
};

/** The GR00T nested stack of a test app with the given models on. */
const synthGr00t = (models: Models): Gr00tBuilderNestedStack => {
    const config = mockConfig(models);
    Service.SetConfig(config);
    const app = newTestApp();
    // One stack name for every synth (each in its own app), since a cross-construct ingress rule's logical id
    // carries the stack's path.
    const stack = new cdk.Stack(app, "Gr00tTest", { env: { account: ACCOUNT, region: REGION } });
    const vpc = new ec2.Vpc(stack, "Vpc", { maxAzs: 2 });
    const assetBucket = new s3.Bucket(stack, "AssetBucket");
    s3AssetBuckets.getS3AssetBucketRecords().length = 0;
    s3AssetBuckets.addS3AssetBucket(assetBucket, "/", "db", undefined, undefined, true);
    const storage = {
        encryption: { kmsKey: new kms.Key(stack, "Key") },
        s3: {
            assetAuxiliaryBucket: new s3.Bucket(stack, "AuxBucket"),
            artefactsBucket: new s3.Bucket(stack, "ArtefactsBucket"),
            accessLogsBucket: new s3.Bucket(stack, "AccessLogsBucket"),
        },
        eventBridge: { orchestrationBus: new events.EventBus(stack, "Bus") },
    } as unknown as storageResources;
    return new Gr00tBuilderNestedStack(stack, "Gr00tBuilderNestedStack", {
        config,
        vpc,
        pipelineSubnets: vpc.privateSubnets,
        pipelineSecurityGroups: [new ec2.SecurityGroup(stack, "Sg", { vpc })],
        storageResources: storage,
        lambdaCommonBaseLayer: lambda.LayerVersion.fromLayerVersionArn(
            stack,
            "Layer",
            `arn:aws:lambda:${REGION}:${ACCOUNT}:layer:vams-test-common:1`
        ) as lambda.LayerVersion,
        importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
    });
};

const resourcesOf = (nested: Gr00tBuilderNestedStack) =>
    Template.fromStack(nested).toJSON().Resources as Record<
        string,
        { Type: string; Properties?: any }
    >;

/** Each Lambda function's environment variables, keyed by logical id. */
const functionEnvironments = (
    nested: Gr00tBuilderNestedStack
): Record<string, Record<string, unknown>> => {
    const out: Record<string, Record<string, unknown>> = {};
    for (const [id, r] of Object.entries(resourcesOf(nested))) {
        if (r.Type === "AWS::Lambda::Function")
            out[id] = r.Properties?.Environment?.Variables ?? {};
    }
    return out;
};

describe("GR00T N1.7 beside N1.5 in the GR00T nested stack", () => {
    const n15Only = synthGr00t({ n15: true, n17: false });
    const both = synthGr00t({ n15: true, n17: true });
    const n17Only = synthGr00t({ n15: false, n17: true });

    test("every resource of an N1.5-only deployment keeps its logical id and type when N1.7 is turned on", () => {
        const before = resourcesOf(n15Only);
        const after = resourcesOf(both);
        const changed = Object.entries(before)
            .filter(([id, r]) => after[id]?.Type !== r.Type)
            .map(([id]) => id);
        expect(Object.keys(before).length).toBeGreaterThan(30);
        expect(changed).toEqual([]);
        expect(Object.keys(after).length).toBeGreaterThan(Object.keys(before).length);
    });

    test("the N1.7 resources sit under their own construct", () => {
        const added = Object.keys(resourcesOf(both)).filter((id) => !(id in resourcesOf(n15Only)));
        const outsideN17 = added.filter((id) => !/Gr00tFinetuneN17|gr00tfinetunen17/i.test(id));
        // The N1.7 CodeBuild resources live under Gr00tCodeBuild with the gr00t-finetune-n1-7 key, and the EFS
        // security group gains an ingress rule from the N1.7 Batch security group.
        expect(outsideN17.every((id) => /Gr00tCodeBuild|Gr00tCommon/.test(id))).toBe(true);
    });

    test("only the N1.7 vamsExecute function names its model version", () => {
        const versions = (nested: Gr00tBuilderNestedStack) =>
            Object.entries(functionEnvironments(nested))
                .filter(([id]) => id.includes("vamsExecuteGr00tFinetunePipeline"))
                .map(([id, env]) => [
                    id.includes("N17") ? "n17" : "n15",
                    env.GR00T_MODEL_VERSION ?? null,
                ]);
        expect(versions(both).sort()).toEqual([
            ["n15", null],
            ["n17", "N1.7"],
        ]);
        expect(versions(n15Only)).toEqual([["n15", null]]);
    });

    test("each model's state machine log group has its own name", () => {
        const names = Object.values(resourcesOf(both))
            .filter((r) => r.Type === "AWS::Logs::LogGroup")
            .map((r) => JSON.stringify(r.Properties?.LogGroupName ?? ""))
            .filter((n) => n.includes("VAMSstateMachine-Gr00tFinetune"));
        expect(names).toHaveLength(2);
        expect(new Set(names).size).toBe(2);
        expect(names.some((n) => n.includes("VAMSstateMachine-Gr00tFinetuneN17"))).toBe(true);
    });

    test("with useCodeBuild each model gets its own repository and build project", () => {
        const count = (nested: Gr00tBuilderNestedStack, type: string) =>
            Object.values(resourcesOf(nested)).filter((r) => r.Type === type).length;
        expect(count(both, "AWS::ECR::Repository")).toBe(2);
        expect(count(both, "AWS::CodeBuild::Project")).toBe(2);
        expect(count(n17Only, "AWS::ECR::Repository")).toBe(1);
        const outputs = Object.keys(Template.fromStack(both).toJSON().Outputs ?? {});
        expect(outputs.some((o) => o.includes("Gr00tFinetuneN17CodeBuildProject"))).toBe(true);
    });

    test("two job definitions, one per model, each reserving one GPU", () => {
        const jobDefinitions = Object.entries(resourcesOf(both)).filter(
            ([, r]) => r.Type === "AWS::Batch::JobDefinition"
        );
        expect(jobDefinitions.map(([id]) => id.includes("gr00tN17") || id.includes("N17"))).toEqual(
            expect.arrayContaining([true, false])
        );
        for (const [, r] of jobDefinitions) {
            expect(r.Properties.ContainerProperties.ResourceRequirements).toEqual([
                { Type: "GPU", Value: "1" },
            ]);
        }
    });

    test("the N1.5 deprecation warning is on the stack only while N1.5 is enabled", () => {
        // A nested stack is not an assembly artifact of its own; its annotations are the parent stack's.
        const parent = (nested: Gr00tBuilderNestedStack) =>
            Annotations.fromStack(nested.nestedStackParent as cdk.Stack);
        const deprecated = Match.stringLikeRegexp("gr00tN1_5_3B is deprecated");
        parent(both).hasWarning("*", deprecated);
        parent(n15Only).hasWarning("*", deprecated);
        parent(n17Only).hasNoWarning("*", deprecated);
    });
});

/** getConfig() over the commercial template with `mutate` applied, as config.json. */
function resolve(mutate: (c: any) => void): () => Config.Config {
    const config = JSON.parse(JSON.stringify(commercialTemplate));
    config.env.region = REGION;
    config.env.account = ACCOUNT;
    config.app.baseStackName = "vamstest";
    config.app.useGlobalVpc.enabled = true;
    mutate(config);
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (p: string, ...rest: unknown[]) => {
            if (typeof p === "string" && p.endsWith("config.json")) return JSON.stringify(config);
            return realReadFileSync(p, ...rest);
        }
    );
    return () => Config.getConfig(newTestApp());
}

const enableGr00t = (c: any) => {
    c.app.pipelines.useNvidiaGr00t.enabled = true;
    c.app.pipelines.useNvidiaGr00t.huggingFaceTokenSecretArn = SECRET_ARN;
};

describe("getConfig() and the GR00T N1.7 block", () => {
    let warn: jest.SpyInstance;
    beforeEach(() => {
        warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
    });
    afterEach(() => {
        warn.mockRestore();
        (fs.readFileSync as unknown as jest.Mock).mockImplementation(realReadFileSync);
    });
    const warnings = () => warn.mock.calls.map((a) => String(a[0]));

    test("a configuration written before v2.8.0 gets the N1.7 block off", () => {
        const config = resolve((c) => {
            enableGr00t(c);
            c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B.enabled = true;
            delete c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B;
        })();
        expect(config.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B).toEqual({
            enabled: false,
            autoRegisterWithVAMS: true,
            instanceTypes: ["g6e.4xlarge", "g6e.12xlarge"],
            maxVCpus: 192,
        });
    });

    test("N1.7 alone is a model, so the pipeline is not refused for having none", () => {
        expect(
            resolve((c) => {
                enableGr00t(c);
                c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.enabled = true;
            })
        ).not.toThrow();
        expect(warnings().filter((w) => w.includes("gr00tN1_5_3B is deprecated"))).toEqual([]);
    });

    test("no model at all is still refused", () => {
        expect(resolve((c) => enableGr00t(c))).toThrow(/no model types are enabled/);
    });

    test("N1.5 enabled logs the deprecation once", () => {
        resolve((c) => {
            enableGr00t(c);
            c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B.enabled = true;
        })();
        expect(warnings().filter((w) => w === Config.GR00T_N1_5_DEPRECATION_WARNING)).toHaveLength(
            1
        );
    });

    test.each([[[]], [0], [-4]])(
        "N1.7 refuses an empty list or a maxVCpus not above 0 (%p)",
        (value) => {
            const run = resolve((c) => {
                enableGr00t(c);
                const m = c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B;
                m.enabled = true;
                if (Array.isArray(value)) m.instanceTypes = value;
                else m.maxVCpus = value;
            });
            expect(run).toThrow(/gr00tN1_7_3B\.(instanceTypes|maxVCpus)/);
        }
    );

    // GR00T N1.7 needs an NVIDIA GPU of the Ampere generation or newer with 40 GB or more (Isaac-GR00T's hardware
    // recommendation, and the prebuilt flash-attn wheel): a list naming an unsuited family is refused.
    test.each([
        ["g5.12xlarge", "NVIDIA A10G, 24 GB"],
        ["g6.12xlarge", "NVIDIA L4, 24 GB"],
        ["p3dn.24xlarge", "NVIDIA V100, 32 GB, older than Ampere"],
        ["g4dn.12xlarge", "NVIDIA T4, 16 GB"],
    ])("an N1.7 list with %s is refused, naming the type and its GPU", (instanceType, gpu) => {
        const run = resolve((c) => {
            enableGr00t(c);
            const m = c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B;
            m.enabled = true;
            m.instanceTypes = ["g6e.4xlarge", instanceType];
        });
        expect(run).toThrow(
            `useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.instanceTypes includes ${instanceType} (${gpu})`
        );
    });

    test.each([
        ["g6e.4xlarge", "g6e.12xlarge"],
        ["p4d.24xlarge"],
        ["p4de.24xlarge"],
        ["p5.4xlarge"],
    ])(
        "an N1.7 list of 40 GB or larger Ampere or newer types (%s) deploys without a GPU warning",
        (...instanceTypes) => {
            resolve((c) => {
                enableGr00t(c);
                const m = c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B;
                m.enabled = true;
                m.instanceTypes = instanceTypes;
            })();
            expect(warnings().filter((w) => w.includes("gr00tN1_7_3B.instanceTypes"))).toEqual([]);
        }
    );

    test("N1.5 keeps its warning for a 24 GB GPU (the N1.7 rule is N1.7-only)", () => {
        resolve((c) => {
            enableGr00t(c);
            const m = c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B;
            m.enabled = true;
            m.instanceTypes = ["g5.12xlarge", "g6e.4xlarge"];
        })();
        expect(
            warnings().filter((w) =>
                w.startsWith(
                    "Configuration Warning: useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B.instanceTypes includes g5.12xlarge"
                )
            )
        ).toHaveLength(1);
    });

    test.each(Object.keys(Config.GR00T_N1_7_UNSUITED_GPU_FAMILIES))(
        "the ConfigBuilder refuses the N1.7 family %s as getConfig() does",
        (family) => {
            const cfg: any = makeDefaultConfig("commercial");
            const gr00t = cfg.app.pipelines.useNvidiaGr00t;
            gr00t.enabled = true;
            gr00t.huggingFaceTokenSecretArn = SECRET_ARN;
            gr00t.modelsFinetune.gr00tN1_7_3B.enabled = true;
            gr00t.modelsFinetune.gr00tN1_7_3B.instanceTypes = ["g6e.4xlarge", `${family}.12xlarge`];
            const rule = evaluateRules(cfg).find(
                (r) => r.id === "gr00t-instancetypes-gpu-memory-gr00tN1_7_3B"
            );
            expect(rule?.severity).toBe("error");
        }
    );

    test("the ConfigBuilder raises nothing for the default N1.7 list", () => {
        const cfg: any = makeDefaultConfig("commercial");
        const gr00t = cfg.app.pipelines.useNvidiaGr00t;
        gr00t.enabled = true;
        gr00t.huggingFaceTokenSecretArn = SECRET_ARN;
        gr00t.modelsFinetune.gr00tN1_7_3B.enabled = true;
        expect(
            evaluateRules(cfg).filter((r) => r.id === "gr00t-instancetypes-gpu-memory-gr00tN1_7_3B")
        ).toEqual([]);
    });

    test("the HuggingFace token is required with N1.7 alone", () => {
        expect(
            resolve((c) => {
                c.app.pipelines.useNvidiaGr00t.enabled = true;
                c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.enabled = true;
            })
        ).toThrow(/requires a HuggingFace token/);
    });
});
