/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { safeGetFile } from "../utils/fileHandleCompat";
import { getHandleStore, getTransferEngine, uploadSessionsEnabled } from "./index";
import { handlesSupported, originOf } from "./handleStore";
import type { CompletionMode, EnqueueResult, FileSource, TransferItem } from "./types";
import { readCompletionMode } from "./completionPreference";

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
    files: SurfaceFile[],
    completionMode?: CompletionMode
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
    // The form's choice, else the user's last one (see completionPreference.ts).
    const mode = completionMode ?? readCompletionMode();
    const result = await getTransferEngine().enqueue({
        ...target,
        files: sources,
        completionMode: mode,
    });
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

/**
 * Let the user pick a folder with the browser's directory picker (Chromium), and answer its files with
 * the path under the folder set the way a folder chosen through an input sets it. Answers `undefined`
 * when the browser has no directory picker (the caller uses its folder input), and an empty list when
 * the user closed the picker.
 */
export async function pickFolderFiles(): Promise<File[] | undefined> {
    const picker = (window as any).showDirectoryPicker;
    if (typeof picker !== "function") return undefined;
    let root: any;
    try {
        root = await picker.call(window, { mode: "read" });
    } catch {
        return [];
    }
    const files: File[] = [];
    const walk = async (directory: any, prefix: string): Promise<void> => {
        for await (const entry of directory.values()) {
            if (entry.kind === "directory") {
                await walk(entry, `${prefix}${entry.name}/`);
            } else {
                const file: File = await entry.getFile();
                Object.defineProperty(file, "webkitRelativePath", {
                    value: `${root.name}/${prefix}${entry.name}`,
                });
                files.push(file);
            }
        }
    };
    await walk(root, "");
    return files;
}
