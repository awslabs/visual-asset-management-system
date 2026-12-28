/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * GR00T N1.7, the only GR00T fine-tuning model since v2.8.0 replaced GR00T N1.5 (issues #3170, #3201).
 *
 * `Gr00tBuilderNestedStack` creates the N1.7 fine-tune construct (`Gr00tFinetuneN17`) and no GR00T N1.5 resource:
 * one image, compute environment, job queue, job definition, state machine and vamsExecute function (with
 * `GR00T_MODEL_VERSION=N1.7`), and with `useCodeBuild` one repository and build project. The construct and CodeBuild
 * ids are the ones N1.7 had beside N1.5, so removing N1.5 from a deployment that ran both replaces no N1.7 resource.
 *
 * `getConfig()` refuses an enabled `gr00tN1_5_3B` block under an enabled `useNvidiaGr00t` with
 * `GR00T_N1_5_REMOVED_ERROR`, drops any other `gr00tN1_5_3B` block, backfills a missing `gr00tN1_7_3B` block as off,
 * and checks the N1.7 block: a non-empty list of types GR00T N1.7 can run on, and `maxVCpus`. The ConfigBuilder
 * mirrors both. `getConfig()` reads `config/config.json` from disk, so those tests serve a chosen template through a
 * mocked `fs.readFileSync`. Do not call `jest.resetModules()`: it re-runs the `jest.mock("fs")` factory and
 * getConfig() would read the real config.json.
 */

import * as fs from "fs";
import * as path from "path";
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

type Models = { codeBuild: boolean };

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
    gr00t.useCodeBuild = models.codeBuild;
    gr00t.modelsFinetune.gr00tN1_7_3B.enabled = true;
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

describe("the GR00T nested stack deploys GR00T N1.7 only", () => {
    const codeBuild = synthGr00t({ codeBuild: true });
    const inline = synthGr00t({ codeBuild: false });
    const ofType = (nested: Gr00tBuilderNestedStack, type: string) =>
        Object.entries(resourcesOf(nested)).filter(([, r]) => r.Type === type);

    test.each([
        ["with useCodeBuild", codeBuild],
        ["with the inline image", inline],
    ])("no GR00T N1.5 resource or value is synthesized (%s)", (_label, nested) => {
        const ids = Object.keys(resourcesOf(nested));
        // [control] the N1.7 construct is there.
        expect(ids.filter((id) => id.startsWith("Gr00tFinetuneN17")).length).toBeGreaterThan(20);
        // The N1.5 construct was Gr00tFinetune and its CodeBuild key gr00t-finetune; N1.7 keeps Gr00tFinetuneN17
        // and gr00t-finetune-n1-7.
        expect(ids.filter((id) => /^Gr00tFinetune(?!N17)/.test(id))).toEqual([]);
        expect(
            ids.filter((id) => id.startsWith("Gr00tCodeBuild") && /gr00tfinetune(?!n17)/.test(id))
        ).toEqual([]);
        const text = JSON.stringify(Template.fromStack(nested).toJSON());
        for (const n15 of [
            "gr00tN1_5_3B",
            "nvidia-gr00t-finetune-n1-5-3b",
            "GR00T-N1.5",
            "VAMS-Gr00t-Finetune-Batch",
        ]) {
            expect([n15, text.includes(n15)]).toEqual([n15, false]);
        }
    });

    test("the one vamsExecute function names its model version", () => {
        const versions = Object.entries(functionEnvironments(codeBuild))
            .filter(([id]) => id.includes("vamsExecuteGr00tFinetunePipeline"))
            .map(([id, env]) => [
                id.startsWith("Gr00tFinetuneN17"),
                env.GR00T_MODEL_VERSION ?? null,
            ]);
        expect(versions).toEqual([[true, "N1.7"]]);
    });

    test("one state machine log group, named for N1.7", () => {
        const names = Object.values(resourcesOf(codeBuild))
            .filter((r) => r.Type === "AWS::Logs::LogGroup")
            .map((r) => JSON.stringify(r.Properties?.LogGroupName ?? ""))
            .filter((n) => n.includes("VAMSstateMachine-Gr00tFinetune"));
        expect(names).toHaveLength(1);
        expect(names[0]).toContain("VAMSstateMachine-Gr00tFinetuneN17");
    });

    test("with useCodeBuild, one repository and build project, under the N1.7 key", () => {
        const repositories = ofType(codeBuild, "AWS::ECR::Repository");
        expect(repositories).toHaveLength(1);
        expect(repositories[0][0]).toMatch(/^Gr00tCodeBuildEcrRepogr00tfinetunen17/);
        expect(ofType(codeBuild, "AWS::CodeBuild::Project")).toHaveLength(1);
        expect(ofType(inline, "AWS::ECR::Repository")).toEqual([]);
        const outputs = Object.keys(Template.fromStack(codeBuild).toJSON().Outputs ?? {});
        expect(outputs.some((o) => o.includes("Gr00tFinetuneN17CodeBuildProject"))).toBe(true);
    });

    test("one job definition and one compute environment, each job reserving one GPU", () => {
        const jobDefinitions = ofType(codeBuild, "AWS::Batch::JobDefinition");
        expect(jobDefinitions).toHaveLength(1);
        expect(jobDefinitions[0][1].Properties.ContainerProperties.ResourceRequirements).toEqual([
            { Type: "GPU", Value: "1" },
        ]);
        expect(ofType(codeBuild, "AWS::Batch::ComputeEnvironment")).toHaveLength(1);
        expect(ofType(codeBuild, "AWS::Batch::JobQueue")).toHaveLength(1);
    });

    test("the stack carries no warning about GR00T N1.5", () => {
        // A nested stack is not an assembly artifact of its own; its annotations are the parent stack's.
        Annotations.fromStack(codeBuild.nestedStackParent as cdk.Stack).hasNoWarning(
            "*",
            Match.stringLikeRegexp("N1_5|N1\\.5")
        );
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

/** The GR00T N1.5 block a configuration written before v2.8.0 carries. */
const n15Block = (enabled: unknown) => ({
    enabled,
    autoRegisterWithVAMS: true,
    instanceTypes: ["g6e.4xlarge", "g6e.12xlarge"],
    maxVCpus: 192,
});

const DEFAULT_INSTANCE_TYPES = ["g6e.4xlarge", "g6e.12xlarge"];
const CONFIG_DIR = path.join(__dirname, "../../config");
const SHIPPED_CONFIG_FILES = [
    "config.json",
    "config.template.commercial.json",
    "config.template.govcloud.json",
    "config.template.eusovereign.json",
];

describe("getConfig() and the removed GR00T N1.5 block", () => {
    let warn: jest.SpyInstance;
    beforeEach(() => {
        warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
    });
    afterEach(() => {
        warn.mockRestore();
        (fs.readFileSync as unknown as jest.Mock).mockImplementation(realReadFileSync);
    });

    test("an enabled N1.5 block under an enabled pipeline is refused with the removal message", () => {
        const run = resolve((c) => {
            enableGr00t(c);
            c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B = n15Block(true);
            c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.enabled = true;
        });
        expect(run).toThrow(Config.GR00T_N1_5_REMOVED_ERROR);
    });

    test("a v2.7 configuration (N1.5 on, no N1.7 block) gets the removal message, not 'no model'", () => {
        const run = resolve((c) => {
            enableGr00t(c);
            c.app.pipelines.useNvidiaGr00t.modelsFinetune = { gr00tN1_5_3B: n15Block(true) };
        });
        expect(run).toThrow(Config.GR00T_N1_5_REMOVED_ERROR);
    });

    test("the message names the replacement, the release, the checkpoints and the migration section", () => {
        const message = Config.GR00T_N1_5_REMOVED_ERROR;
        expect(message).toMatch(/^Configuration Error: /);
        expect(message).toContain("app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B");
        expect(message).toContain("v2.8.0 replaced GR00T N1.5 fine-tuning with GR00T N1.7");
        expect(message).toContain("cannot load a GR00T N1.5 checkpoint");
        expect(message).toContain("pipelines/nvidia-gr00t-finetune.md#upgrading-from-gr00t-n15");
    });

    test("the migration section the message points to exists", () => {
        const page = realReadFileSync(
            path.join(
                __dirname,
                "../../../documentation/docusaurus-site/docs/pipelines/nvidia-gr00t-finetune.md"
            ),
            "utf8"
        );
        // Docusaurus drops the dot of "N1.5" from the heading's anchor.
        expect(page).toMatch(/^## Upgrading from GR00T N1\.5$/m);
    });

    test("a disabled N1.5 block deploys, is dropped, and logs nothing about N1.5", () => {
        const config = resolve((c) => {
            enableGr00t(c);
            c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B = n15Block(false);
            c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.enabled = true;
        })();
        expect(config.app.pipelines.useNvidiaGr00t.modelsFinetune).not.toHaveProperty(
            "gr00tN1_5_3B"
        );
        expect(config.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.enabled).toBe(true);
        expect(
            warn.mock.calls.map((a) => String(a[0])).filter((w) => /N1_5|N1\.5/.test(w))
        ).toEqual([]);
    });

    test.each([["true"], [1], [null], [undefined]])(
        "only the boolean true is refused: N1.5 enabled %p deploys and is dropped",
        (value) => {
            const config = resolve((c) => {
                enableGr00t(c);
                c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B = n15Block(value);
                c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.enabled = true;
            })();
            expect(config.app.pipelines.useNvidiaGr00t.modelsFinetune).not.toHaveProperty(
                "gr00tN1_5_3B"
            );
        }
    );

    test("with the GR00T pipeline off, an enabled N1.5 block deploys nothing and is dropped", () => {
        const config = resolve((c) => {
            c.app.pipelines.useNvidiaGr00t.enabled = false;
            c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B = n15Block(true);
        })();
        expect(config.app.pipelines.useNvidiaGr00t.enabled).toBe(false);
        expect(config.app.pipelines.useNvidiaGr00t.modelsFinetune).not.toHaveProperty(
            "gr00tN1_5_3B"
        );
    });

    test("the v2.7.0 shipped shape (both off, N1.5 block only) deploys and gets the N1.7 block off", () => {
        const config = resolve((c) => {
            c.app.pipelines.useNvidiaGr00t.modelsFinetune = { gr00tN1_5_3B: n15Block(false) };
        })();
        expect(config.app.pipelines.useNvidiaGr00t.modelsFinetune).toEqual({
            gr00tN1_7_3B: {
                enabled: false,
                autoRegisterWithVAMS: true,
                instanceTypes: DEFAULT_INSTANCE_TYPES,
                maxVCpus: 192,
            },
        });
    });

    test.each(SHIPPED_CONFIG_FILES)("%s carries no GR00T N1.5 block", (file) => {
        const shipped = JSON.parse(realReadFileSync(path.join(CONFIG_DIR, file), "utf8"));
        expect(shipped.app.pipelines.useNvidiaGr00t.modelsFinetune).not.toHaveProperty(
            Config.RETIRED_GR00T_MODEL_KEY
        );
    });

    describe("the ConfigBuilder flags exactly the N1.5 blocks getConfig() refuses", () => {
        const builderFlags = (mutate: (c: any) => void) => {
            const cfg: any = makeDefaultConfig("commercial");
            mutate(cfg);
            const rule = evaluateRules(cfg).find((r) => r.id === "gr00t-n1-5-removed");
            if (rule) expect(rule.severity).toBe("error");
            return rule !== undefined;
        };
        const gr00tOn = (c: any) => {
            c.app.pipelines.useNvidiaGr00t.enabled = true;
            c.app.pipelines.useNvidiaGr00t.huggingFaceTokenSecretArn = SECRET_ARN;
            c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.enabled = true;
        };

        test("an enabled N1.5 block under an enabled pipeline is flagged", () => {
            expect(
                builderFlags((c) => {
                    gr00tOn(c);
                    c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B = n15Block(true);
                })
            ).toBe(true);
        });

        test.each([[false], ["true"], [1]])(
            "an N1.5 block with enabled %p is not flagged",
            (value) => {
                expect(
                    builderFlags((c) => {
                        gr00tOn(c);
                        c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B =
                            n15Block(value);
                    })
                ).toBe(false);
            }
        );

        test("an enabled N1.5 block with the pipeline off is not flagged", () => {
            expect(
                builderFlags((c) => {
                    c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B = n15Block(true);
                })
            ).toBe(false);
        });

        test.each(["commercial", "govcloud", "eusovereign"] as const)(
            "the %s preset has no N1.5 block and is not flagged",
            (profile) => {
                const cfg: any = makeDefaultConfig(profile);
                expect(cfg.app.pipelines.useNvidiaGr00t.modelsFinetune).not.toHaveProperty(
                    "gr00tN1_5_3B"
                );
                expect(evaluateRules(cfg).some((r) => r.id === "gr00t-n1-5-removed")).toBe(false);
            }
        );
    });
});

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

    test("getConfig() defaults the GR00T block, N1.7 off with the two g6e types, when it is absent", () => {
        const config = resolve((c) => {
            delete c.app.pipelines.useNvidiaGr00t;
        })();
        expect(config.app.pipelines.useNvidiaGr00t.modelsFinetune).toEqual({
            gr00tN1_7_3B: {
                enabled: false,
                autoRegisterWithVAMS: true,
                instanceTypes: DEFAULT_INSTANCE_TYPES,
                maxVCpus: 192,
            },
        });
    });

    test.each(SHIPPED_CONFIG_FILES)("%s ships N1.7 with the two g6e types", (file) => {
        const shipped = JSON.parse(realReadFileSync(path.join(CONFIG_DIR, file), "utf8"));
        expect(
            shipped.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.instanceTypes
        ).toEqual(DEFAULT_INSTANCE_TYPES);
    });

    test.each(["commercial", "govcloud", "eusovereign"] as const)(
        "the ConfigBuilder %s preset ships N1.7 with the two g6e types",
        (profile) => {
            const cfg: any = makeDefaultConfig(profile);
            expect(
                cfg.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.instanceTypes
            ).toEqual(DEFAULT_INSTANCE_TYPES);
        }
    );

    test("N1.7 enabled with the default list deploys without a warning", () => {
        expect(
            resolve((c) => {
                enableGr00t(c);
                c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.enabled = true;
            })
        ).not.toThrow();
        expect(warnings().filter((w) => w.includes("useNvidiaGr00t"))).toEqual([]);
    });

    test("no model at all is still refused", () => {
        expect(resolve((c) => enableGr00t(c))).toThrow(/no model types are enabled/);
    });

    test.each([[[]], ["g6e.4xlarge"], [0], [-4]])(
        "N1.7 refuses an empty list, a string instead of a list, or a maxVCpus not above 0 (%p)",
        (value) => {
            const run = resolve((c) => {
                enableGr00t(c);
                const m = c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B;
                m.enabled = true;
                if (typeof value === "number") m.maxVCpus = value;
                else m.instanceTypes = value;
            });
            expect(run).toThrow(
                /Configuration Error: useNvidiaGr00t\.modelsFinetune\.gr00tN1_7_3B\.(instanceTypes must be a non-empty array|maxVCpus)/
            );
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

    test("a disabled GR00T pipeline's N1.7 list is not checked", () => {
        expect(
            resolve((c) => {
                c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.instanceTypes = [
                    "g5.12xlarge",
                ];
            })
        ).not.toThrow();
    });

    const builderGpuRuleFires = (instanceTypes: string[]) => {
        const cfg: any = makeDefaultConfig("commercial");
        const gr00t = cfg.app.pipelines.useNvidiaGr00t;
        gr00t.enabled = true;
        gr00t.huggingFaceTokenSecretArn = SECRET_ARN;
        gr00t.modelsFinetune.gr00tN1_7_3B.enabled = true;
        gr00t.modelsFinetune.gr00tN1_7_3B.instanceTypes = instanceTypes;
        const rule = evaluateRules(cfg).find(
            (r) => r.id === "gr00t-instancetypes-gpu-memory-gr00tN1_7_3B"
        );
        if (rule) expect(rule.severity).toBe("error");
        return rule !== undefined;
    };

    test.each(Object.keys(Config.GR00T_N1_7_UNSUITED_GPU_FAMILIES))(
        "the ConfigBuilder refuses the N1.7 family %s as getConfig() does",
        (family) => {
            expect(builderGpuRuleFires(["g6e.4xlarge", `${family}.12xlarge`])).toBe(true);
        }
    );

    test("the ConfigBuilder fires for exactly the instance types getConfig() refuses", () => {
        // Every accelerated type VAMS knows, so the two family tables cannot drift apart.
        for (const instanceType of Object.keys(Config.GPU_COUNT_BY_INSTANCE_TYPE)) {
            const expected =
                Config.GR00T_N1_7_UNSUITED_GPU_FAMILIES[instanceType.split(".")[0]] !== undefined;
            expect([instanceType, builderGpuRuleFires([instanceType])]).toEqual([
                instanceType,
                expected,
            ]);
        }
    });

    test("the ConfigBuilder raises nothing for the default N1.7 list", () => {
        expect(builderGpuRuleFires(DEFAULT_INSTANCE_TYPES)).toBe(false);
    });

    test("the HuggingFace token is required with N1.7", () => {
        expect(
            resolve((c) => {
                c.app.pipelines.useNvidiaGr00t.enabled = true;
                c.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B.enabled = true;
            })
        ).toThrow(/requires a HuggingFace token/);
    });
});
