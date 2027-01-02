/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset-page tabs the optional add-ons add. Upstream-owned; TabbedContainer.tsx shows them after its
 * core tabs and the Download Queue tab and before the fork's (custom/customAssetTabs.ts), each only
 * when its `isVisible` resolves true for the asset. Load an entry's Tab with
 * lazyWithRetry(factory, { storage: null }) (utils/chunkLoadRecovery.ts): a tab is part of the asset
 * page, so a chunk that still fails after one retry is caught by the tab's error boundary instead of
 * reloading the page.
 */

import type React from "react";
import { lazyWithRetry } from "../utils/chunkLoadRecovery";
import { isDataCatalogTabVisible } from "./assetDataCatalog/dataCatalogStatusCache";

export interface AssetTabProps {
    databaseId: string;
    assetId: string;
    assetName: string;
    assetVersionId?: string;
    isActive: boolean;
    /**
     * The `isDistributable` flag of the asset record the API returned, or `undefined` while the
     * record is not loaded. A tab may grey a control with it; the API still enforces the rule.
     */
    isDistributable?: boolean;
}

export interface AssetTabEntry {
    /** Unique across core, add-on and custom tabs. */
    id: string;
    label: string;
    /** lazyWithRetry(factory, { storage: null }), like add-on pages. */
    Tab: React.LazyExoticComponent<React.ComponentType<AssetTabProps>>;
    /** A pending, rejected or false result leaves the tab out. Called once per asset. */
    isVisible: (context: { databaseId: string; assetId: string }) => Promise<boolean>;
}

export const addonAssetTabs: AssetTabEntry[] = [
    {
        id: "assetDataCatalog",
        label: "Data Catalog",
        // A tab is part of the asset page: no page-reload fallback for a failed chunk.
        Tab: lazyWithRetry(() => import("./assetDataCatalog/DataCatalogTab"), { storage: null }),
        isVisible: isDataCatalogTabVisible,
    },
];
