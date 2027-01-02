/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Why a file is being fetched through the download or stream API (usage metrics, #3103).
 *
 * - `standard`: a real user download action (download button, bulk download, zip, shared link). Counted.
 * - `viewer`: a viewer reading the file or a stream of it. Counted separately as a viewer download, deduplicated.
 * - `preview`: a thumbnail, preview modal or any other "look at the file" fetch that is not a viewer. Not counted.
 *
 * The API decides what is counted; this only tells it why the file is read. A caller that does not
 * know must name `standard` explicitly, so a new call site cannot leave the choice out silently:
 * `downloadAsset` and the stream URL builder take the context as a required argument.
 */
export type DownloadContext = "standard" | "viewer" | "preview";

export const DOWNLOAD_CONTEXTS: readonly DownloadContext[] = ["standard", "viewer", "preview"];

/** The request body field for a context. `standard` is the API default and is never sent. */
export function downloadContextBody(context: DownloadContext): {
    downloadContext?: DownloadContext;
} {
    return context === "standard" ? {} : { downloadContext: context };
}

/** The stream URL with its `downloadContext` query parameter (omitted for `standard`). */
export function withDownloadContextQuery(url: string, context: DownloadContext): string {
    if (context === "standard") return url;
    const separator = url.includes("?") ? "&" : "?";
    return `${url}${separator}downloadContext=${encodeURIComponent(context)}`;
}

/** The stream route prefix of one asset, `{api}database/{db}/assets/{id}/download/stream/`. */
export function fileStreamPrefix(apiBase: string, databaseId: string, assetId: string): string {
    return `${apiBase}database/${databaseId}/assets/${encodeURIComponent(
        assetId
    )}/download/stream/`;
}

/**
 * The stream route URL of one file, `{api}database/{db}/assets/{id}/download/stream/{key}`, with the
 * optional version pin and the download context. The one place a web component builds this URL.
 *
 * @param fileKey the file's key; each segment is encoded and the slashes are kept
 * @param query   `assetVersionId` wins over `versionId`; only one is sent
 */
export function buildFileStreamUrl(args: {
    apiBase: string;
    databaseId: string;
    assetId: string;
    fileKey: string;
    downloadContext: DownloadContext;
    assetVersionId?: string;
    versionId?: string;
}): string {
    const encodedKey = args.fileKey
        .split("/")
        .map((segment) => encodeURIComponent(segment))
        .join("/");
    let url = `${fileStreamPrefix(args.apiBase, args.databaseId, args.assetId)}${encodedKey}`;
    if (args.assetVersionId) {
        url += `?assetVersionId=${encodeURIComponent(args.assetVersionId)}`;
    } else if (args.versionId) {
        url += `?versionId=${encodeURIComponent(args.versionId)}`;
    }
    return withDownloadContextQuery(url, args.downloadContext);
}
