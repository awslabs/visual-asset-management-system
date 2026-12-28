/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { UploadRoot } from "../../components/form/uploadPaths";

/**
 * Files dropped on the asset's File Manager, on their way to the Add Files form (#1528, owner UAT). The
 * drop reads the files and folders, keeps them here under a token, and opens the form with the token in
 * the route state; the form reads them. Only the latest drop is kept (a new drop replaces it), so a
 * re-render of the form, or React's double render in development, reads the same files. Nothing is
 * uploaded until the user confirms in the form. Kept in memory only (a File cannot outlive the page), so
 * a reload of the form starts empty.
 */
const pending = new Map<string, UploadRoot[]>();
let counter = 0;

export function putDrop(roots: UploadRoot[]): string {
    const token = `drop-${Date.now()}-${++counter}`;
    pending.clear();
    pending.set(token, roots);
    return token;
}

/** The dropped roots for a token, if it is the latest drop. */
export function takeDrop(token: unknown): UploadRoot[] | undefined {
    if (typeof token !== "string") return undefined;
    return pending.get(token);
}

/** Whether a drag carries files from the system (not text or a link dragged inside the page). */
export function dragHasFiles(types: readonly string[] | DOMStringList | undefined): boolean {
    if (!types) return false;
    return Array.from(types as ArrayLike<string>).includes("Files");
}

/** The Add Files route for a folder of the asset, as the File Manager's Upload Files button opens it. */
export function addFilesPath(databaseId: string, assetId: string, folder: string): string {
    const normalized = folder && folder !== "/" ? folder : "/";
    return `/databases/${databaseId}/assets/${encodeURIComponent(
        assetId
    )}/uploads?folder=${encodeURIComponent(normalized)}`;
}
