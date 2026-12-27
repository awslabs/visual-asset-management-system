/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * NVIDIA FoundationFlow configuration (`app.pipelines.useNvidiaCosmos.modelsSceneFlow.foundationFlowV1`).
 *
 * - A config written before the model existed has no `modelsSceneFlow` group: getConfig() adds it with
 *   the model off, so the deployment is unchanged.
 * - The model alone satisfies the "at least one model" rule of the Cosmos block.
 * - Enabling it requires `acceptNvidiaNonCommercialLicense: true` (non-commercial NVIDIA License and the
 *   DINOv3 License), a non-empty list of instance type names, no Turing or Volta family, and a positive
 *   whole maxVCpus; a type VAMS does not know warns.
 * - GovCloud and the EU Sovereign Cloud warn about the DINOv3 trade-control terms and default to G6 types.
 *
 * getConfig() reads config/config.json from disk, so the file is served from a mocked fs.readFileSync, as
 * configPartitionValidation.test.ts documents (and without jest.resetModules()).
 */

import * as fs from "fs";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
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

/** The commercial template with only FoundationFlow on in the Cosmos block. */
const foundationFlowOnly = (
    mutate?: (model: any, config: any) => void,
    template = commercialTemplate
) => {
    const config = base(template, template === govcloudTemplate ? "us-gov-west-1" : "us-east-1");
    const cosmos = config.app.pipelines.useNvidiaCosmos;
    cosmos.enabled = true;
    cosmos.huggingFaceTokenSecretArn = config.env.region.startsWith("us-gov")
        ? "arn:aws-us-gov:secretsmanager:us-gov-west-1:123456789012:secret:hf-token-AbCdEf"
        : "arn:aws:secretsmanager:us-east-1:123456789012:secret:hf-token-AbCdEf";
    const model = cosmos.modelsSceneFlow.foundationFlowV1;
    model.enabled = true;
    model.acceptNvidiaNonCommercialLicense = true;
    mutate?.(model, config);
    serveConfig(config);
    return () => Config.getConfig(newTestApp());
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

    it("adds the group with the model off to a config written before it existed", () => {
        const config = base(commercialTemplate, "us-east-1");
        delete config.app.pipelines.useNvidiaCosmos.modelsSceneFlow;
        serveConfig(config);
        const resolved = Config.getConfig(newTestApp());
        expect(resolved.app.pipelines.useNvidiaCosmos.modelsSceneFlow).toEqual({
            foundationFlowV1: {
                enabled: false,
                acceptNvidiaNonCommercialLicense: false,
                autoRegisterWithVAMS: true,
                autoTriggerOnFileExtensionsUpload: "",
                instanceTypes: ["g6.2xlarge", "g5.2xlarge", "g6e.xlarge"],
                maxVCpus: 32,
            },
        });
    });

    it("fills the keys a partial group leaves out", () => {
        const config = base(commercialTemplate, "us-east-1");
        config.app.pipelines.useNvidiaCosmos.modelsSceneFlow = {
            foundationFlowV1: { enabled: false },
        };
        serveConfig(config);
        const model = Config.getConfig(newTestApp()).app.pipelines.useNvidiaCosmos.modelsSceneFlow!
            .foundationFlowV1;
        expect(model.instanceTypes).toEqual(["g6.2xlarge", "g5.2xlarge", "g6e.xlarge"]);
        expect(model.maxVCpus).toBe(32);
        expect(model.autoRegisterWithVAMS).toBe(true);
        expect(model.acceptNvidiaNonCommercialLicense).toBe(false);
    });

    it("accepts the block with FoundationFlow as its only model", () => {
        expect(foundationFlowOnly()).not.toThrow();
    });

    it("names modelsSceneFlow when no model of the block is enabled", () => {
        expect(foundationFlowOnly((model) => (model.enabled = false))).toThrow(
            /modelsPredict, modelsTransfer, modelsReason, or modelsSceneFlow/
        );
    });

    it.each([false, undefined, "true"])(
        "refuses the model without the licence acknowledgement (%p)",
        (value) => {
            expect(
                foundationFlowOnly((model) => (model.acceptNvidiaNonCommercialLicense = value))
            ).toThrow(/non-commercial research or evaluation use only.*DINOv3 License/s);
        }
    );

    it.each([[[]], [[42]], [[""]], ["g6.2xlarge"]])("refuses instanceTypes %p", (instanceTypes) => {
        expect(foundationFlowOnly((model) => (model.instanceTypes = instanceTypes))).toThrow(
            /instanceTypes must be a non-empty list/
        );
    });

    it.each([
        ["g4dn.xlarge", /NVIDIA T4 \(Turing\)/],
        ["p3.2xlarge", /NVIDIA V100 \(Volta\)/],
        ["p3dn.24xlarge", /NVIDIA V100 \(Volta\)/],
    ])("refuses %s, a GPU FoundationFlow does not support", (type, message) => {
        expect(foundationFlowOnly((model) => (model.instanceTypes = ["g6.2xlarge", type]))).toThrow(
            message
        );
    });

    it("warns for a type whose GPU count VAMS cannot verify", () => {
        expect(foundationFlowOnly((model) => (model.instanceTypes = ["g7.2xlarge"]))).not.toThrow();
        expect(warnings().some((w) => /g7\.2xlarge, whose GPU count/.test(w))).toBe(true);
    });

    it.each([0, -1, 1.5, "32"])("refuses maxVCpus %p", (value) => {
        expect(foundationFlowOnly((model) => (model.maxVCpus = value))).toThrow(
            /maxVCpus must be a positive whole number/
        );
    });

    it("checks nothing while the block is off, whatever the model flag says", () => {
        expect(
            foundationFlowOnly((model, config) => {
                config.app.pipelines.useNvidiaCosmos.enabled = false;
                model.acceptNvidiaNonCommercialLicense = false;
                model.instanceTypes = [];
            })
        ).not.toThrow();
    });

    it("still requires the block's Hugging Face token", () => {
        expect(
            foundationFlowOnly((_model, config) => {
                config.app.pipelines.useNvidiaCosmos.huggingFaceTokenSecretArn = "";
                config.app.pipelines.useNvidiaCosmos.huggingFaceToken = "";
            })
        ).toThrow(/useNvidiaCosmos/);
    });

    it("does not warn about the DINOv3 terms in the commercial partition", () => {
        foundationFlowOnly()();
        expect(warnings().some((w) => /DINOv3 License bars/.test(w))).toBe(false);
    });

    it("warns about the DINOv3 trade-control terms in GovCloud and defaults to G6 there", () => {
        const config = base(govcloudTemplate, "us-gov-west-1");
        delete config.app.pipelines.useNvidiaCosmos.modelsSceneFlow;
        serveConfig(config);
        expect(
            Config.getConfig(newTestApp()).app.pipelines.useNvidiaCosmos.modelsSceneFlow!
                .foundationFlowV1.instanceTypes
        ).toEqual(["g6.2xlarge", "g6.4xlarge"]);

        foundationFlowOnly(undefined, govcloudTemplate)();
        expect(
            warnings().some(
                (w) =>
                    /AWS GovCloud \(US\) partition/.test(w) &&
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
});
