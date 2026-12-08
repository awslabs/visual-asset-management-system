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
 * The path of a file in its asset: the backend's path (`relative_path_in`) without its one leading "/",
 * so a location's own marker is "" and an empty segment right after the location is kept (#2442:
 * `{folder}//x` is "/x", `{key}//` in a single-file location is "/"). A key the location does not hold is a path in
 * the asset already. Without the location a full key stays whole, which the download route still reads as
 * the asset's key.
 *
 * A folder location holds every key under it. A single-file location holds its own key, its previews
 * (`{key}.previewFile.{ext}`) and the keys under `{key}/`, each with the path the backend lists it under
 * (`relative_path_in` in backend/backend/common/assetLocations.py), so that the download route, which
 * reads the path back against the location, reaches the same object:
 *
 * - the file itself is `{file name}`, its previews `{file name}.previewFile.{ext}`;
 * - a companion entry named exactly like the file (`{key}/{file name}`, and the chain below it) is
 *   listed one level down per link: `{key}/{file name}` is `{file name}/{file name}` (#2212);
 * - every other key under `{key}/` keeps the path after the file key: `{key}/tex/a.png` is
 *   `tex/a.png`, and `{key}/{file name}/tex/a.png` is `{file name}/tex/a.png`. Stripping the file name
 *   there as well would give that key the path of `{key}/tex/a.png`.
 */
const PREVIEW_FILE_PATTERN = ".previewFile.";
const fileName = (key: string): string => key.split("/").pop() || key;

/**
 * Each `[base, ".previewFile.{ext}"]` reading of a key as a preview, shortest base first, as the backend's
 * `_preview_splits`: one per ".previewFile." marker, overlapping ones included, that leaves a non-empty base
 * and an extension without "/". `m.glb.previewFile.png.previewFile.webp` is the preview of `m.glb` (extension
 * `png.previewFile.webp`) and of `m.glb.previewFile.png` (extension `webp`).
 */
const previewSplits = (key: string): Array<[string, string]> => {
    const splits: Array<[string, string]> = [];
    let index = key.indexOf(PREVIEW_FILE_PATTERN, 1);
    while (index > 0) {
        const extension = key.slice(index + PREVIEW_FILE_PATTERN.length);
        if (extension && !extension.includes("/"))
            splits.push([key.slice(0, index), key.slice(index)]);
        index = key.indexOf(PREVIEW_FILE_PATTERN, index + 1);
    }
    return splits;
};

/** Whether a single-file location holds a key: the file itself, a preview beside it, or a key under it. */
const heldBySingleFile = (fileKey: string, location: string): boolean =>
    fileKey === location ||
    fileKey.startsWith(`${location}/`) ||
    previewSplits(fileKey).some(([base]) => base === location);

/** The number of `{file name}` segments after the file key, when every segment is the file name; else -1. */
const chainDepth = (location: string, key: string): number => {
    if (key === location) return 0;
    if (!key.startsWith(`${location}/`)) return -1;
    const name = fileName(location);
    const segments = key.slice(location.length + 1).split("/");
    return segments.every((segment) => segment === name) ? segments.length : -1;
};

/**
 * The backend's `relative_path_in` for a key a single-file location holds, with its leading "/":
 * `/tex/a.png`, `/` for the companion folder marker `{key}/` and `//` for `{key}//` (an empty segment is
 * kept, so no two keys share a path). The key must be held (`heldBySingleFile`).
 */
const singleFileBackendPath = (fileKey: string, location: string): string => {
    const name = fileName(location);
    // The whole key first: a file named like a preview (`x.previewFile.png`) is a chain key itself.
    const depth = chainDepth(location, fileKey);
    if (depth >= 0) return `/${new Array(depth + 1).fill(name).join("/")}`;
    // A preview of a chain key, whichever marker its name extends that key at (at most one does).
    for (const [body, preview] of previewSplits(fileKey)) {
        const bodyDepth = chainDepth(location, body);
        if (bodyDepth >= 0) return `/${new Array(bodyDepth + 1).fill(name).join("/")}${preview}`;
    }
    // Every other key under the file key keeps the path after it.
    return fileKey.slice(location.length);
};

const singleFilePath = (fileKey: string, location: string): string =>
    heldBySingleFile(fileKey, location)
        ? singleFileBackendPath(fileKey, location).slice(1)
        : fileKey;

export const pathInAsset = (fileKey: string, assetLocationKey?: string | null): string => {
    if (fileKey.startsWith("/")) return fileKey.slice(1);
    const location = (assetLocationKey || "").replace(/^\/+/, "");
    if (!location) return fileKey;
    if (location.endsWith("/")) {
        return fileKey.startsWith(location) ? fileKey.slice(location.length) : fileKey;
    }
    return singleFilePath(fileKey, location);
};

/**
 * The path in the asset ("/models/a.obj", "/" for the asset's folder itself) of a key the API stores
 * as the file's full bucket key, with or without a leading "/" (a workflow execution's input
 * `inputAssetFileKey`), read against the asset's stored location as the file manager reads it (#2139).
 * A single-file asset's own object is "/{file name}", its previews are "/{file name}.previewFile.{ext}",
 * and its other files sit under `{location}/`, each with the path the backend lists it under (the rule
 * `pathInAsset` follows above). Null when the location is unknown or does not hold the key: the caller then
 * shows the key as stored, never a path guessed from the asset id.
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
    if (!heldBySingleFile(body, location)) return null;
    return singleFileBackendPath(body, location);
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
    const path = filePath.slice(1);
    if (!path) return null;
    // The reading whose base is the file at that path: its extension may itself hold ".previewFile."
    const split = previewSplits(previewKey).find(
        ([fileKey]) => fileKey === path || fileKey.endsWith(`/${path}`)
    );
    return split ? `${filePath}${split[1]}` : null;
};

/**
 * The key a viewer sends to the download route for a referenced file resolved by `pathInAsset`. With
 * the location known it is the path in the asset with its leading "/", which the route always reads as
 * a path in the asset; without a "/" a path that starts like the asset's own location (a folder
 * `team1/a1/` inside the asset at `team1/a1/`) would be read as a full key. Without the location the
 * resolved name may still be a full key, so it is sent as it is.
 */
export const dependencyDownloadKey = (path: string, assetLocationKey?: string | null): string =>
    assetLocationKey ? `/${path}` : path;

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
