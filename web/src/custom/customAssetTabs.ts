/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Fork extension point. Upstream VAMS ships this file empty and does not modify it, so edits here
 * do not conflict on upgrade.
 *
 * Asset-page tabs a fork adds. TabbedContainer.tsx shows them after its core tabs, the Download
 * Queue tab and the add-on tabs (addons/addonAssetTabs.ts), each only when its `isVisible` resolves
 * true for the asset. Ids prefixed `custom-` are recommended so a later core or add-on tab does not
 * collide with one declared here; an entry that repeats an existing id is skipped with a console
 * error. Load an entry's Tab with lazyWithRetry(factory, { storage: null }) (utils/chunkLoadRecovery.ts):
 * a tab is part of the asset page, so a chunk that still fails after one retry is caught by the
 * tab's error boundary instead of reloading the page.
 */

import type { AssetTabEntry } from "../addons/addonAssetTabs";

export const customAssetTabs: AssetTabEntry[] = [];
