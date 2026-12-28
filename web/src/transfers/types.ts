/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** Every state the transfer queue shows. The copy for each lives in copy.ts. */
export type TransferState =
    | "queued"
    | "preparing"
    | "active"
    | "retrying"
    | "paused"
    | "offline"
    | "needsFiles"
    | "signInRequired"
    | "finalizing"
    | "succeeded"
    | "failed"
    | "cancelled"
    | "expired";

export const TERMINAL_STATES: readonly TransferState[] = [
    "succeeded",
    "failed",
    "cancelled",
    "expired",
];

export type CompletionMode = "autoMove" | "holdUntilComplete";

/** The file's progress as the queue tracks it. The API's file states are mapped onto these. */
export type TransferFileState =
    | "pending"
    | "uploading"
    | "uploaded"
    | "done"
    | "failed"
    | "skipped"
    | "changed";

/** One file of a transfer. Nothing here is a URL or a token. */
export interface TransferFile {
    relativeKey: string;
    sizeBytes: number;
    /** Last-modified time at selection, used to match a re-selected file. */
    lastModified: number;
    contentType?: string;
    fileId?: string;
    partCount?: number;
    partSizeBytes?: number;
    state: TransferFileState;
    /** Parts the server holds or this tab has sent. Display only. */
    partsDone: number;
    bytesDone: number;
    /** A reason the user can act on. Never carries a URL. */
    error?: string;
    /** The file's size, time or content changed since the upload started. It stays Failed; the row offers Upload again. */
    changed?: boolean;
    /** A hash of the first and last MiB at selection (see fingerprint.ts). Never file bytes. Absent on items stored before it existed. */
    fingerprint?: string;
    /** The server's notices for the file (#1528): it is stored, and VAMS does not index or auto-process it. */
    notices?: { code: string; segment?: string }[];
}

export interface TransferItem {
    /** Local id. It is also the create request's clientRequestId, so a repeated create returns the same session. */
    id: string;
    userId: string;
    sessionId?: string;
    databaseId: string;
    assetId: string;
    /** What the panel calls the target, when the surface knows a name. */
    assetLabel?: string;
    completionMode: CompletionMode;
    state: TransferState;
    createdAt: number;
    /** Epoch milliseconds. The item is purged at this time. */
    expiresAt?: number;
    files: TransferFile[];
    /** From the API only. Resume and Cancel are enabled from these and nothing else. */
    canResume: boolean;
    canAbort: boolean;
    /** A cause the user can act on, set with the failed, expired and retrying states. */
    message?: string;
    /** The surface asked to finish without failed files. */
    skipFailed?: boolean;
    /**
     * Set on a row for an open session this browser does not hold (started in the CLI or in another
     * browser). The numbers come from the API's session list. The row keeps no files until the user
     * chooses them, and it is never stored in this browser until then.
     */
    remote?: RemoteSessionInfo;
}

/** What the API's session list says about a session this browser does not hold. */
export interface RemoteSessionInfo {
    fileCount: number;
    /** Files the server already has (uploaded or done). */
    filesDone: number;
    totalBytes: number;
}

export interface TransferSnapshot {
    items: TransferItem[];
    /** Items that are not finished. */
    activeCount: number;
    /** Bytes sent over bytes declared for unfinished items, 0 to 100. */
    aggregatePercent: number;
    /** Bytes declared and sent for unfinished items, so a combined percent can weigh uploads and downloads. */
    openBytesTotal?: number;
    openBytesDone?: number;
    /** True while any item waits for the user (sign-in, files). */
    needsAttention: boolean;
}

/** The limits the create call advertises, with the fallbacks used when a field is absent. */
export interface SessionLimits {
    maxFilesPerRegisterCall: number;
    maxUrlsPerCall: number;
    maxFilesPerBatchComplete: number;
    clientRequestsPerSecond: number;
    maxFilesPerSession: number;
}

export const DEFAULT_LIMITS: SessionLimits = {
    maxFilesPerRegisterCall: 100,
    maxUrlsPerCall: 500,
    maxFilesPerBatchComplete: 100,
    clientRequestsPerSecond: 5,
    maxFilesPerSession: 10000,
};

/** A file a surface hands to the queue. The bytes are read from `getFile` when a part is sent. */
export interface FileSource {
    relativeKey: string;
    sizeBytes: number;
    lastModified: number;
    contentType?: string;
    getFile: () => Promise<Blob>;
}

export interface EnqueueRequest {
    databaseId: string;
    assetId: string;
    assetLabel?: string;
    files: FileSource[];
    completionMode?: CompletionMode;
}

/** The answer to a hand-over: the queue took the files, or the surface keeps its own upload path. */
export type EnqueueResult =
    | { kind: "queued"; id: string }
    | { kind: "legacy"; reason: "disabled" | "denied" | "unavailable" };
