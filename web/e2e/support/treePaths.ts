/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Path rules the Playwright helpers share. This file imports nothing from Playwright, so the unit
 * test in `src/__tests__/e2eTreePaths.test.ts` can read it under Jest.
 */

/**
 * True when a file's `relativePath` from the file list names a file at the top level of the asset,
 * the level the File Manager tree shows without expanding a folder.
 *
 * Exactly one leading `/` marks a path in the asset, so `/x.glb` (and `x.glb`) is top-level. A path
 * that starts with `//` is not: the key has an empty segment right after the asset's folder
 * (`A1//q.glb`, listed at `//q.glb`), and the tree shows that file inside the folder named `/`.
 * `selectTreePath` drops empty segments, so it would look for such a file at the top level and not
 * find it.
 */
export function isTopLevelFilePath(relativePath: string | null | undefined): boolean {
    if (!relativePath) return false;
    const inAsset = relativePath.startsWith("/") ? relativePath.slice(1) : relativePath;
    return inAsset.length > 0 && !inAsset.includes("/");
}
