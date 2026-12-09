/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { Config } from "../../config/config";
import { ASSET_CAPABILITIES } from "../../common/assetCapabilities";

/**
 * The environment variable that tells a Lambda which asset capabilities are available system-wide in
 * this deployment: the ids of the registry entries (core, add-on and custom lanes) that are not
 * retired and whose own availability condition holds for the configuration. Comma-separated, empty
 * when none. The backend (`common/assetCapabilities.py`) reads it on each call and treats a missing
 * variable as an empty set, so a Lambda without it refuses every capability an asset or database
 * names (fail closed). The value comes from configuration, not from the add-on stack's enabled
 * features, because the asset Lambdas are built before the add-on stack exists.
 */
export const VAMS_AVAILABLE_ASSET_CAPABILITIES_ENV = "VAMS_AVAILABLE_ASSET_CAPABILITIES";

/** The ids of the capabilities available system-wide for this configuration, in registry order. */
export function availableAssetCapabilities(config: Config): string[] {
    return ASSET_CAPABILITIES.filter((entry) => !entry.retired && entry.isAvailable(config)).map(
        (entry) => entry.id
    );
}

/** `availableAssetCapabilities` comma-joined, `""` when there are none. */
export function availableAssetCapabilitiesEnvValue(config: Config): string {
    return availableAssetCapabilities(config).join(",");
}
