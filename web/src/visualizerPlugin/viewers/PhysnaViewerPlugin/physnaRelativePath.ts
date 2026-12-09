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
 * The route takes the value as the path in the asset whenever the asset has a stored location, so a path that
 * repeats the asset's own folders names that file. Without the location there is no path to send: null, and the
 * viewer says it cannot read the asset's location.
 */
export const physnaRelativePath = (
    assetKey: string,
    assetLocationKey?: string | null
): string | null => {
    if (!assetLocationKey) return null;
    return `/${pathInAsset(assetKey, assetLocationKey)}`;
};
