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
 */

import type { Config } from "../config/config";
import { VAMS_APP_FEATURES } from "./vamsAppFeatures";
import { ADDON_APP_FEATURES } from "./addonAppFeatures";
import { CUSTOM_APP_FEATURES } from "./customAppFeatures";
import { ADDON_ASSET_CAPABILITIES } from "./addonAssetCapabilities";
import { CUSTOM_ASSET_CAPABILITIES } from "./customAssetCapabilities";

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
    /** A value of the entry's lane enum (VAMS_APP_FEATURES, ADDON_APP_FEATURES or CUSTOM_APP_FEATURES), or null. */
    requiredFeature: string | null;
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
}

/** TypeScript only: the synth-time availability predicate, never mirrored in the backend. */
export interface AssetCapabilityLaneEntry extends AssetCapabilityDefinition {
    isAvailable: (config: Config) => boolean;
}

export interface AssetCapabilityLane {
    /** The lane file, as named in an error message. */
    source: string;
    entries: readonly AssetCapabilityLaneEntry[];
    /** The values of the lane's own feature enum. */
    features: readonly string[];
}

const DEFINITION_KEYS = [
    "id",
    "kind",
    "requiredFeature",
    "governingRoute",
    "eligibility",
    "label",
    "description",
    "filesConsidered",
    "produces",
    "systemWorkflowIds",
    "removalEffect",
    "retired",
];
// The entry's own keys: the definition plus the TypeScript-only predicate.
const ENTRY_KEYS = [...DEFINITION_KEYS, "isAvailable"];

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
                    keys.length === ENTRY_KEYS.length &&
                    ENTRY_KEYS.every((key) => keys.includes(key))
                )
            ) {
                fail(source, entry, `must hold exactly the keys ${ENTRY_KEYS.join(", ")}`);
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
            if (entry.requiredFeature !== null) {
                if (
                    !isNonEmptyString(entry.requiredFeature) ||
                    !lane.features.includes(entry.requiredFeature)
                ) {
                    fail(
                        source,
                        entry,
                        "requiredFeature must be null or a value of the lane's own feature enum"
                    );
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
            if (typeof entry.isAvailable !== "function") {
                fail(source, entry, "isAvailable must be a function");
            }
            merged.push(entry);
        }
    }
    return merged;
}

/** Core capabilities (a capability that belongs to a core feature). Shipped empty. */
export const CORE_ASSET_CAPABILITIES: AssetCapabilityLaneEntry[] = [];

/** The merged registry: core, then add-on, then custom. Merged once at module load. */
export const ASSET_CAPABILITIES: AssetCapabilityLaneEntry[] = mergeAssetCapabilityLanes([
    {
        source: "infra/common/assetCapabilities.ts",
        entries: CORE_ASSET_CAPABILITIES,
        features: Object.values(VAMS_APP_FEATURES),
    },
    {
        source: "infra/common/addonAssetCapabilities.ts",
        entries: ADDON_ASSET_CAPABILITIES,
        features: Object.values(ADDON_APP_FEATURES),
    },
    {
        source: "infra/common/customAssetCapabilities.ts",
        entries: CUSTOM_ASSET_CAPABILITIES,
        features: Object.values(CUSTOM_APP_FEATURES),
    },
]);
