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

/** The console.warn messages `run` emits that name huggingFaceToken; console.warn is silenced meanwhile. */
const literalWarnings = (run: () => unknown): string[] => {
    const seen: string[] = [];
    const spy = jest.spyOn(console, "warn").mockImplementation((...args: unknown[]) => {
        seen.push(args.map(String).join(" "));
    });
    try {
        run();
    } finally {
        spy.mockRestore();
    }
    return seen.filter((message) =>
        /\.huggingFaceToken holds the HuggingFace token value/.test(message)
    );
};

describe.each(["useNvidiaCosmos", "useNvidiaCosmos3", "useNvidiaGr00t", "useImageTo3d"])(
    "%s literal token warning (the secret ARN is the recommended source)",
    (key) => {
        afterEach(() => (fs.readFileSync as unknown as jest.Mock).mockReset());

        test("the literal warns once, naming the pipeline and the ARN setting, and still synthesizes", () => {
            const warnings = literalWarnings(loadConfig(enable(key, "hf_x", "")));
            expect(warnings).toHaveLength(1);
            expect(warnings[0]).toContain(`Configuration Warning: ${key}.huggingFaceToken`);
            expect(warnings[0]).toContain(`${key}.huggingFaceTokenSecretArn`);
            expect(warnings[0]).toContain("lambda:GetFunction");
            // The warning never repeats the value.
            expect(warnings[0]).not.toContain("hf_x");
        });

        test("[control] the secret ARN alone does not warn", () => {
            expect(literalWarnings(loadConfig(enable(key, "", ARN)))).toEqual([]);
        });

        test("a disabled pipeline with a literal does not warn", () => {
            expect(
                literalWarnings(
                    loadConfig((c) => {
                        enable(key, "hf_x", "")(c);
                        c.app.pipelines[key].enabled = false;
                    })
                )
            ).toEqual([]);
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

    test("an enabled pipeline with the literal alone gets the warning getConfig() prints", () => {
        expect(fired(true, "hf_x", "")).toEqual([`${prefix}-hf-token-literal-warn`]);
        const rule = evaluateRules(
            (() => {
                const c: any = makeDefaultConfig("commercial");
                c.app.pipelines[key].enabled = true;
                c.app.pipelines[key].huggingFaceToken = "hf_x";
                return c;
            })()
        ).find((r: any) => r.id === `${prefix}-hf-token-literal-warn`) as any;
        expect(rule.severity).toBe("warning");
        expect(rule.message).toContain(`${key}.huggingFaceTokenSecretArn`);
    });
});
