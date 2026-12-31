/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { getZipDownloadUrl } from "../../services/APIService";
import { startBrowserDownload } from "../../transfers/browserDownload";
import { streamSingleFile } from "../../transfers/singleFileDownload";
import type { ZipDownloadJob } from "./zipDownloads";

/**
 * Downloads a ready archive of the Processed Download Queue through the transfer download queue (owner
 * 2026-12-31), the same path as a file's Download (#2938): it shows under Active downloads on the
 * Transfers page and in the top-bar panel, with progress, Cancel and Retry, and picks up after a dropped
 * connection or an expired link where the browser and bucket allow it. Otherwise the browser downloads it
 * itself and the queue lists it as handed to the browser.
 *
 * Every link comes from the existing download-URL call for this job, so the API decides access and
 * records it each time; nothing about permission is kept here. A job that expired or was deleted makes
 * that call fail, and the row shows the API's message.
 */
export async function queueArchiveDownload(
    job: ZipDownloadJob,
    firstUrl: string,
    archiveFileName?: string
): Promise<void> {
    const name = archiveFileName || job.archiveFileName;
    const requestUrl = async (): Promise<string> => {
        const result: any = await getZipDownloadUrl({
            databaseId: job.databaseId,
            assetId: job.assetId,
            requestId: job.requestId,
        });
        if (!Array.isArray(result) || result[0] !== true || !result[1]?.url) {
            throw new Error(
                (Array.isArray(result) && typeof result[1] === "string" && result[1]) ||
                    "The download link could not be created."
            );
        }
        return result[1].url as string;
    };
    const common = {
        databaseId: job.databaseId,
        assetId: job.assetId,
        assetLabel: job.assetName || undefined,
        filePath: name,
        sizeBytes: job.archiveSizeBytes ?? 0,
        requestUrl,
        kind: "processed" as const,
    };
    // A stream that starts and then finds the range headers unreadable (an older auxiliary bucket CORS
    // rule) hands the archive to the browser with a fresh link, instead of failing.
    const fallBack = () =>
        void requestUrl()
            .then((url) => startBrowserDownload({ ...common, url, downloadName: name }))
            .catch(() => startBrowserDownload({ ...common, url: firstUrl, downloadName: name }));
    let streamed: "started" | "cancelled" | "unsupported" = "unsupported";
    try {
        streamed = await streamSingleFile({ ...common, firstUrl, onUnsupported: fallBack });
    } catch {
        // The probe could not reach the bucket: the browser's own download still works.
        streamed = "unsupported";
    }
    if (streamed !== "unsupported") return;
    startBrowserDownload({ ...common, url: firstUrl, downloadName: name });
}
