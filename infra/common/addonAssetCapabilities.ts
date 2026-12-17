/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset capabilities the optional add-ons contribute to the registry in `assetCapabilities.ts`.
 * Upstream-owned; an add-on adds one entry per capability here and nowhere in core. The merge
 * (`mergeAssetCapabilityLanes`) checks every rule and throws at synth naming this file and the entry.
 *
 * An entry's `requiredFeature` is a value of `ADDON_APP_FEATURES`, with a resolver for it below that
 * answers whether the add-on is deployed and enabled; the capability is offered, system-wide, only while
 * that holds and the entry's optional `isAvailable(config)` hook allows it. The backend twin is `backend/backend/common/addonAssetCapabilities.py`,
 * which carries the same entries without the predicate and is parsed by the mirror test, so each
 * entry there is one dict literal with one `"key": value` per line.
 *
 * Ships empty until an add-on registers its first capability.
 */

import type { AssetCapabilityFeatureResolver, AssetCapabilityLaneEntry } from "./assetCapabilities";

export const ADDON_ASSET_CAPABILITIES: AssetCapabilityLaneEntry[] = [];

/**
 * One resolver per `ADDON_APP_FEATURES` value an entry above names as its `requiredFeature`: it answers,
 * from the configuration, whether the add-on that publishes that switch is deployed and enabled (the
 * same condition `AddonBuilderNestedStack` pushes the switch under).
 */
export const ADDON_ASSET_CAPABILITY_FEATURE_RESOLVERS: Record<
    string,
    AssetCapabilityFeatureResolver
> = {};
