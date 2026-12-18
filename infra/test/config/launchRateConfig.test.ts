/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `launchRate` in the 3D preview, media preview and GenAI metadata pipeline blocks: the limits of the
 * shipped workflows those blocks register. Absent means unlimited (0), a value must be a whole number from
 * 0 to 100000, and the ConfigBuilder mirrors the rule.
 */

import * as fs from "fs";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";
import { newTestApp } from "../support/testApp";
import { RULES } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

const BLOCKS = ["usePreview3dThumbnail", "useMediaPreviews", "useSystemGenAiMetadata"] as const;
const UNLIMITED = { perAssetPerMinute: 0, perWorkflowPerMinute: 0 };

function config(mutate: (c: any) => void = () => undefined): any {
    const c = JSON.parse(JSON.stringify(commercialTemplate));
    c.env.region = "us-east-1";
    c.env.account = "123456789012";
    c.app.baseStackName = "vamstest";
    c.app.useGlobalVpc.enabled = true;
    mutate(c);
    return c;
}

function resolve(c: any): Config.Config {
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (p: string, ...rest: unknown[]) => {
            if (typeof p === "string" && p.endsWith("config.json")) return JSON.stringify(c);
            return realReadFileSync(p, ...rest);
        }
    );
    return Config.getConfig(newTestApp());
}

afterEach(() => {
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(realReadFileSync);
});

describe("launchRate defaults", () => {
    test.each(BLOCKS)("%s ships unlimited in every template", (block) => {
        for (const template of [commercialTemplate, govcloudTemplate, eusovereignTemplate]) {
            expect((template as any).app.pipelines[block].launchRate).toEqual(UNLIMITED);
        }
    });

    test.each(BLOCKS)("%s without the key resolves to unlimited", (block) => {
        const c = config((cfg) => delete cfg.app.pipelines[block].launchRate);
        expect((resolve(c).app.pipelines as any)[block].launchRate).toEqual(UNLIMITED);
    });

    test.each(BLOCKS)("%s with one field set fills the other with 0", (block) => {
        const c = config((cfg) => {
            cfg.app.pipelines[block].launchRate = { perAssetPerMinute: 12 };
        });
        expect((resolve(c).app.pipelines as any)[block].launchRate).toEqual({
            perAssetPerMinute: 12,
            perWorkflowPerMinute: 0,
        });
    });

    test.each(BLOCKS)("%s keeps both limits as set", (block) => {
        const c = config((cfg) => {
            cfg.app.pipelines[block].launchRate = {
                perAssetPerMinute: 5,
                perWorkflowPerMinute: 90,
            };
        });
        expect((resolve(c).app.pipelines as any)[block].launchRate).toEqual({
            perAssetPerMinute: 5,
            perWorkflowPerMinute: 90,
        });
    });
});

describe("launchRate validation", () => {
    const BAD: Array<[string, unknown]> = [
        ["negative", -1],
        ["fractional", 2.5],
        ["above the maximum", 100001],
        ["a string", "5"],
        ["a boolean", true],
    ];

    test.each(BLOCKS)("%s refuses a value that is not a whole number from 0 to 100000", (block) => {
        for (const [, bad] of BAD) {
            const c = config((cfg) => {
                cfg.app.pipelines[block].launchRate = { perAssetPerMinute: bad };
            });
            expect(() => resolve(c)).toThrow(
                /launchRate\.perAssetPerMinute must be a whole number/
            );
        }
    });

    test.each(BLOCKS)("%s refuses an unknown key and a non-object", (block) => {
        expect(() =>
            resolve(
                config((cfg) => {
                    cfg.app.pipelines[block].launchRate = { perMinute: 3 };
                })
            )
        ).toThrow(/is not a launch limit/);
        expect(() =>
            resolve(
                config((cfg) => {
                    cfg.app.pipelines[block].launchRate = [1];
                })
            )
        ).toThrow(/must be an object/);
    });

    test("the ConfigBuilder flags the same values", () => {
        const violations = (c: any) =>
            RULES.filter((r) => r.id.startsWith("launch-rate-") && r.appliesWhen(c)).map(
                (r) => r.id
            );
        expect(violations(config())).toEqual([]);
        expect(
            violations(
                config((cfg) => {
                    cfg.app.pipelines.useMediaPreviews.launchRate = { perAssetPerMinute: -4 };
                    cfg.app.pipelines.useSystemGenAiMetadata.launchRate = {
                        perWorkflowPerMinute: 1.5,
                    };
                })
            ).sort()
        ).toEqual([
            "launch-rate-useMediaPreviews-perAssetPerMinute",
            "launch-rate-useSystemGenAiMetadata-perWorkflowPerMinute",
        ]);
        expect(
            violations(
                config((cfg) => {
                    cfg.app.pipelines.usePreview3dThumbnail.launchRate = {
                        perAssetPerMinute: 100000,
                        perWorkflowPerMinute: 0,
                    };
                })
            )
        ).toEqual([]);
    });
});
