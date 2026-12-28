/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    NOTICE_RESERVED_FOLDER,
    PANEL_COPY,
    RESERVED_FOLDER_COPY,
    displayPath,
} from "../../transfers/copy";
import type { TransferItem } from "../../transfers/types";

/** One file an upload could not add, with the reason the user reads. */
export interface FailedFileEntry {
    path: string;
    reason: string;
}

/** The failed files of a queue item, in the order the upload holds them. */
export function failedFilesOf(item: TransferItem): FailedFileEntry[] {
    return item.files
        .filter((file) => file.state === "failed")
        .map((file) => ({
            path: displayPath(file.relativeKey),
            reason: file.error || PANEL_COPY.failedFallback,
        }));
}

/** The files of an item stored in folders named like system data, with the folder as the reason (#1528). */
export function reservedFolderFilesOf(item: TransferItem): FailedFileEntry[] {
    return item.files.flatMap((file) =>
        (file.notices ?? [])
            .filter((notice) => notice.code === NOTICE_RESERVED_FOLDER)
            .map((notice) => ({
                path: displayPath(file.relativeKey),
                reason: RESERVED_FOLDER_COPY.reason(notice.segment ?? ""),
            }))
    );
}

/** The folder names of those files, one per file. */
export function reservedFolderSegmentsOf(item: TransferItem): string[] {
    return item.files.flatMap((file) =>
        (file.notices ?? [])
            .filter((notice) => notice.code === NOTICE_RESERVED_FOLDER)
            .map((notice) => notice.segment ?? "")
    );
}

/** The entries whose path or reason holds the search text, ignoring case. */
export function filterFailedFiles(entries: FailedFileEntry[], text: string): FailedFileEntry[] {
    const needle = text.trim().toLowerCase();
    if (!needle) return entries;
    return entries.filter(
        (entry) =>
            entry.path.toLowerCase().includes(needle) || entry.reason.toLowerCase().includes(needle)
    );
}

/** A CSV field: quoted, with quotes doubled; a leading formula character is neutralised. */
function csvField(value: string): string {
    const safe = /^[=+\-@\t\r]/.test(value) ? `'${value}` : value;
    return `"${safe.replace(/"/g, '""')}"`;
}

/** The list as CSV with a header row. */
export function failedFilesCsv(entries: FailedFileEntry[]): string {
    const rows = entries.map((entry) => `${csvField(entry.path)},${csvField(entry.reason)}`);
    return ["path,reason", ...rows].join("\r\n") + "\r\n";
}

/** The list as plain text, one "path: reason" line per file (what Copy list puts on the clipboard). */
export function failedFilesText(entries: FailedFileEntry[]): string {
    return entries.map((entry) => `${entry.path}: ${entry.reason}`).join("\n");
}

/** Start a browser download of `content` under `fileName`. */
export function downloadText(content: string, fileName: string, type: string): void {
    const blob = new Blob([content], { type });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = fileName;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 0);
}
