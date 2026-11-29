/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A file's path in its asset, read against the asset's stored location (#2087).
 *
 * A viewer is given a file's full key as the file manager lists it ("team1/db1/a1/models/a.usd"), or
 * a path in the asset ("/models/a.usd" from a version list). The asset's folder is the location the
 * asset record stores, never derived from the asset id: it is `{assetId}/` only at the root of an
 * `{assetId}` registration; under a base prefix it is `team1/{assetId}/`, on the database layout
 * `{databaseId}/{assetId}/`. The viewers that resolve the files a model references read the location
 * once (`readAssetLocationKey`), resolve every reference against the file's path in the asset
 * (`pathInAsset`), so nothing above the asset's folder is named, and request a referenced file by its
 * path in the asset with its leading "/" (`dependencyDownloadKey`).
 */

import { fetchAsset } from "../../services/APIService";

/**
 * The path of a file in its asset, without a leading "/". A key the location does not hold is a path in
 * the asset already. In a single-file asset the location is the file, and its other files sit under
 * `{location}/`. Without the location a full key stays whole, which the download route still reads as
 * the asset's key.
 */
export const pathInAsset = (fileKey: string, assetLocationKey?: string | null): string => {
    if (fileKey.startsWith("/")) return fileKey.slice(1);
    const location = (assetLocationKey || "").replace(/^\/+/, "");
    if (!location) return fileKey;
    if (location.endsWith("/")) {
        return fileKey.startsWith(location) ? fileKey.slice(location.length) : fileKey;
    }
    if (fileKey === location) return location.split("/").pop() || location;
    return fileKey.startsWith(`${location}/`) ? fileKey.slice(location.length + 1) : fileKey;
};

/**
 * The key a viewer sends to the download route for a referenced file resolved by `pathInAsset`. With
 * the location known it is the path in the asset with its leading "/", which the route always reads as
 * a path in the asset; without a "/" a path that starts like the asset's own location (a folder
 * `team1/a1/` inside the asset at `team1/a1/`) would be read as a full key. Without the location the
 * resolved name may still be a full key, so it is sent as it is.
 */
export const dependencyDownloadKey = (path: string, assetLocationKey?: string | null): string =>
    assetLocationKey && !path.startsWith("/") ? `/${path}` : path;

/**
 * The asset's stored location key, or null when the asset record cannot be read. An archived asset's
 * files can be viewed too, so the archived record is read as well.
 */
export const readAssetLocationKey = async (
    databaseId: string,
    assetId: string
): Promise<string | null> => {
    try {
        const asset: any = await fetchAsset({ databaseId, assetId, showArchived: true });
        const key = asset?.assetLocation?.Key;
        return typeof key === "string" && key ? key : null;
    } catch {
        return null;
    }
};
