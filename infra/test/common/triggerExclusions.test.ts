/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Deploy-time trigger exclusion lanes (common/triggerExclusions.ts): merge, validation and resolution,
 * with made-up ids. The shipped core, add-on and custom lanes are checked for shape, and the core lane
 * for naming no capability.
 */

import * as fs from "fs";
import * as path from "path";
import commercialTemplate from "../../config/config.template.commercial.json";
import { ADDON_TRIGGER_EXCLUSIONS } from "../../common/addonTriggerExclusions";
import { CUSTOM_TRIGGER_EXCLUSIONS } from "../../common/customTriggerExclusions";
import {
    CORE_TRIGGER_EXCLUSIONS,
    MAX_TRIGGER_EXCLUDE_CAPABILITIES,
    TriggerExclusionEntry,
    featureSwitchIsOn,
    mergeTriggerExclusionLanes,
    resolveTriggerExclusionOverrides,
    validateTriggerExclusionEntry,
} from "../../common/triggerExclusions";

const entry = (over: Partial<TriggerExclusionEntry> = {}): TriggerExclusionEntry => ({
    featureSwitch: "app.addons.useExample.enabled",
    workflowIds: ["system-wf-a"],
    capabilityIds: ["testCapA"],
    ...over,
});
const config = (on: boolean) => ({ app: { addons: { useExample: { enabled: on } } } });

describe("shipped lanes", () => {
    test("every shipped lane merges and every entry names a real feature switch", () => {
        const merged = mergeTriggerExclusionLanes([
            { lane: "core", entries: CORE_TRIGGER_EXCLUSIONS },
            { lane: "add-on", entries: ADDON_TRIGGER_EXCLUSIONS },
            { lane: "custom", entries: CUSTOM_TRIGGER_EXCLUSIONS },
        ]);
        for (const e of merged) {
            let node: any = commercialTemplate;
            for (const part of e.featureSwitch.split(".")) node = node?.[part];
            expect(typeof node).toBe("boolean");
        }
    });

    test("the core lane ships empty and the core files name no capability", () => {
        expect(CORE_TRIGGER_EXCLUSIONS).toEqual([]);
        const source = fs.readFileSync(
            path.join(__dirname, "../../common/triggerExclusions.ts"),
            "utf8"
        );
        expect(source).not.toMatch(/exampleCapability/);
    });

    test("with no entry nothing is resolved, so no registration changes", () => {
        expect(resolveTriggerExclusionOverrides(config(true), [])).toEqual({});
    });
});

describe("validation", () => {
    test.each([
        ["a switch that is not a dotted path", { featureSwitch: "enabled" }],
        ["no workflow", { workflowIds: [] }],
        ["a bad workflow id", { workflowIds: ["bad id"] }],
        ["a repeated workflow id", { workflowIds: ["a1", "a1"] }],
        ["no capability", { capabilityIds: [] }],
        ["a bad capability id", { capabilityIds: ["Bad-Cap"] }],
        ["a repeated capability id", { capabilityIds: ["testCapA", "testCapA"] }],
    ])("refuses %s", (_name, over) => {
        expect(() => validateTriggerExclusionEntry("add-on", entry(over))).toThrow(/add-on lane/);
    });

    test("accepts a well-formed entry", () => {
        expect(() => validateTriggerExclusionEntry("core", entry())).not.toThrow();
    });
});

describe("resolution", () => {
    test("a switch that is on asserts the ids, off asserts an empty list so the exclusion is removed", () => {
        expect(resolveTriggerExclusionOverrides(config(true), [entry()])).toEqual({
            "system-wf-a": ["testCapA"],
        });
        expect(resolveTriggerExclusionOverrides(config(false), [entry()])).toEqual({
            "system-wf-a": [],
        });
    });

    test("a switch path that does not resolve counts as off", () => {
        expect(resolveTriggerExclusionOverrides({}, [entry()])).toEqual({ "system-wf-a": [] });
        expect(
            featureSwitchIsOn({ app: { addons: { useExample: "true" } } }, entry().featureSwitch)
        ).toBe(false);
    });

    test("entries of different lanes union their ids for one workflow", () => {
        const entries = [
            entry(),
            entry({
                capabilityIds: ["testCapB", "testCapA"],
                workflowIds: ["system-wf-a", "system-wf-b"],
            }),
        ];
        expect(resolveTriggerExclusionOverrides(config(true), entries)).toEqual({
            "system-wf-a": ["testCapA", "testCapB"],
            "system-wf-b": ["testCapB", "testCapA"],
        });
    });

    test("an entry whose switch is off does not remove another entry's ids that are on", () => {
        const entries = [
            entry(),
            entry({ featureSwitch: "app.addons.useOther.enabled", capabilityIds: ["testCapB"] }),
        ];
        expect(resolveTriggerExclusionOverrides(config(true), entries)).toEqual({
            "system-wf-a": ["testCapA"],
        });
    });

    test("a workflow over the per-trigger limit is refused at synth", () => {
        const many = Array.from(
            { length: MAX_TRIGGER_EXCLUDE_CAPABILITIES + 1 },
            (_, i) => `testCap${String.fromCharCode(97 + i)}`
        );
        expect(() =>
            resolveTriggerExclusionOverrides(config(true), [entry({ capabilityIds: many })])
        ).toThrow(/limit is 16/);
    });
});
