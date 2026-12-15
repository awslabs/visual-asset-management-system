/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { fetchAllowedApiRoutes } from "../../services/APIService";
import {
    getAssetDataCatalogStatus,
    type DataCatalogAssetStatus,
} from "./api/assetDataCatalogAPIService";
import { DATA_CATALOG_API_ROUTES, isAssetDataCatalogFeatureEnabled } from "./constants";

const statusCache = new Map<string, DataCatalogAssetStatus>();
let routeListing: Promise<{ path: string; methods: string[] }[] | undefined> | undefined;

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
    routeListing = undefined;
}

/** Segment-by-segment match; a `{param}` in the granted path matches any segment. */
function pathsMatch(granted: string, template: string): boolean {
    const grantedSegments = granted.split("/");
    const wanted = template.split("/");
    if (grantedSegments.length !== wanted.length) return false;
    return grantedSegments.every(
        (segment, index) =>
            (segment.startsWith("{") && segment.endsWith("}")) || segment === wanted[index]
    );
}

function readListing(): Promise<{ path: string; methods: string[] }[] | undefined> {
    if (routeListing) return routeListing;
    const request = (async () => {
        try {
            const result: any = await fetchAllowedApiRoutes();
            const [success, data] = result || [];
            if (success && data && Array.isArray(data.routes)) return data.routes;
        } catch (error) {
            console.log(error);
        }
        return undefined;
    })();
    routeListing = request;
    // Only a successful read is kept; a failed one is read again by the next caller.
    request.then((routes) => {
        if (!routes && routeListing === request) routeListing = undefined;
    });
    return request;
}

/** Whether the API lists `method` on `routeTemplate` for the caller; undefined when the listing could not be read. */
export async function isDataCatalogApiRouteListed(
    method: string,
    routeTemplate: string
): Promise<boolean | undefined> {
    const routes = await readListing();
    if (!routes) return undefined;
    const upper = method.toUpperCase();
    return routes.some(
        (route) =>
            Array.isArray(route.methods) &&
            route.methods.map((m) => m.toUpperCase()).includes(upper) &&
            pathsMatch(route.path, routeTemplate)
    );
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
