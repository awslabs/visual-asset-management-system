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
 * path in the asset with its leading "/" (`dependencyDownloadKey`). The workflow execution views show
 * an input file's path in the asset from its stored full key (`storedKeyPathInAsset`).
 */

import { fetchAsset } from "../services/APIService";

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
 * The path in the asset ("/models/a.obj", "/" for the asset's folder itself) of a key the API stores
 * as the file's full bucket key, with or without a leading "/" (a workflow execution's input
 * `inputAssetFileKey`), read against the asset's stored location as the file manager reads it (#2139).
 * A single-file asset's own object is "/{file name}" and its other files sit under `{location}/`.
 * Null when the location is unknown or does not hold the key: the caller then shows the key as stored,
 * never a path guessed from the asset id.
 */
export const storedKeyPathInAsset = (
    storedKey: string | null | undefined,
    assetLocationKey?: string | null
): string | null => {
    const location = (assetLocationKey || "").replace(/^\/+/, "");
    if (!location) return null;
    const body = (storedKey || "").replace(/^\/+/, "");
    if (location.endsWith("/")) {
        if (body === location || body === location.slice(0, -1)) return "/";
        return body.startsWith(location) ? `/${body.slice(location.length)}` : null;
    }
    if (body === location) return `/${location.split("/").pop() || location}`;
    return body.startsWith(`${location}/`) ? `/${body.slice(location.length + 1)}` : null;
};

/**
 * The path in the asset of a file's preview `{file key}.previewFile.{ext}`, from the file's path in the
 * asset ("/sub/x.glb") and the preview's full key as the search index stores it
 * ("db1/a1/sub/x.glb.previewFile.png" gives "/sub/x.glb.previewFile.png"). The download route then names
 * the preview inside the asset whatever its location holds, such as an asset id with two dots in a row,
 * which the route refuses in a full key. Null when the key is not the preview of the file at that path:
 * the caller then sends the key as stored.
 */
export const previewPathInAsset = (filePath: string, previewKey: string): string | null => {
    if (!filePath.startsWith("/") || filePath.endsWith("/")) return null;
    const marker = previewKey.lastIndexOf(".previewFile.");
    if (marker <= 0) return null;
    const fileKey = previewKey.slice(0, marker);
    const path = filePath.slice(1);
    if (!path || (fileKey !== path && !fileKey.endsWith(`/${path}`))) return null;
    return `${filePath}${previewKey.slice(marker)}`;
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
