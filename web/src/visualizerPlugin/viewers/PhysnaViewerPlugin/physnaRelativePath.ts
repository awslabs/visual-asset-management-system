/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { pathInAsset } from "../../../common/assetPaths";

/**
 * The `relativePath` the Physna viewer route looks a file up by (#2166): the file's path in its asset with a
 * leading "/", read against the asset's stored location (src/common/assetPaths), as the Physna file sync
 * registers the file. The asset's folder is `{assetId}/` only at the root of an `{assetId}` registration; under a
 * base prefix it is `team1/{assetId}/`, on the database layout `{databaseId}/{assetId}/`.
 *
 * For an asset at `{assetId}/` the route strips a leading `/{assetId}/`, so the path is sent in that form and a
 * folder in the asset named like the asset keeps its name. Without the location the file's key is sent as it is,
 * with its "/", and the route reads it against the location it stores.
 */
export const physnaRelativePath = (
    assetKey: string,
    assetId: string,
    assetLocationKey?: string | null
): string => {
    if (!assetLocationKey) return assetKey.startsWith("/") ? assetKey : `/${assetKey || ""}`;
    const path = pathInAsset(assetKey, assetLocationKey);
    const atAssetIdRoot = assetLocationKey.replace(/^\/+/, "") === `${assetId}/`;
    return atAssetIdRoot ? `/${assetId}/${path}` : `/${path}`;
};
