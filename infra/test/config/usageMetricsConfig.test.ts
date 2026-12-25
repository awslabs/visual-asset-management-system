/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `app.usageMetrics` (#3103): an absent block or key takes its default, `enabled` is a JSON boolean,
 * each limit is an integer inside its bounds, and an unknown key is refused. Every shipped config
 * file carries the defaults, and the ConfigBuilder mirrors the rules.
 */

import * as Config from "../../config/config";
import configJson from "../../config/config.json";
import commercialTemplate from "../../config/config.template.commercial.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";
import { makeDefaultConfig } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/defaults";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";
import registry from "../../common/usageMetricsRegistry.json";
import { USAGE_METRICS, usageMetricAttributeNames } from "../../common/usageMetricsRegistry";

const withBlock = (block: unknown, omit = false): any => {
    const app: any = {};
    if (!omit) app.usageMetrics = block;
    return { app };
};

describe("resolveUsageMetricsConfig", () => {
    test.each([
        ["absent", withBlock(undefined, true)],
        ["null", withBlock(null)],
    ])("takes every default when the block is %s", (_l, config) => {
        Config.resolveUsageMetricsConfig(config);
        expect(config.app.usageMetrics).toEqual(Config.USAGE_METRICS_DEFAULTS);
    });

    test("fills absent keys and keeps set ones", () => {
        const config = withBlock({ enabled: false, maxFavoritesPerUser: 10 });
        Config.resolveUsageMetricsConfig(config);
        expect(config.app.usageMetrics).toEqual({
            ...Config.USAGE_METRICS_DEFAULTS,
            enabled: false,
            maxFavoritesPerUser: 10,
        });
    });

    test.each(["true", 1, [], {}])("refuses a non-boolean enabled %p", (value) => {
        expect(() => Config.resolveUsageMetricsConfig(withBlock({ enabled: value }))).toThrow(
            /app\.usageMetrics\.enabled must be true or false/
        );
    });

    test.each([
        ["viewerDedupeWindowSeconds", 59],
        ["viewerDedupeWindowSeconds", 3601],
        ["maxViewerFileRowsPerWindow", -1],
        ["maxFavoritesPerUser", 0],
        ["maxFavoritesPerUser", 20001],
        ["maxFileRowsPerAction", 5001],
        ["maxFileRowsPerAction", 1.5],
        ["maxFileRowsPerAction", "10"],
    ])("refuses %s = %p", (key, value) => {
        expect(() => Config.resolveUsageMetricsConfig(withBlock({ [key]: value }))).toThrow(
            new RegExp(`app\\.usageMetrics\\.${key} must be an integer`)
        );
    });

    test("accepts the bounds themselves", () => {
        for (const [key, { min, max }] of Object.entries(Config.USAGE_METRICS_BOUNDS)) {
            for (const value of [min, max]) {
                expect(() =>
                    Config.resolveUsageMetricsConfig(withBlock({ [key]: value }))
                ).not.toThrow();
            }
        }
    });

    test("refuses an unknown key and a non-object block", () => {
        expect(() => Config.resolveUsageMetricsConfig(withBlock({ enable: true }))).toThrow(
            /app\.usageMetrics\.enable is not a known setting/
        );
        expect(() => Config.resolveUsageMetricsConfig(withBlock(true))).toThrow(
            /must be an object/
        );
    });
});

describe("shipped configuration", () => {
    test.each([
        ["config.json", configJson],
        ["commercial", commercialTemplate],
        ["govcloud", govcloudTemplate],
        ["eusovereign", eusovereignTemplate],
    ])("%s carries the defaults", (_name, file) => {
        expect((file as any).app.usageMetrics).toEqual(Config.USAGE_METRICS_DEFAULTS);
    });

    test("the ConfigBuilder presets carry the defaults and the rules refuse bad values", () => {
        const preset: any = makeDefaultConfig("commercial");
        expect(preset.app.usageMetrics).toEqual(Config.USAGE_METRICS_DEFAULTS);
        preset.app.usageMetrics.enabled = "yes";
        preset.app.usageMetrics.maxFavoritesPerUser = 0;
        preset.app.usageMetrics.enable = true;
        const ids = evaluateRules(preset).map((r: any) => r.id);
        expect(ids).toEqual(
            expect.arrayContaining([
                "usage-metrics-enabled-boolean",
                "usage-metrics-maxFavoritesPerUser-in-range",
                "usage-metrics-known-keys",
            ])
        );
    });
});

describe("usage metric registry (CDK side)", () => {
    test("lists the five metrics, and queued ones are the four with events", () => {
        expect(USAGE_METRICS.map((m) => m.id)).toEqual(["dl", "dlViewer", "ul", "wf", "fav"]);
        expect(USAGE_METRICS.filter((m) => m.producer === "queue").map((m) => m.id)).toEqual([
            "dl",
            "dlViewer",
            "ul",
            "wf",
        ]);
    });

    test("attribute names follow the generic scheme and are unique", () => {
        const names = usageMetricAttributeNames();
        expect(new Set(names).size).toBe(names.length);
        for (const metric of USAGE_METRICS) {
            const cap = metric.id[0].toUpperCase() + metric.id.slice(1);
            expect(metric.countAttribute).toBe(`${metric.id}Count`);
            if (metric.lastAtAttribute) expect(metric.lastAtAttribute).toBe(`last${cap}At`);
            if (metric.lastByAttribute) expect(metric.lastByAttribute).toBe(`last${cap}By`);
        }
        expect(registry.version).toBe(1);
    });
});
