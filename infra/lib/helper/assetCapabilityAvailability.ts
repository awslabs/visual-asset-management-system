/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { Config } from "../../config/config";
import {
    ASSET_CAPABILITIES,
    ASSET_CAPABILITY_FEATURE_RESOLVERS,
    AssetCapabilityLaneEntry,
} from "../../common/assetCapabilities";

/**
 * The environment variable that tells a Lambda which asset capabilities are available system-wide in
 * this deployment: the ids of the registry entries (core, add-on and custom lanes) that are not
 * retired, whose required feature switch is enabled in the configuration and whose own hook (if any)
 * allows it. Comma-separated, empty
 * when none. The backend (`common/assetCapabilities.py`) reads it on each call and treats a missing
 * variable as an empty set, so a Lambda without it refuses every capability an asset or database
 * names (fail closed). The value comes from configuration, not from the add-on stack's enabled
 * features, because the asset Lambdas are built before the add-on stack exists.
 */
export const VAMS_AVAILABLE_ASSET_CAPABILITIES_ENV = "VAMS_AVAILABLE_ASSET_CAPABILITIES";

/**
 * Whether one entry is available system-wide for this configuration: not retired, its required feature
 * switch enabled (the lane's resolver; a switch with no resolver is never enabled) or, for an entry that
 * declares `coreAvailability`, no switch needed, and its optional `isAvailable` hook allowing it.
 */
export function assetCapabilityAvailable(entry: AssetCapabilityLaneEntry, config: Config): boolean {
    if (entry.retired) {
        return false;
    }
    if (entry.requiredFeature !== null) {
        const resolver = ASSET_CAPABILITY_FEATURE_RESOLVERS[entry.requiredFeature];
        if (typeof resolver !== "function" || resolver(config) !== true) {
            return false;
        }
    }
    return entry.isAvailable === undefined || entry.isAvailable(config) === true;
}

/** The ids of the capabilities available system-wide for this configuration, in registry order. */
export function availableAssetCapabilities(config: Config): string[] {
    return ASSET_CAPABILITIES.filter((entry) => assetCapabilityAvailable(entry, config)).map(
        (entry) => entry.id
    );
}

/** `availableAssetCapabilities` comma-joined, `""` when there are none. */
export function availableAssetCapabilitiesEnvValue(config: Config): string {
    return availableAssetCapabilities(config).join(",");
}
