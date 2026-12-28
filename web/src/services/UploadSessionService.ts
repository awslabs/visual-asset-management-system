/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient } from "./apiClient";
import { requestFailureMessage, writeFailureMessage } from "./networkFailure";

/**
 * Upload session calls (#1528): create a session, register files, sign parts, complete, skip and cancel.
 * Every function returns the `[boolean, data]` tuple of web/CLAUDE.md section 4.1. A failure is
 * `[false, message, status?, cause?]`: `status` is the HTTP status when the API answered, and `cause` is
 * the original thrown error, so the transfer engine keeps classifying a failure by its status, body and
 * abort type. The pacing and retry wrapper that spaces these calls lives in `src/transfers`.
 */

export type UploadCompletionMode = "autoMove" | "holdUntilComplete";

export interface UploadSessionLimits {
    maxFilesPerRegisterCall: number;
    maxUrlsPerCall: number;
    maxFilesPerBatchComplete: number;
    clientRequestsPerSecond: number;
    maxFilesPerSession: number;
}

export interface CreateSessionResponse {
    sessionId: string;
    expiresAt: string;
    partSizeBytes: number;
    completionMode: UploadCompletionMode;
    limits?: Partial<UploadSessionLimits>;
    canResume: boolean;
    canAbort: boolean;
}

export interface SessionView {
    uploadId: string;
    status: string;
    expiresAt: string;
    fileCount: number;
    canResume: boolean;
    canAbort: boolean;
    databaseId?: string;
    assetId?: string;
    completionMode?: UploadCompletionMode;
    createdAt?: string;
    totalBytesDeclared?: number;
    /** File counts by state, when the session has any. */
    counters?: {
        filesUploaded?: number;
        filesDone?: number;
        filesFailed?: number;
        filesSkipped?: number;
    };
}

export interface RegisterResult {
    relativeKey: string;
    clientFileId?: string;
    fileId?: string;
    status: "registered" | "exists" | "rejected" | "conflict" | "limit" | "notAttempted" | "error";
    reason?: string;
    /** The reserved folder name in the path, with reason `reservedPath`. */
    segment?: string;
    /** What VAMS does not do with a stored file (#1528), for example a folder named like system data. */
    notices?: FileNotice[];
    partCount?: number;
    partSizeBytes?: number;
    state?: string;
}

export interface PartUrl {
    partNumber: number;
    url: string;
    contentLength: number;
}

export interface PartUrlsResponse {
    fileId: string;
    urls: PartUrl[];
    partCount: number;
    partSizeBytes: number;
    partsPresent?: number;
    truncated?: boolean;
    remainingPartNumbers?: number[];
    nextToken?: string;
}

export interface PartUrlsForFilesResponse {
    files: {
        fileId: string;
        urls?: PartUrl[];
        partSizeBytes?: number;
        truncated?: boolean;
        nextToken?: string;
        partsPresent?: number;
        error?: string;
    }[];
    pending?: { fileId: string; reason: string }[];
    expiresInSeconds?: number;
}

/** A notice the server attached to a file it accepted. It names a folder, never a key. */
export interface FileNotice {
    code: string;
    segment?: string;
}

export interface FileView {
    fileId: string;
    relativeKey: string;
    sizeBytes: number;
    partCount: number;
    partSizeBytes: number;
    state: string;
    notices?: FileNotice[];
    error?: { code: string; message: string };
}

export interface FileCompleteResult {
    fileId: string;
    status: string;
    state?: string;
    httpStatus?: number;
    missingParts?: number;
}

export type UploadSessionResult<T> = [true, T] | [false, string, number?, unknown?];

/** Every call opts in to pausing on a dead session, so a sign-in lapse never redirects mid-transfer. */
const OPTIONS = { pauseOnSignIn: true, retryUnavailable: 2 } as const;

const base = (sessionId: string) => `uploads/sessions/${encodeURIComponent(sessionId)}`;

function statusOf(error: any): number | undefined {
    return typeof error?.status === "number" ? error.status : undefined;
}

async function read<T>(fallback: string, call: () => Promise<T>): Promise<UploadSessionResult<T>> {
    try {
        return [true, await call()];
    } catch (error: any) {
        console.log(fallback, error?.message);
        return [false, requestFailureMessage(error, fallback), statusOf(error), error];
    }
}

async function write<T>(fallback: string, call: () => Promise<T>): Promise<UploadSessionResult<T>> {
    try {
        return [true, await call()];
    } catch (error: any) {
        console.log(fallback, error?.message);
        return [false, writeFailureMessage(error, fallback), statusOf(error), error];
    }
}

export const createUploadSession = (
    body: {
        databaseId: string;
        assetId: string;
        completionMode: UploadCompletionMode;
        clientRequestId: string;
    },
    /** `retryUnavailable: 0` leaves every retry to the caller's own bound (the queue's create). */
    options: { retryUnavailable?: number } = {}
) =>
    write<CreateSessionResponse>("The upload session could not be created", () =>
        apiClient.post("uploads/sessions", { body, ...OPTIONS, ...options })
    );

/**
 * One page of the caller's own upload sessions, newest first, optionally for one asset or one status.
 * The caller follows `nextToken` until it is absent.
 */
export const listUploadSessions = (
    query: {
        databaseId?: string;
        assetId?: string;
        pageSize?: number;
        status?: string;
        nextToken?: string;
    } = {}
) =>
    read<{ sessions: (SessionView & Record<string, any>)[]; nextToken?: string }>(
        "The upload sessions could not be listed",
        () =>
            apiClient.get("uploads/sessions", {
                ...OPTIONS,
                queryStringParameters: {
                    ...(query.databaseId ? { databaseId: query.databaseId } : {}),
                    ...(query.assetId ? { assetId: query.assetId } : {}),
                    ...(query.pageSize ? { pageSize: String(query.pageSize) } : {}),
                    ...(query.status ? { status: query.status } : {}),
                    ...(query.nextToken ? { nextToken: query.nextToken } : {}),
                },
            })
    );

export const getUploadSession = (sessionId: string) =>
    read<SessionView>("The upload session could not be read", () =>
        apiClient.get(base(sessionId), OPTIONS)
    );

export const registerUploadFiles = (
    sessionId: string,
    files: { relativeKey: string; sizeBytes: number; contentType?: string }[]
) =>
    write<{ files: RegisterResult[]; registered: number }>(
        "The files could not be registered",
        () => apiClient.post(`${base(sessionId)}/files`, { body: { files }, ...OPTIONS })
    );

/** One page of a session's files. The caller follows `nextToken` until it is absent. */
export const listUploadSessionFiles = (sessionId: string, nextToken?: string) =>
    read<{ files: FileView[]; status: string; nextToken?: string }>(
        "The upload files could not be listed",
        () =>
            apiClient.get(`${base(sessionId)}/files`, {
                ...OPTIONS,
                queryStringParameters: nextToken ? { nextToken } : {},
            })
    );

export const getUploadPartUrls = (
    sessionId: string,
    fileId: string,
    request: {
        partNumbers?: number[];
        fromPart?: number;
        count?: number;
        missing?: boolean;
        nextToken?: string;
    },
    signal?: AbortSignal
) =>
    write<PartUrlsResponse>("The part addresses could not be fetched", () =>
        apiClient.post(`${base(sessionId)}/files/${encodeURIComponent(fileId)}/parts/urls`, {
            body: request,
            signal,
            ...OPTIONS,
        })
    );

/** Part URLs for several files in one call: `files` are `{ fileId, partNumbers }`. */
export const getUploadPartUrlsForFiles = (
    sessionId: string,
    files: { fileId: string; partNumbers?: number[]; missing?: boolean }[],
    signal?: AbortSignal
) =>
    write<PartUrlsForFilesResponse>("The part addresses could not be fetched", () =>
        apiClient.post(`${base(sessionId)}/parts/urls`, { body: { files }, signal, ...OPTIONS })
    );

export const completeUploadFile = (sessionId: string, fileId: string) =>
    write<FileCompleteResult>("The file could not be completed", () =>
        apiClient.post(`${base(sessionId)}/files/${encodeURIComponent(fileId)}/complete`, {
            body: {},
            ...OPTIONS,
        })
    );

export const completeUploadFiles = (sessionId: string, fileIds: string[]) =>
    write<{ files: FileCompleteResult[] }>("The files could not be completed", () =>
        apiClient.post(`${base(sessionId)}/files/complete`, { body: { fileIds }, ...OPTIONS })
    );

export const completeUploadSession = (sessionId: string, skipFailed: boolean) =>
    write<{ status: string }>("The upload could not be completed", () =>
        apiClient.post(`${base(sessionId)}/complete`, { body: { skipFailed }, ...OPTIONS })
    );

export const skipUploadFile = (sessionId: string, fileId: string) =>
    write<{ state: string }>("The file could not be skipped", () =>
        apiClient.post(`${base(sessionId)}/files/${encodeURIComponent(fileId)}/skip`, {
            body: {},
            ...OPTIONS,
        })
    );

export const cancelUploadSession = (sessionId: string) =>
    write<{ status: string }>("The upload could not be cancelled", () =>
        apiClient.post(`${base(sessionId)}/cancel`, { body: {}, ...OPTIONS })
    );
