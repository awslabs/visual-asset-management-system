/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Fork extension point. Upstream VAMS ships this file empty and does not modify it, so edits here
 * do not conflict on upgrade.
 *
 * Asset capabilities a fork adds to the registry in `assetCapabilities.ts`: one entry per
 * capability, with the shape of `AssetCapabilityLaneEntry`. `requiredFeature` is `null` or a value
 * of `CUSTOM_APP_FEATURES`; `isAvailable(config)` decides, at synth, whether the capability is
 * offered system-wide. Keep the backend twin `backend/backend/custom/customAssetCapabilities.py` in
 * step (the same entries without the predicate; one dict literal per entry, one `"key": value` per
 * line). The merge throws at synth naming this file and the entry when a rule is broken.
 */

import type { AssetCapabilityLaneEntry } from "./assetCapabilities";

export const CUSTOM_ASSET_CAPABILITIES: AssetCapabilityLaneEntry[] = [];
