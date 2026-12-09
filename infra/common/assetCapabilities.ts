/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset capability registry: the one list of the optional capabilities an asset (and, through its
 * allowed and default lists, a database) can carry. A capability is a registry entry. Core code
 * names none: it validates, stores, lists and exports whatever ids the merged registry holds, so a
 * new capability from an add-on, a core feature or a fork is a new entry, not a code change here.
 *
 * Three lanes are merged once at module load, core first:
 *   - this file, `CORE_ASSET_CAPABILITIES` (core features, shipped empty)
 *   - `addonAssetCapabilities.ts` (the optional add-ons, upstream-owned)
 *   - `customAssetCapabilities.ts` (a fork, shipped empty)
 *
 * A broken rule throws at synth, naming the lane file and the entry, so a bad entry fails every
 * synth rather than loosening a check at runtime. The backend twin is
 * `backend/backend/common/assetCapabilities.py`; `infra/test/common/assetCapabilitiesMirror.test.ts`
 * holds the two equal.
 *
 * Availability is decided at synth from the configuration: an entry is offered only while the feature
 * switch it names is enabled (its lane's feature resolver) and its optional `isAvailable` hook allows it;
 * an entry with no switch declares `coreAvailability` instead. A switch with no resolver is never
 * enabled.
 */

import type { Config } from "../config/config";
import { VAMS_APP_FEATURES } from "./vamsAppFeatures";
import { ADDON_APP_FEATURES } from "./addonAppFeatures";
import { CUSTOM_APP_FEATURES } from "./customAppFeatures";
import {
    ADDON_ASSET_CAPABILITIES,
    ADDON_ASSET_CAPABILITY_FEATURE_RESOLVERS,
} from "./addonAssetCapabilities";
import {
    CUSTOM_ASSET_CAPABILITIES,
    CUSTOM_ASSET_CAPABILITY_FEATURE_RESOLVERS,
} from "./customAssetCapabilities";

/** A capability id: lower-case first letter, letters and digits, 3 to 64 characters. */
export const ASSET_CAPABILITY_ID_PATTERN = /^[a-z][a-zA-Z0-9]{2,63}$/;

/**
 * The eligibility rules the core evaluates for one asset. This table is the single place a rule is
 * known: an entry's `eligibility` object must hold exactly these members, each a boolean. A new
 * rule is added here and to the backend table (`ASSET_CAPABILITY_ELIGIBILITY_RULES`), never
 * hard-coded for one capability.
 */
export const ASSET_CAPABILITY_ELIGIBILITY_RULES = [
    "sameRegionBucketOnly",
    "versionedBucketOnly",
    "derivedRootOnly",
] as const;

export const ASSET_CAPABILITY_KINDS = ["optIn", "optOut"] as const;
export const ASSET_CAPABILITY_ROUTE_METHODS = ["GET", "POST", "PUT", "DELETE"] as const;

export interface AssetCapabilityDefinition {
    /** `^[a-z][a-zA-Z0-9]{2,63}$`, unique across the lanes ignoring letter case. */
    id: string;
    kind: "optIn" | "optOut";
    /**
     * The feature switch that makes the capability available: a value of the entry's lane enum
     * (VAMS_APP_FEATURES, ADDON_APP_FEATURES or CUSTOM_APP_FEATURES). The capability is offered only
     * while the deployment has that switch enabled, which the lane's feature resolver answers from
     * the configuration. Null only for an entry that declares `coreAvailability`.
     */
    requiredFeature: string | null;
    /**
     * True for an entry that has no feature switch: it is then offered on its optional `isAvailable`
     * hook alone. Exactly one of `requiredFeature` and `coreAvailability` is set, so an entry cannot be
     * left without a switch by accident.
     */
    coreAvailability: boolean;
    /** The route a caller must also be allowed (a Tier 1 probe) to add or remove the capability, or null. */
    governingRoute: {
        method: "GET" | "POST" | "PUT" | "DELETE";
        pathTemplate: string;
    } | null;
    eligibility: {
        sameRegionBucketOnly: boolean;
        versionedBucketOnly: boolean;
        derivedRootOnly: boolean;
    };
    label: string;
    description: string;
    filesConsidered: string[];
    produces: string[];
    systemWorkflowIds: string[];
    removalEffect: string;
    /** A retired entry is never offered or accepted; ids already stored on a row are kept and returned. */
    retired: boolean;
    /**
     * Required on every entry (no default; the merge refuses an entry without it). True when a new database
     * allows the capability by default: a create request that names no
     * `allowedAssetCapabilities` stores it when it is available and the database's bucket is eligible.
     * Existing databases are never rewritten. A new asset still gets nothing unless the database also
     * lists it as a default.
     */
    allowedOnNewDatabases: boolean;
}

/** TypeScript only: the synth-time availability hook, never mirrored in the backend. */
export interface AssetCapabilityLaneEntry extends AssetCapabilityDefinition {
    /**
     * An extra condition that must also hold (for example a sub-option of the feature). Optional: when
     * absent, the feature switch (or `coreAvailability`) alone decides.
     */
    isAvailable?: (config: Config) => boolean;
}

/** Answers, from the configuration, whether one feature switch of a lane is enabled in the deployment. */
export type AssetCapabilityFeatureResolver = (config: Config) => boolean;

export interface AssetCapabilityLane {
    /** The lane file, as named in an error message. */
    source: string;
    entries: readonly AssetCapabilityLaneEntry[];
    /**
     * The lane's feature resolvers by switch name (a value of the lane's own feature enum). An entry's
     * `requiredFeature` must have one here; a switch with no resolver is never enabled (fail closed).
     */
    featureResolvers: Readonly<Record<string, AssetCapabilityFeatureResolver>>;
    /** The values of the lane's own feature enum. */
    features: readonly string[];
}

/** The most entries the merged registry may hold. It bounds the /secure-config list. */
export const MAX_ASSET_CAPABILITIES = 256;

const DEFINITION_KEYS = [
    "id",
    "kind",
    "requiredFeature",
    "coreAvailability",
    "governingRoute",
    "eligibility",
    "label",
    "description",
    "filesConsidered",
    "produces",
    "systemWorkflowIds",
    "removalEffect",
    "retired",
    "allowedOnNewDatabases",
];
// The entry's keys: the definition, plus the optional TypeScript-only hook.
const REQUIRED_KEYS = DEFINITION_KEYS;
const ALLOWED_KEYS = [...DEFINITION_KEYS, "isAvailable"];

const fail = (source: string, entry: unknown, rule: string): never => {
    const id =
        entry && typeof (entry as { id?: unknown }).id === "string"
            ? (entry as { id: string }).id
            : "<missing id>";
    throw new Error(`${source}: entry '${id}': ${rule}`);
};

const isNonEmptyString = (value: unknown): boolean => typeof value === "string" && value !== "";
const isStringList = (value: unknown): boolean =>
    Array.isArray(value) && value.every((item) => isNonEmptyString(item));

/**
 * Merge the lanes, core first, checking every rule. Each lane is a `{source, entries, features}`.
 * Throws an Error naming the lane file and the entry id on the first broken rule.
 */
export function mergeAssetCapabilityLanes(
    lanes: readonly AssetCapabilityLane[]
): AssetCapabilityLaneEntry[] {
    const merged: AssetCapabilityLaneEntry[] = [];
    const seen = new Set<string>();
    for (const lane of lanes) {
        for (const entry of lane.entries) {
            const source = lane.source;
            const keys = Object.keys(entry ?? {}).sort();
            if (
                !(
                    typeof entry === "object" &&
                    entry !== null &&
                    REQUIRED_KEYS.every((key) => keys.includes(key)) &&
                    keys.every((key) => ALLOWED_KEYS.includes(key))
                )
            ) {
                fail(
                    source,
                    entry,
                    `must hold exactly the keys ${REQUIRED_KEYS.join(
                        ", "
                    )} (and optionally isAvailable)`
                );
            }
            if (typeof entry.id !== "string" || !ASSET_CAPABILITY_ID_PATTERN.test(entry.id)) {
                fail(source, entry, `id must match ${ASSET_CAPABILITY_ID_PATTERN.source}`);
            }
            const folded = entry.id.toLowerCase();
            if (seen.has(folded)) {
                fail(source, entry, "id repeats an earlier capability (compared ignoring case)");
            }
            seen.add(folded);
            if (!(ASSET_CAPABILITY_KINDS as readonly string[]).includes(entry.kind)) {
                fail(source, entry, "kind must be optIn or optOut");
            }
            if (typeof entry.retired !== "boolean") {
                fail(source, entry, "retired must be a boolean");
            }
            if (typeof entry.allowedOnNewDatabases !== "boolean") {
                fail(source, entry, "allowedOnNewDatabases must be a boolean");
            }
            const eligibility = entry.eligibility as unknown as Record<string, unknown>;
            if (
                typeof eligibility !== "object" ||
                eligibility === null ||
                Object.keys(eligibility).length !== ASSET_CAPABILITY_ELIGIBILITY_RULES.length ||
                !ASSET_CAPABILITY_ELIGIBILITY_RULES.every(
                    (rule) => typeof eligibility[rule] === "boolean"
                )
            ) {
                fail(
                    source,
                    entry,
                    `eligibility must hold exactly the boolean members ${ASSET_CAPABILITY_ELIGIBILITY_RULES.join(
                        ", "
                    )}`
                );
            }
            if (typeof entry.coreAvailability !== "boolean") {
                fail(source, entry, "coreAvailability must be a boolean");
            }
            if ((entry.requiredFeature === null) !== entry.coreAvailability) {
                fail(
                    source,
                    entry,
                    "an entry names the feature switch that makes it available (requiredFeature) or declares coreAvailability true with requiredFeature null, never both and never neither"
                );
            }
            if (entry.requiredFeature !== null) {
                if (
                    !isNonEmptyString(entry.requiredFeature) ||
                    !lane.features.includes(entry.requiredFeature)
                ) {
                    fail(
                        source,
                        entry,
                        "requiredFeature must be a value of the lane's own feature enum"
                    );
                }
                if (typeof lane.featureResolvers[entry.requiredFeature] !== "function") {
                    fail(source, entry, "requiredFeature has no feature resolver in the lane file");
                }
            }
            if (entry.governingRoute !== null) {
                const route = entry.governingRoute as { method?: unknown; pathTemplate?: unknown };
                if (
                    typeof route !== "object" ||
                    !(ASSET_CAPABILITY_ROUTE_METHODS as readonly unknown[]).includes(route.method)
                ) {
                    fail(source, entry, "governingRoute.method must be GET, POST, PUT or DELETE");
                }
                const template = route.pathTemplate;
                if (typeof template !== "string" || !template.startsWith("/")) {
                    fail(source, entry, "governingRoute.pathTemplate must start with /");
                }
                const placeholders = (template as string).match(/\{[^}]*\}/g) ?? [];
                if (placeholders.some((p) => p !== "{databaseId}" && p !== "{assetId}")) {
                    fail(
                        source,
                        entry,
                        "governingRoute.pathTemplate may hold only {databaseId} and {assetId}"
                    );
                }
            }
            for (const field of ["label", "description", "removalEffect"] as const) {
                if (!isNonEmptyString(entry[field])) {
                    fail(source, entry, `${field} must be a non-empty string`);
                }
            }
            for (const field of ["filesConsidered", "produces", "systemWorkflowIds"] as const) {
                if (!isStringList(entry[field])) {
                    fail(source, entry, `${field} must be a list of non-empty strings`);
                }
            }
            if (entry.isAvailable !== undefined && typeof entry.isAvailable !== "function") {
                fail(source, entry, "isAvailable must be a function when present");
            }
            merged.push(entry);
        }
    }
    if (merged.length > MAX_ASSET_CAPABILITIES) {
        fail(
            lanes[lanes.length - 1].source,
            merged[merged.length - 1],
            `the registry holds more than ${MAX_ASSET_CAPABILITIES} entries`
        );
    }
    return merged;
}

/** Core capabilities (a capability that belongs to a core feature). Shipped empty. */
export const CORE_ASSET_CAPABILITIES: AssetCapabilityLaneEntry[] = [];

/** Feature resolvers for the core lane's entries, by VAMS_APP_FEATURES value. Shipped empty. */
export const CORE_ASSET_CAPABILITY_FEATURE_RESOLVERS: Record<
    string,
    AssetCapabilityFeatureResolver
> = {};

/**
 * The merged feature resolvers, by switch name. Switch names are unique across the three lane enums
 * (`test/addon/appFeatureLanes.test.ts`), so the lanes' maps do not collide.
 */
export const ASSET_CAPABILITY_FEATURE_RESOLVERS: Record<string, AssetCapabilityFeatureResolver> = {
    ...CORE_ASSET_CAPABILITY_FEATURE_RESOLVERS,
    ...ADDON_ASSET_CAPABILITY_FEATURE_RESOLVERS,
    ...CUSTOM_ASSET_CAPABILITY_FEATURE_RESOLVERS,
};

/** The merged registry: core, then add-on, then custom. Merged once at module load. */
export const ASSET_CAPABILITIES: AssetCapabilityLaneEntry[] = mergeAssetCapabilityLanes([
    {
        source: "infra/common/assetCapabilities.ts",
        entries: CORE_ASSET_CAPABILITIES,
        featureResolvers: CORE_ASSET_CAPABILITY_FEATURE_RESOLVERS,
        features: Object.values(VAMS_APP_FEATURES),
    },
    {
        source: "infra/common/addonAssetCapabilities.ts",
        entries: ADDON_ASSET_CAPABILITIES,
        featureResolvers: ADDON_ASSET_CAPABILITY_FEATURE_RESOLVERS,
        features: Object.values(ADDON_APP_FEATURES),
    },
    {
        source: "infra/common/customAssetCapabilities.ts",
        entries: CUSTOM_ASSET_CAPABILITIES,
        featureResolvers: CUSTOM_ASSET_CAPABILITY_FEATURE_RESOLVERS,
        features: Object.values(CUSTOM_APP_FEATURES),
    },
]);
