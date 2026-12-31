/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { getDownloadQueue } from "./downloads";

export interface BrowserDownload {
    databaseId: string;
    assetId: string;
    assetLabel?: string;
    /** The file's path in the asset. */
    filePath: string;
    sizeBytes: number;
    /** A presigned URL the API just issued. */
    url: string;
    /** Asks the API for a new presigned URL; Retry uses it. */
    requestUrl: () => Promise<string>;
    /** "processed": an archive from the Processed Download Queue, not a file of the asset. */
    kind?: "processed";
    /** The name the browser saves the file under (the link's download attribute). */
    downloadName?: string;
}

/**
 * The plain download (#2938): used when the browser has no File System Access API (Safari, Firefox) or the
 * bucket refuses Range and If-Match. The browser performs it, so the queue lists one row that says so and
 * cannot show progress. Authorization stays in the API: the link came from the download API, and Retry
 * asks for a new one.
 */
export function startBrowserDownload(request: BrowserDownload): void {
    const link = document.createElement("a");
    link.href = request.url;
    if (request.downloadName) link.download = request.downloadName;
    link.rel = "noopener";
    link.click();
    const queue = getDownloadQueue();
    const id: string = queue.recordHandoff({
        databaseId: request.databaseId,
        assetId: request.assetId,
        assetLabel: request.assetLabel,
        fileName: request.filePath.replace(/^\/+/, ""),
        sizeBytes: request.sizeBytes,
        kind: request.kind,
        retry: () => {
            queue.setHandoffMessage(id, undefined);
            request
                .requestUrl()
                .then((url) => {
                    queue.dismiss(id);
                    startBrowserDownload({ ...request, url });
                })
                .catch((error) => {
                    // The API refused a new link: the row stays and shows the reason; Retry works again.
                    queue.setHandoffMessage(
                        id,
                        error instanceof Error && error.message
                            ? error.message
                            : "The download link could not be renewed."
                    );
                });
        },
    });
}
