/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { useAssetLocationKey } from "../api/queries";
import { storedKeyPathInAsset } from "../../../common/assetPaths";

/**
 * An execution input file's path in its asset (#2139).
 *
 * The API stores and returns `inputAssetFileKey` as the file's full bucket key, so its form depends on
 * where the registration puts the asset's folder: `/{assetId}/x` at the root of an `{assetId}`
 * registration, `/team1/{assetId}/x` under a base prefix, `/{databaseId}/{assetId}/x` on the database
 * layout. The path is read against the asset's stored location, as the file manager reads its files;
 * until the location is known, or when the asset cannot be read, the key is shown as stored.
 */
export function useInputFilePathInAsset(file: any): { key: string; path: string | null } {
    const key: string = file?.inputAssetFileKey || file?.relativeFilePath || "";
    const { data: location } = useAssetLocationKey(file?.databaseId, file?.assetId);
    return { key, path: key ? storedKeyPathInAsset(key, location) : null };
}

/** The input file's path in its asset, or its stored key while the asset's location is not known. */
export const InputFilePath: React.FC<{ file: any; className?: string }> = ({ file, className }) => {
    const { key, path } = useInputFilePathInAsset(file);
    return <span className={className}>{path || key || "—"}</span>;
};
