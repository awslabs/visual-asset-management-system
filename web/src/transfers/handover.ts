/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { safeGetFile } from "../utils/fileHandleCompat";
import { getHandleStore, getTransferEngine, uploadSessionsEnabled } from "./index";
import { handlesSupported, originOf } from "./handleStore";
import type { EnqueueResult, FileSource, TransferItem } from "./types";

/** A file as the upload surfaces hold it: a name, a relative path, a size and a handle or File. */
export interface SurfaceFile {
    relativePath: string;
    size: number;
    handle?: any;
    name: string;
}

/**
 * The transfer step of every upload surface. Hands the files to the queue and answers `legacy` when
 * the surface should run its own upload path (sessions off, or the API refused the routes).
 */
export async function handOverToQueue(
    target: { databaseId: string; assetId: string; assetLabel?: string },
    files: SurfaceFile[]
): Promise<EnqueueResult> {
    // Decided before any file is read: a deployment without upload sessions keeps the direct upload.
    if (!uploadSessionsEnabled()) return { kind: "legacy", reason: "disabled" };
    const sources: FileSource[] = [];
    for (const file of files) {
        const real = await safeGetFile(file.handle);
        sources.push({
            relativeKey: file.relativePath,
            sizeBytes: real.size,
            lastModified: real.lastModified,
            contentType: real.type || undefined,
            getFile: () => safeGetFile(file.handle),
        });
    }
    const result = await getTransferEngine().enqueue({ ...target, files: sources });
    // Chromium only: keep the folder or file handles so a reload can resume without choosing again.
    if (result.kind === "queued" && handlesSupported()) {
        await getHandleStore().save(
            result.id,
            sources.map((source, index) => ({
                relativeKey: source.relativeKey,
                origin: originOf(files[index].handle),
            }))
        );
    }
    return result;
}

/**
 * Turn files the user chose again into sources keyed the way the item stored them. A chosen file
 * matches a stored one when its path (or its path without the chosen folder's name) equals the
 * stored key, or the stored key ends with the chosen path.
 */
export function sourcesForItem(item: TransferItem, chosen: File[]): FileSource[] {
    const sources: FileSource[] = [];
    for (const file of chosen) {
        const path = (file as any).webkitRelativePath || file.name;
        const withoutRoot = path.includes("/") ? path.slice(path.indexOf("/") + 1) : path;
        const stored = item.files.find(
            (candidate) =>
                candidate.relativeKey === path ||
                candidate.relativeKey === withoutRoot ||
                candidate.relativeKey.endsWith(`/${path}`)
        );
        if (!stored) continue;
        sources.push({
            relativeKey: stored.relativeKey,
            sizeBytes: file.size,
            lastModified: file.lastModified,
            contentType: file.type || undefined,
            getFile: async () => file,
        });
    }
    return sources;
}
