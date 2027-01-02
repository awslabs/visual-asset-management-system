/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset capability registry lanes: merge order and every merge rule, with synthetic probe entries only.
 * Core names no real capability, so these tests prove the mechanism rather than a capability.
 */

import {
    ASSET_CAPABILITIES,
    ASSET_CAPABILITY_ELIGIBILITY_RULES,
    AssetCapabilityLaneEntry,
    CORE_ASSET_CAPABILITIES,
    MAX_ASSET_CAPABILITIES,
    mergeAssetCapabilityLanes,
} from "../../common/assetCapabilities";
import { ADDON_ASSET_CAPABILITIES } from "../../common/addonAssetCapabilities";
import { CUSTOM_ASSET_CAPABILITIES } from "../../common/customAssetCapabilities";
import { ADDON_APP_FEATURES } from "../../common/addonAppFeatures";
import { VAMS_APP_FEATURES } from "../../common/vamsAppFeatures";
import { CUSTOM_APP_FEATURES } from "../../common/customAppFeatures";

const CORE_SRC = "infra/common/assetCapabilities.ts";
const ADDON_SRC = "infra/common/addonAssetCapabilities.ts";
const CUSTOM_SRC = "infra/common/customAssetCapabilities.ts";

const probe = (
    id: string,
    overrides: Partial<AssetCapabilityLaneEntry> = {}
): AssetCapabilityLaneEntry => ({
    id,
    kind: "optIn",
    requiredFeature: null,
    coreAvailability: true,
    governingRoute: null,
    eligibility: {
        sameRegionBucketOnly: false,
        versionedBucketOnly: false,
        derivedRootOnly: false,
    },
    label: "x",
    description: "x",
    filesConsidered: ["x"],
    produces: ["x"],
    systemWorkflowIds: ["x"],
    removalEffect: "x",
    retired: false,
    allowedOnNewDatabases: false,
    ...overrides,
});

const resolvers = (...names: string[]): Record<string, () => boolean> =>
    Object.fromEntries(names.map((name) => [name, () => true]));

const lane = (
    source: string,
    entries: AssetCapabilityLaneEntry[],
    features: string[] = [],
    featureResolvers: Record<string, () => boolean> = resolvers(...features)
) => ({
    source,
    entries,
    features,
    featureResolvers,
});

describe("asset capability registry lanes", () => {
    test("the core and custom lanes ship empty, so the registry is the add-on lane", () => {
        expect(CORE_ASSET_CAPABILITIES).toEqual([]);
        expect(CUSTOM_ASSET_CAPABILITIES).toEqual([]);
        // Anti-vacuous: the add-on lane holds its entries and the merge keeps them in order.
        expect(ADDON_ASSET_CAPABILITIES.length).toBeGreaterThan(0);
        expect(ASSET_CAPABILITIES).toEqual(ADDON_ASSET_CAPABILITIES);
    });

    test("the eligibility rule table matches the backend's three rules", () => {
        expect([...ASSET_CAPABILITY_ELIGIBILITY_RULES].sort()).toEqual([
            "derivedRootOnly",
            "sameRegionBucketOnly",
            "versionedBucketOnly",
        ]);
    });

    test("probe entries merge in core, add-on, custom order", () => {
        const merged = mergeAssetCapabilityLanes([
            lane(CORE_SRC, [probe("coreProbe")]),
            lane(ADDON_SRC, [probe("addonProbe")]),
            lane(CUSTOM_SRC, [probe("customProbe")]),
        ]);
        expect(merged.map((e) => e.id)).toEqual(["coreProbe", "addonProbe", "customProbe"]);
    });

    const broken: Array<[string, AssetCapabilityLaneEntry]> = [
        ["id pattern", probe("Ab")],
        ["id starts upper", probe("Probe1")],
        ["kind", probe("probeTwo", { kind: "optional" as any })],
        ["retired not a boolean", probe("probeTwo", { retired: "no" as any })],
        [
            "eligibility member not a boolean",
            probe("probeTwo", {
                eligibility: {
                    sameRegionBucketOnly: 1,
                    versionedBucketOnly: false,
                    derivedRootOnly: false,
                } as any,
            }),
        ],
        [
            "eligibility member missing",
            probe("probeTwo", {
                eligibility: { sameRegionBucketOnly: false, versionedBucketOnly: false } as any,
            }),
        ],
        ["requiredFeature empty", probe("probeTwo", { requiredFeature: "" })],
        ["no feature and no core availability", probe("probeTwo", { coreAvailability: false })],
        [
            "feature and core availability",
            probe("probeTwo", { requiredFeature: "SOME_FEATURE", coreAvailability: true }),
        ],
        ["core availability not a boolean", probe("probeTwo", { coreAvailability: "yes" as any })],
        [
            "route method",
            probe("probeTwo", {
                governingRoute: { method: "PATCH" as any, pathTemplate: "/x" },
            }),
        ],
        [
            "route template without slash",
            probe("probeTwo", {
                governingRoute: { method: "POST", pathTemplate: "x/{assetId}" },
            }),
        ],
        [
            "route placeholder",
            probe("probeTwo", {
                governingRoute: { method: "POST", pathTemplate: "/q/{queryId}" },
            }),
        ],
        ["label empty", probe("probeTwo", { label: "" })],
        ["filesConsidered empty string", probe("probeTwo", { filesConsidered: [""] })],
        ["removalEffect empty", probe("probeTwo", { removalEffect: "" })],
        [
            "allowedOnNewDatabases not a boolean",
            probe("probeTwo", { allowedOnNewDatabases: "yes" as any }),
        ],
        ["isAvailable not a function", probe("probeTwo", { isAvailable: "yes" as any })],
    ];

    test.each(broken)("rule violation names the lane file and the entry: %s", (_name, entry) => {
        expect(() => mergeAssetCapabilityLanes([lane(ADDON_SRC, [entry])])).toThrow(
            new RegExp(`^${ADDON_SRC.replace(/\./g, "\\.")}: entry '`)
        );
    });

    test("a case-insensitive duplicate across lanes is refused", () => {
        expect(() =>
            mergeAssetCapabilityLanes([
                lane(CORE_SRC, [probe("probeOne")]),
                lane(ADDON_SRC, [probe("probeone")]),
            ])
        ).toThrow(/^infra\/common\/addonAssetCapabilities\.ts: entry 'probeone'/);
    });

    test("an unknown key is refused", () => {
        expect(() =>
            mergeAssetCapabilityLanes([
                lane(ADDON_SRC, [{ ...probe("probeOne"), extra: 1 } as any]),
            ])
        ).toThrow(/entry 'probeOne'/);
    });

    test("requiredFeature must be a value of the lane's own enum", () => {
        const addonFeature = ADDON_APP_FEATURES.PHYSNA_ADDON;
        const coreFeature = VAMS_APP_FEATURES.GOVCLOUD;
        const entry = (feature: string) =>
            probe("probeFeature", { requiredFeature: feature, coreAvailability: false });
        // A core value in the add-on lane throws; the same value in the core lane merges.
        expect(() =>
            mergeAssetCapabilityLanes([
                lane(ADDON_SRC, [entry(coreFeature)], Object.values(ADDON_APP_FEATURES)),
            ])
        ).toThrow(/requiredFeature/);
        expect(
            mergeAssetCapabilityLanes([
                lane(CORE_SRC, [entry(coreFeature)], Object.values(VAMS_APP_FEATURES)),
            ])
        ).toHaveLength(1);
        expect(
            mergeAssetCapabilityLanes([
                lane(ADDON_SRC, [entry(addonFeature)], Object.values(ADDON_APP_FEATURES)),
            ])
        ).toHaveLength(1);
        // The custom enum ships empty, so any non-null value in the custom lane throws.
        expect(Object.values(CUSTOM_APP_FEATURES)).toEqual([]);
        expect(() =>
            mergeAssetCapabilityLanes([
                lane(CUSTOM_SRC, [entry("CUSTOM_X")], Object.values(CUSTOM_APP_FEATURES)),
            ])
        ).toThrow(/requiredFeature/);
    });

    test("a feature with no resolver in its lane is refused", () => {
        expect(() =>
            mergeAssetCapabilityLanes([
                lane(
                    ADDON_SRC,
                    [
                        probe("probeFeature", {
                            requiredFeature: ADDON_APP_FEATURES.PHYSNA_ADDON,
                            coreAvailability: false,
                        }),
                    ],
                    Object.values(ADDON_APP_FEATURES),
                    {}
                ),
            ])
        ).toThrow(/no feature resolver/);
    });

    test("the registry size is bounded", () => {
        const entries = Array.from({ length: MAX_ASSET_CAPABILITIES }, (_, i) =>
            probe(`probe${String(i).padStart(4, "0")}`)
        );
        expect(mergeAssetCapabilityLanes([lane(CORE_SRC, entries)])).toHaveLength(
            MAX_ASSET_CAPABILITIES
        );
        expect(() =>
            mergeAssetCapabilityLanes([lane(CORE_SRC, [...entries, probe("probeLast")])])
        ).toThrow(/more than/);
    });

    test("a valid governing route with both placeholders merges", () => {
        const merged = mergeAssetCapabilityLanes([
            lane(ADDON_SRC, [
                probe("probeRoute", {
                    governingRoute: {
                        method: "POST",
                        pathTemplate: "/probe/database/{databaseId}/assets/{assetId}/run",
                    },
                }),
            ]),
        ]);
        expect(merged[0].governingRoute?.method).toBe("POST");
    });
});
