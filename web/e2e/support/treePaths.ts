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

/** The fields of a `listFiles` row the finders below read. */
export interface ListedFile {
    relativePath?: string | null;
    isFolder?: boolean;
    isArchived?: boolean;
}

/**
 * True for a `listFiles` row the File Manager tree lists at the top level as a current file: not a
 * folder, not archived, and top-level by `isTopLevelFilePath`. The finders pass the row as the API
 * returned it, so the path is judged as listed and not after any clean-up.
 */
export function isLiveTopLevelFile(file: ListedFile | null | undefined): boolean {
    return !!file && !file.isFolder && !file.isArchived && isTopLevelFilePath(file.relativePath);
}

/** True for a `listFiles` row that is an archived file at the top level of the asset. */
export function isArchivedTopLevelFile(file: ListedFile | null | undefined): boolean {
    return (
        !!file &&
        !file.isFolder &&
        file.isArchived === true &&
        isTopLevelFilePath(file.relativePath)
    );
}
