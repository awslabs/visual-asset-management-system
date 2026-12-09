/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset capabilities the optional add-ons contribute to the registry in `assetCapabilities.ts`.
 * Upstream-owned; an add-on adds one entry per capability here and nowhere in core. The merge
 * (`mergeAssetCapabilityLanes`) checks every rule and throws at synth naming this file and the entry.
 *
 * An entry's `requiredFeature` is a value of `ADDON_APP_FEATURES` and its `isAvailable(config)` is the
 * condition under which the add-on is deployed and enabled; the capability is offered, system-wide,
 * only while that holds. The backend twin is `backend/backend/common/addonAssetCapabilities.py`,
 * which carries the same entries without the predicate and is parsed by the mirror test, so each
 * entry there is one dict literal with one `"key": value` per line.
 *
 * Ships empty until an add-on registers its first capability.
 */

import type { AssetCapabilityLaneEntry } from "./assetCapabilities";

export const ADDON_ASSET_CAPABILITIES: AssetCapabilityLaneEntry[] = [];
