/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * getConfig() and the HuggingFace token of the GPU pipelines: the literal `huggingFaceToken` or an
 * existing Secrets Manager secret in `huggingFaceTokenSecretArn`, exactly one of them when a token is
 * needed. Image to 3D needs none when only the Blender agent model is enabled.
 */

import * as fs from "fs";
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

const ARN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:team/hf-token-AbC123";

const loadConfig = (mutate: (c: any) => void) => {
    const config = JSON.parse(JSON.stringify(commercialTemplate));
    config.env.region = "us-east-1";
    config.env.account = "123456789012";
    config.app.baseStackName = "vamstest";
    config.app.adminUserId = "tester";
    config.app.adminEmailAddress = "tester@example.com";
    config.app.useGlobalVpc.enabled = true;
    mutate(config);
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (path: string, ...rest: unknown[]) =>
            typeof path === "string" && path.endsWith("config.json")
                ? JSON.stringify(config)
                : realReadFileSync(path, ...rest)
    );
    return () => Config.getConfig(newTestApp());
};

const enable = (key: string, token: string, arn: string) => (c: any) => {
    const p = c.app.pipelines[key];
    p.enabled = true;
    p.huggingFaceToken = token;
    p.huggingFaceTokenSecretArn = arn;
    if ("useCodeBuild" in p) p.useCodeBuild = true;
    if (key === "useNvidiaCosmos") p.modelsPredict.text2world2B_v2.enabled = true;
    if (key === "useNvidiaCosmos3") p.modelsOmni.nano16B.enabled = true;
    if (key === "useNvidiaGr00t") p.modelsFinetune.gr00tN1_5_3B.enabled = true;
};

describe.each(["useNvidiaCosmos", "useNvidiaCosmos3", "useNvidiaGr00t", "useImageTo3d"])(
    "%s token source",
    (key) => {
        afterEach(() => (fs.readFileSync as unknown as jest.Mock).mockReset());

        test("accepts the literal", () => {
            expect(loadConfig(enable(key, "hf_x", ""))).not.toThrow();
        });

        test("accepts the secret ARN alone", () => {
            expect(loadConfig(enable(key, "", ARN))).not.toThrow();
        });

        test("refuses both", () => {
            expect(loadConfig(enable(key, "hf_x", ARN))).toThrow(
                new RegExp(`${key} sets both huggingFaceToken and huggingFaceTokenSecretArn`)
            );
        });

        test("refuses neither", () => {
            expect(loadConfig(enable(key, "", ""))).toThrow(
                new RegExp(`${key} requires a HuggingFace token`)
            );
        });

        test("refuses an ARN that is not a complete secret ARN", () => {
            expect(loadConfig(enable(key, "", "not-an-arn"))).toThrow(/complete ARN/);
        });
    }
);

describe("Image to 3D with only the Blender agent", () => {
    afterEach(() => (fs.readFileSync as unknown as jest.Mock).mockReset());

    const blenderOnly = (c: any) => {
        enable("useImageTo3d", "", "")(c);
        const models = c.app.pipelines.useImageTo3d.models;
        for (const m of Object.keys(models)) models[m].enabled = m === "blenderagent";
    };

    test("needs no token", () => {
        expect(loadConfig(blenderOnly)).not.toThrow();
    });

    test("needs a token once another model is enabled", () => {
        expect(
            loadConfig((c) => {
                blenderOnly(c);
                c.app.pipelines.useImageTo3d.models.triposr.enabled = true;
            })
        ).toThrow(/useImageTo3d requires a HuggingFace token/);
    });
});

describe.each([
    ["cosmos", "useNvidiaCosmos"],
    ["gr00t", "useNvidiaGr00t"],
    ["cosmos3", "useNvidiaCosmos3"],
    ["imageto3d", "useImageTo3d"],
])("ConfigBuilder %s token rules follow getConfig()", (prefix, key) => {
    const fired = (enabled: boolean, token: string, arn: string): string[] => {
        const c: any = makeDefaultConfig("commercial");
        c.app.pipelines[key].enabled = enabled;
        c.app.pipelines[key].huggingFaceToken = token;
        c.app.pipelines[key].huggingFaceTokenSecretArn = arn;
        return evaluateRules(c)
            .map((rule: any) => String(rule.id))
            .filter((id) => id.startsWith(`${prefix}-hf-token`));
    };

    test("a disabled pipeline raises no token rule, as getConfig() checks only enabled ones", () => {
        expect(fired(false, "hf_x", ARN)).toEqual([]);
        expect(fired(false, "", "not-an-arn")).toEqual([]);
    });

    test("[control] an enabled pipeline with both, or with a malformed ARN, is refused", () => {
        expect(fired(true, "hf_x", ARN)).toEqual([`${prefix}-hf-token-source-both`]);
        expect(fired(true, "", "not-an-arn")).toEqual([`${prefix}-hf-token-secret-arn-shape`]);
        expect(fired(true, "", ARN)).toEqual([]);
    });
});
