/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The `dataCatalogued` capability entry in the add-on lane: its switch, its availability over the three
 * shipped templates with the add-on on and off, and the variable the five Lambdas that add or list
 * capabilities receive.
 */

import { ADDON_APP_FEATURES } from "../../../common/addonAppFeatures";
import { ADDON_ASSET_CAPABILITIES } from "../../../common/addonAssetCapabilities";
import { SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID } from "../../../common/addonSystemPipelines";
import { ASSET_CAPABILITIES } from "../../../common/assetCapabilities";
import {
    VAMS_AVAILABLE_ASSET_CAPABILITIES_ENV,
    availableAssetCapabilities,
} from "../../../lib/helper/assetCapabilityAvailability";
import {
    ALL_TEMPLATES,
    SynthResult,
    buildTemplateConfig,
    handlerOf,
    synthTemplate,
} from "../../support/templateSynth";
import {
    assetDataCatalogSynth,
    disableAssetDataCatalog,
    enableAssetDataCatalog,
} from "./support/assetDataCatalogSynth";

const CAPABILITY_ID = "dataCatalogued";

const FIVE_HANDLERS = [
    "createAsset.lambda_handler",
    "assetService.lambda_handler",
    "configService.lambda_handler",
    "createDatabase.lambda_handler",
    "databaseService.lambda_handler",
];

const envOf = (s: SynthResult, suffix: string): string => {
    const found = s.ofType("AWS::Lambda::Function").filter((r) => handlerOf(r).endsWith(suffix));
    expect(found).toHaveLength(1);
    return SynthResult.flatten(
        found[0].properties.Environment?.Variables?.[VAMS_AVAILABLE_ASSET_CAPABILITIES_ENV]
    );
};

/** Feature names written by the feature-switch custom resources, read out of their Create payloads. */
const publishedFeatures = (s: SynthResult): string[] =>
    s
        .ofType("Custom::AWS")
        .map((r) => SynthResult.flatten(r.properties.Create))
        .flatMap((create) => {
            const match = /"featureName":\{"S":"([A-Z0-9_]+)"\}/.exec(create);
            return match ? [match[1]] : [];
        });

const pairs = ALL_TEMPLATES.flatMap((name) => [
    [name, "on"],
    [name, "off"],
]) as [(typeof ALL_TEMPLATES)[number], "on" | "off"][];

const synth = (name: (typeof ALL_TEMPLATES)[number], state: "on" | "off"): SynthResult =>
    state === "on"
        ? assetDataCatalogSynth(name)
        : synthTemplate(name, {
              mutate: disableAssetDataCatalog,
              mutateKey: "assetDataCatalogOff",
          });

describe("the dataCatalogued capability entry", () => {
    test("the add-on lane holds dataCatalogued with the add-on enum value", () => {
        const entries = ADDON_ASSET_CAPABILITIES.filter((e) => e.id === CAPABILITY_ID);
        expect(entries).toHaveLength(1);
        expect(ADDON_ASSET_CAPABILITIES).toHaveLength(1);
        const [entry] = entries;
        expect(entry.requiredFeature).toBe(ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ADDON);
        expect(entry.coreAvailability).toBe(false);
        expect(entry.systemWorkflowIds).toEqual([SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID]);
        expect(entry.eligibility).toEqual({
            sameRegionBucketOnly: true,
            versionedBucketOnly: true,
            derivedRootOnly: false,
        });
        expect(entry.allowedOnNewDatabases).toBe(false);
        expect(ASSET_CAPABILITIES.map((e) => e.id)).toContain(CAPABILITY_ID);
    });

    test("availability follows the add-on key", () => {
        const on = buildTemplateConfig("commercial", enableAssetDataCatalog);
        const off = buildTemplateConfig("commercial", disableAssetDataCatalog);
        expect(availableAssetCapabilities(on)).toEqual([CAPABILITY_ID]);
        expect(availableAssetCapabilities(off)).toEqual([]);
    });

    test.each(pairs)(
        "availability matches the published feature switches on %s with the add-on %s",
        (name, state) => {
            const s = synth(name, state);
            const features = publishedFeatures(s);
            // Anti-vacuous: the feature rows were found at all.
            expect(features.length).toBeGreaterThan(0);
            const cfg = buildTemplateConfig(
                name,
                state === "on" ? enableAssetDataCatalog : disableAssetDataCatalog
            );
            const gated = ASSET_CAPABILITIES.filter((entry) => entry.requiredFeature !== null);
            expect(gated.length).toBeGreaterThan(0);
            for (const entry of gated) {
                expect(entry.isAvailable?.(cfg) ?? true).toBe(
                    features.includes(entry.requiredFeature as string)
                );
            }
            expect(features.includes(ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ADDON)).toBe(
                state === "on"
            );
        }
    );

    test.each(pairs)(
        "the five Lambdas receive the available ids on %s with the add-on %s",
        (name, state) => {
            const s = synth(name, state);
            for (const suffix of FIVE_HANDLERS) {
                expect(envOf(s, suffix)).toBe(state === "on" ? CAPABILITY_ID : "");
            }
        }
    );
});
