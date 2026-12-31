/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    RangeDownloadUnsupportedError,
    isRangeDownloadSupported,
    probeCors,
    rangeDownload,
} from "../utils/rangeDownload";
import { getDownloadQueue } from "./downloads";

export interface SingleFileStream {
    databaseId: string;
    assetId: string;
    assetLabel?: string;
    /** The file's path in the asset. */
    filePath: string;
    sizeBytes: number;
    /** A presigned URL the API just issued. */
    firstUrl: string;
    /** Asks the API for a new presigned URL (an expired link). */
    requestUrl: () => Promise<string>;
    /**
     * Runs the plain browser download instead, when the stream turns out impossible after it started
     * (the bucket answers without a readable Content-Range, ETag or Range support, before any byte is
     * written). The stream's row is removed first, and the save dialog's file is discarded. Without it
     * the row fails with the reason.
     */
    onUnsupported?: () => void;
    /** "processed": an archive from the Processed Download Queue, not a file of the asset. */
    kind?: "processed";
}

/**
 * - `started`: the user chose where to save, and the download runs in the transfer queue.
 * - `cancelled`: the user closed the save dialog; nothing started.
 * - `unsupported`: this browser, or this bucket (found by a probe request), cannot do a Range
 *   download, or the save dialog could not open. Nothing was written; the caller keeps the plain download.
 */
export type SingleFileStreamResult = "started" | "cancelled" | "unsupported";

const baseName = (path: string) => path.replace(/^\/+/, "").split("/").pop() || "download";

/**
 * Single-file Download with the same streaming resume path as Download Folder (#2938). The save dialog
 * opens only after the bucket answered the Range and If-Match probe, so a fallback never leaves an empty
 * file the user chose. Authorization stays in the API: every link comes from the download API.
 */
export async function streamSingleFile(
    request: SingleFileStream,
    fetchImpl?: typeof fetch
): Promise<SingleFileStreamResult> {
    const picker = (window as any).showSaveFilePicker;
    if (!isRangeDownloadSupported() || typeof picker !== "function") return "unsupported";
    try {
        await probeCors(request.firstUrl, fetchImpl);
    } catch (error) {
        if (error instanceof RangeDownloadUnsupportedError) return "unsupported";
        throw error;
    }

    let handle: any;
    try {
        handle = await picker.call(window, { suggestedName: baseName(request.filePath) });
    } catch (error) {
        if ((error as any)?.name === "AbortError") return "cancelled";
        // No user activation left or the dialog is blocked: the plain download still works.
        return "unsupported";
    }
    const writable = await handle.createWritable();

    const tracked = getDownloadQueue().begin({
        databaseId: request.databaseId,
        assetId: request.assetId,
        assetLabel: request.assetLabel,
        fileName: request.filePath.replace(/^\/+/, ""),
        sizeBytes: request.sizeBytes,
        kind: request.kind,
        // Retry opens the save dialog again, from the click on Retry.
        retry: () => void retrySingle(request),
    });
    void (async () => {
        try {
            await tracked.acquire();
            let first: string | undefined = request.firstUrl;
            await rangeDownload({
                getUrl: async () => {
                    if (first) {
                        const url = first;
                        first = undefined;
                        return url;
                    }
                    return request.requestUrl();
                },
                writable,
                signal: tracked.signal,
                skipProbe: true,
                fetchImpl,
                onRetrying: () => tracked.retrying(),
                onProgress: (loaded, total) => tracked.progress(loaded, total),
            });
            tracked.succeed();
        } catch (error) {
            // rangeDownload aborts the writable itself; this covers a cancel while the item still queued
            try {
                await writable.abort?.();
            } catch {
                // already closed or aborted
            }
            if (tracked.cancelled) return;
            if (error instanceof RangeDownloadUnsupportedError && request.onUnsupported) {
                // Nothing was written: the bucket's CORS rule hides the range headers, or it ignores
                // Range. The browser downloads the file itself, as when the probe refuses it.
                tracked.fail(error.message);
                getDownloadQueue().dismiss(tracked.id);
                request.onUnsupported();
                return;
            }
            tracked.fail(
                error instanceof Error && error.message
                    ? error.message
                    : "The file could not be downloaded."
            );
        } finally {
            tracked.release();
        }
    })();
    return "started";
}

async function retrySingle(request: SingleFileStream): Promise<void> {
    try {
        const url = await request.requestUrl();
        await streamSingleFile({ ...request, firstUrl: url });
    } catch {
        // The API refused a new link; the download stays listed as failed until it is retried again.
    }
}
