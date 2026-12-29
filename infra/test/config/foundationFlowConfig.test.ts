/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * NVIDIA FoundationFlow configuration (`app.pipelines.useNvidiaFoundationFlow`).
 *
 * - A config written before the block existed has none: getConfig() adds it with the pipeline off, so the
 *   deployment is unchanged; a partial block gets the keys it leaves out.
 * - The block stands alone: it needs no `useNvidiaCosmos` setting, and the Cosmos block knows no
 *   FoundationFlow model.
 * - Enabling it requires `acceptNvidiaNonCommercialLicense: true` (non-commercial NVIDIA License and the
 *   DINOv3 License), a Hugging Face token (literal or secret ARN), a VPC, a non-empty list of instance type
 *   names, no Turing or Volta family, no type too small for the pair job's vCPUs or registered memory
 *   (g5.xlarge, g6.xlarge), and a positive whole maxVCpus; a type VAMS does not know warns. The
 *   ConfigBuilder mirrors the size refusal and the warning, and the shipped lists of all four config
 *   files pass.
 * - GovCloud and the EU Sovereign Cloud warn about the DINOv3 trade-control terms and default to G6 types.
 *
 * getConfig() reads config/config.json from disk, so the file is served from a mocked fs.readFileSync, as
 * configPartitionValidation.test.ts documents (and without jest.resetModules()).
 */

import * as fs from "fs";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";
import { makeDefaultConfig } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/defaults";
import { newTestApp } from "../support/testApp";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

const serveConfig = (configJson: unknown) => {
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (path: string, ...rest: unknown[]) => {
            if (typeof path === "string" && path.endsWith("config.json")) {
                return JSON.stringify(configJson);
            }
            return realReadFileSync(path, ...rest);
        }
    );
};

const base = (template: any, region: string) => {
    const config = JSON.parse(JSON.stringify(template));
    config.env.region = region;
    config.env.account = "123456789012";
    config.app.baseStackName = "vamstest";
    config.app.useGlobalVpc.enabled = true;
    if (config.app.useAlb?.enabled) {
        const partition = region.startsWith("us-gov") ? "aws-us-gov" : "aws";
        config.app.useAlb.domainHost = "vams.example.com";
        config.app.useAlb.certificateArn = `arn:${partition}:acm:${region}:123456789012:certificate/11111111-2222-3333-4444-555555555555`;
    }
    return config;
};

/** The template with FoundationFlow on and the Cosmos block left as the template ships it (off). */
const foundationFlowOn = (
    mutate?: (block: any, config: any) => void,
    template = commercialTemplate
) => {
    const config = base(template, template === govcloudTemplate ? "us-gov-west-1" : "us-east-1");
    const block = config.app.pipelines.useNvidiaFoundationFlow;
    block.enabled = true;
    block.acceptNvidiaNonCommercialLicense = true;
    block.huggingFaceTokenSecretArn = config.env.region.startsWith("us-gov")
        ? "arn:aws-us-gov:secretsmanager:us-gov-west-1:123456789012:secret:hf-token-AbCdEf"
        : "arn:aws:secretsmanager:us-east-1:123456789012:secret:hf-token-AbCdEf";
    mutate?.(block, config);
    serveConfig(config);
    return () => Config.getConfig(newTestApp());
};

const DEFAULT_BLOCK = {
    enabled: false,
    acceptNvidiaNonCommercialLicense: false,
    huggingFaceToken: "",
    huggingFaceTokenSecretArn: "",
    useCodeBuild: false,
    autoRegisterWithVAMS: true,
    autoTriggerOnFileExtensionsUpload: "",
    instanceTypes: ["g6.2xlarge", "g5.2xlarge", "g6e.xlarge"],
    maxVCpus: 32,
};

describe("NVIDIA FoundationFlow configuration", () => {
    let warnSpy: jest.SpyInstance;

    beforeEach(() => {
        warnSpy = jest.spyOn(console, "warn").mockImplementation(() => undefined);
    });

    afterEach(() => {
        warnSpy.mockRestore();
        (fs.readFileSync as unknown as jest.Mock).mockImplementation(realReadFileSync);
    });

    const warnings = () => warnSpy.mock.calls.map((call) => String(call[0]));

    it("ships off in the commercial template with the defaults getConfig() fills in", () => {
        expect((commercialTemplate as any).app.pipelines.useNvidiaFoundationFlow).toEqual(
            DEFAULT_BLOCK
        );
    });

    it("adds the block with the pipeline off to a config written before it existed", () => {
        const config = base(commercialTemplate, "us-east-1");
        delete config.app.pipelines.useNvidiaFoundationFlow;
        serveConfig(config);
        const resolved = Config.getConfig(newTestApp());
        expect(resolved.app.pipelines.useNvidiaFoundationFlow).toEqual(DEFAULT_BLOCK);
    });

    it("fills the keys a partial block leaves out", () => {
        const config = base(commercialTemplate, "us-east-1");
        config.app.pipelines.useNvidiaFoundationFlow = { enabled: false };
        serveConfig(config);
        const block = Config.getConfig(newTestApp()).app.pipelines.useNvidiaFoundationFlow;
        expect(block).toEqual(DEFAULT_BLOCK);
    });

    it("leaves the Cosmos block without any FoundationFlow key", () => {
        const config = base(commercialTemplate, "us-east-1");
        serveConfig(config);
        const cosmos = Config.getConfig(newTestApp()).app.pipelines.useNvidiaCosmos as any;
        expect(
            Object.keys(cosmos)
                .filter((k) => k.startsWith("models"))
                .sort()
        ).toEqual(["modelsPredict", "modelsReason", "modelsTransfer"]);
    });

    it("deploys with the Cosmos block entirely off", () => {
        const resolved = foundationFlowOn((_block, config) => {
            expect(config.app.pipelines.useNvidiaCosmos.enabled).toBe(false);
        })();
        expect(resolved.app.pipelines.useNvidiaFoundationFlow.enabled).toBe(true);
    });

    it("requires a VPC", () => {
        expect(
            foundationFlowOn((_block, config) => (config.app.useGlobalVpc.enabled = false))
        ).toThrow(/require a VPC: .*pipelines\.useNvidiaFoundationFlow/);
    });

    it.each([false, undefined, "true"])(
        "refuses the pipeline without the licence acknowledgement (%p)",
        (value) => {
            expect(
                foundationFlowOn((block) => (block.acceptNvidiaNonCommercialLicense = value))
            ).toThrow(
                /useNvidiaFoundationFlow\.acceptNvidiaNonCommercialLicense is not true.*non-commercial research or evaluation use only.*DINOv3 License/s
            );
        }
    );

    it.each([[[]], [[42]], [[""]], ["g6.2xlarge"]])("refuses instanceTypes %p", (instanceTypes) => {
        expect(foundationFlowOn((block) => (block.instanceTypes = instanceTypes))).toThrow(
            /useNvidiaFoundationFlow\.instanceTypes must be a non-empty list/
        );
    });

    it.each([
        ["g4dn.xlarge", /NVIDIA T4 \(Turing\)/],
        ["p3.2xlarge", /NVIDIA V100 \(Volta\)/],
        ["p3dn.24xlarge", /NVIDIA V100 \(Volta\)/],
    ])("refuses %s, a GPU FoundationFlow does not support", (type, message) => {
        expect(foundationFlowOn((block) => (block.instanceTypes = ["g6.2xlarge", type]))).toThrow(
            message
        );
    });

    it.each(["g6.xlarge", "g5.xlarge"])(
        "refuses %s, too small for the pair job's registered memory",
        (type) => {
            expect(
                foundationFlowOn((block) => (block.instanceTypes = ["g6.2xlarge", type]))
            ).toThrow(
                new RegExp(
                    `useNvidiaFoundationFlow\\.instanceTypes includes ${type.replace(
                        ".",
                        "\\."
                    )} \\(4 vCPUs, about 15860 MiB registered with Amazon ECS\\)\\. A FoundationFlow pair job asks for 4 vCPUs and 16384 MiB`
                )
            );
        }
    );

    it("accepts g6e.xlarge, the smallest type that holds the pair job", () => {
        expect(foundationFlowOn((block) => (block.instanceTypes = ["g6e.xlarge"]))).not.toThrow();
    });

    it("sizes the job definition from the constants the check reads", () => {
        expect(Config.FOUNDATIONFLOW_JOB_GPUS).toBe(1);
        expect(Config.FOUNDATIONFLOW_JOB_VCPUS).toBe(4);
        expect(Config.FOUNDATIONFLOW_JOB_MEMORY_MIB).toBe(16384);
        const construct = jest
            .requireActual("fs")
            .readFileSync(
                `${__dirname}/../../lib/nestedStacks/pipelines/genAi/nvidia/foundationflow/constructs/foundationFlow-construct.ts`,
                "utf-8"
            ) as string;
        expect(construct).toContain("vcpus: Config.FOUNDATIONFLOW_JOB_VCPUS");
        expect(construct).toContain("memory: Config.FOUNDATIONFLOW_JOB_MEMORY_MIB");
        expect(construct).toContain("String(Config.FOUNDATIONFLOW_JOB_GPUS)");
    });

    it.each([
        ["config.json", "aws"],
        ["config.template.commercial.json", "aws"],
        ["config.template.govcloud.json", "aws-us-gov"],
        ["config.template.eusovereign.json", "aws-eusc"],
    ])("passes the shipped instance types of %s", (file, partition) => {
        const shipped = JSON.parse(
            jest.requireActual("fs").readFileSync(`${__dirname}/../../config/${file}`, "utf-8")
        );
        const block = {
            ...shipped.app.pipelines.useNvidiaFoundationFlow,
            enabled: true,
            acceptNvidiaNonCommercialLicense: true,
        };
        expect(block.instanceTypes.length).toBeGreaterThan(0);
        expect(() => Config.validateFoundationFlowConfig(block, partition)).not.toThrow();
        expect(warnings().some((w) => /whose GPU count/.test(w))).toBe(false);
    });

    it("warns for a type whose GPU count VAMS cannot verify", () => {
        expect(foundationFlowOn((block) => (block.instanceTypes = ["g7.2xlarge"]))).not.toThrow();
        expect(warnings().some((w) => /g7\.2xlarge, whose GPU count/.test(w))).toBe(true);
    });

    it.each([0, -1, 1.5, "32"])("refuses maxVCpus %p", (value) => {
        expect(foundationFlowOn((block) => (block.maxVCpus = value))).toThrow(
            /useNvidiaFoundationFlow\.maxVCpus must be a positive whole number/
        );
    });

    it("checks nothing while the pipeline is off", () => {
        expect(
            foundationFlowOn((block) => {
                block.enabled = false;
                block.acceptNvidiaNonCommercialLicense = false;
                block.instanceTypes = [];
                block.huggingFaceTokenSecretArn = "";
            })
        ).not.toThrow();
    });

    it("requires its own Hugging Face token, whatever the Cosmos block holds", () => {
        expect(
            foundationFlowOn((block, config) => {
                block.huggingFaceTokenSecretArn = "";
                block.huggingFaceToken = "";
                config.app.pipelines.useNvidiaCosmos.huggingFaceTokenSecretArn =
                    "arn:aws:secretsmanager:us-east-1:123456789012:secret:hf-token-AbCdEf";
            })
        ).toThrow(/useNvidiaFoundationFlow requires a HuggingFace token/);
    });

    it("refuses both token sources, and warns for the literal", () => {
        expect(foundationFlowOn((block) => (block.huggingFaceToken = "hf_example"))).toThrow(
            /useNvidiaFoundationFlow sets both huggingFaceToken and huggingFaceTokenSecretArn/
        );
        expect(
            foundationFlowOn((block) => {
                block.huggingFaceTokenSecretArn = "";
                block.huggingFaceToken = "hf_example";
            })
        ).not.toThrow();
        expect(
            warnings().some((w) =>
                /useNvidiaFoundationFlow\.huggingFaceToken holds the HuggingFace token value/.test(
                    w
                )
            )
        ).toBe(true);
    });

    it("does not warn about the DINOv3 terms in the commercial partition", () => {
        foundationFlowOn()();
        expect(warnings().some((w) => /DINOv3 License bars/.test(w))).toBe(false);
    });

    it("warns about the DINOv3 trade-control terms in GovCloud and defaults to G6 there", () => {
        const config = base(govcloudTemplate, "us-gov-west-1");
        delete config.app.pipelines.useNvidiaFoundationFlow;
        serveConfig(config);
        expect(
            Config.getConfig(newTestApp()).app.pipelines.useNvidiaFoundationFlow.instanceTypes
        ).toEqual(["g6.2xlarge", "g6.4xlarge"]);

        foundationFlowOn(undefined, govcloudTemplate)();
        expect(
            warnings().some(
                (w) =>
                    /^Configuration Warning: useNvidiaFoundationFlow is enabled in the AWS GovCloud \(US\) partition/.test(
                        w
                    ) &&
                    /DINOv3 License bars use that is subject to the International Traffic in Arms Regulations/.test(
                        w
                    )
            )
        ).toBe(true);
    });

    it("keeps ConfigBuilder's copy of the unsupported families equal to config.ts", () => {
        const source = jest
            .requireActual("fs")
            .readFileSync(
                `${__dirname}/../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts`,
                "utf-8"
            ) as string;
        const block = /const FOUNDATIONFLOW_UNSUPPORTED_GPU_FAMILIES[^=]*= \{([^}]*)\}/.exec(
            source
        );
        expect(block).not.toBeNull();
        const parsed: Record<string, string> = {};
        for (const match of block![1].matchAll(/(\w+): "([^"]+)"/g)) parsed[match[1]] = match[2];
        expect(parsed).toEqual(Config.FOUNDATIONFLOW_UNSUPPORTED_GPU_FAMILIES);
    });

    it("keeps ConfigBuilder's copy of the pair job's size equal to config.ts", () => {
        const source = jest
            .requireActual("fs")
            .readFileSync(
                `${__dirname}/../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts`,
                "utf-8"
            ) as string;
        const value = (name: string) =>
            Number(new RegExp(`const ${name} = (\\d+);`).exec(source)?.[1]);
        expect(value("FOUNDATIONFLOW_JOB_GPUS")).toBe(Config.FOUNDATIONFLOW_JOB_GPUS);
        expect(value("FOUNDATIONFLOW_JOB_VCPUS")).toBe(Config.FOUNDATIONFLOW_JOB_VCPUS);
        expect(value("FOUNDATIONFLOW_JOB_MEMORY_MIB")).toBe(Config.FOUNDATIONFLOW_JOB_MEMORY_MIB);
    });

    describe("ConfigBuilder", () => {
        const builderConfig = (instanceTypes: string[]) => {
            const cfg: any = makeDefaultConfig("commercial");
            const block = cfg.app.pipelines.useNvidiaFoundationFlow;
            block.enabled = true;
            block.acceptNvidiaNonCommercialLicense = true;
            block.instanceTypes = instanceTypes;
            return cfg;
        };
        const ruleIds = (instanceTypes: string[]) =>
            evaluateRules(builderConfig(instanceTypes)).map((rule) => rule.id);

        it.each(["g6.xlarge", "g5.xlarge"])("refuses %s as getConfig() does", (type) => {
            const results = evaluateRules(builderConfig(["g6.2xlarge", type]));
            const size = results.find((rule) => rule.id === "foundationflow-instancetypes-size");
            expect(size?.severity).toBe("error");
            expect(size?.message).toContain(`includes ${type}, too small`);
        });

        it("accepts g6e.xlarge and the shipped list", () => {
            expect(ruleIds(["g6e.xlarge"])).not.toContain("foundationflow-instancetypes-size");
            expect(ruleIds(["g6.2xlarge", "g5.2xlarge", "g6e.xlarge"])).not.toContain(
                "foundationflow-instancetypes-size"
            );
        });

        it("warns for a type whose GPU count it cannot verify, as getConfig() does", () => {
            expect(ruleIds(["g7.2xlarge"])).toContain(
                "foundationflow-instancetypes-gpu-unverified"
            );
            expect(ruleIds(["g6.2xlarge"])).not.toContain(
                "foundationflow-instancetypes-gpu-unverified"
            );
        });
    });
});
