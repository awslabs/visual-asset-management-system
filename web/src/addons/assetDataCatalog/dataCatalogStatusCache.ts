/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { isApiRouteListed } from "../../features/orchestration/permissions/useAllowedRoutes";
import {
    getAssetDataCatalogStatus,
    type DataCatalogAssetStatus,
} from "./api/assetDataCatalogAPIService";
import { DATA_CATALOG_API_ROUTES, isAssetDataCatalogFeatureEnabled } from "./constants";

const statusCache = new Map<string, DataCatalogAssetStatus>();

const cacheKey = (databaseId: string, assetId: string) => `${databaseId}\u0000${assetId}`;

export function getCachedAssetStatus(
    databaseId: string,
    assetId: string
): DataCatalogAssetStatus | undefined {
    return statusCache.get(cacheKey(databaseId, assetId));
}

export function setCachedAssetStatus(
    databaseId: string,
    assetId: string,
    status: DataCatalogAssetStatus
): void {
    statusCache.set(cacheKey(databaseId, assetId), status);
}

export function clearDataCatalogStatusCache(): void {
    statusCache.clear();
}

/** Whether the API lists `method` on `routeTemplate` for the caller; undefined when the listing could not be read. */
export function isDataCatalogApiRouteListed(
    method: string,
    routeTemplate: string
): Promise<boolean | undefined> {
    return isApiRouteListed(method, routeTemplate);
}

/**
 * The asset page's tab predicate: the switch is on, the API lists the status route for the role
 * (no refused request otherwise), and the status answer reports the capability on the asset.
 */
export async function isDataCatalogTabVisible(context: {
    databaseId: string;
    assetId: string;
}): Promise<boolean> {
    if (!isAssetDataCatalogFeatureEnabled()) return false;
    const listed = await isDataCatalogApiRouteListed("GET", DATA_CATALOG_API_ROUTES.assetStatus);
    if (listed === false) return false;
    try {
        const [ok, body] = await getAssetDataCatalogStatus(context.databaseId, context.assetId);
        if (!ok || !body || body.capabilityEnabled !== true) return false;
        setCachedAssetStatus(context.databaseId, context.assetId, body);
        return true;
    } catch (error) {
        console.log(error);
        return false;
    }
}
