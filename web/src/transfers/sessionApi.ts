/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient } from "../services/apiClient";
import type { CompletionMode, SessionLimits } from "./types";
import { DEFAULT_LIMITS } from "./types";
import { ApiPacer, pacedCall } from "./pacing";

/** Every call of the queue goes through this pacer, so the queue never outruns the server's rate. */
export const apiPacer = new ApiPacer();
const paced = <T>(call: () => Promise<T>): Promise<T> => pacedCall(apiPacer, call);

/** Every call opts in to pausing on a dead session, so a sign-in lapse never redirects mid-transfer. */
const OPTIONS = { pauseOnSignIn: true, retryUnavailable: 2 } as const;

export interface CreateSessionResponse {
    sessionId: string;
    expiresAt: string;
    partSizeBytes: number;
    completionMode: CompletionMode;
    limits?: Partial<SessionLimits>;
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
}

export interface RegisterResult {
    relativeKey: string;
    clientFileId?: string;
    fileId?: string;
    status: "registered" | "exists" | "rejected" | "conflict" | "limit" | "notAttempted" | "error";
    reason?: string;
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

export interface FileView {
    fileId: string;
    relativeKey: string;
    sizeBytes: number;
    partCount: number;
    partSizeBytes: number;
    state: string;
    error?: { code: string; message: string };
}

export interface FileCompleteResult {
    fileId: string;
    status: string;
    state?: string;
    httpStatus?: number;
    missingParts?: number;
}

export function limitsFrom(response?: Partial<SessionLimits>): SessionLimits {
    return { ...DEFAULT_LIMITS, ...(response ?? {}) };
}

const base = (sessionId: string) => `uploads/sessions/${encodeURIComponent(sessionId)}`;

export const sessionApi = {
    create(body: {
        databaseId: string;
        assetId: string;
        completionMode: CompletionMode;
        clientRequestId: string;
    }): Promise<CreateSessionResponse> {
        return paced(() => apiClient.post("uploads/sessions", { body, ...OPTIONS }));
    },

    get(sessionId: string): Promise<SessionView> {
        return paced(() => apiClient.get(base(sessionId), OPTIONS));
    },

    registerFiles(
        sessionId: string,
        files: { relativeKey: string; sizeBytes: number; contentType?: string }[]
    ): Promise<{ files: RegisterResult[]; registered: number }> {
        return paced(() =>
            apiClient.post(`${base(sessionId)}/files`, { body: { files }, ...OPTIONS })
        );
    },

    listFiles(
        sessionId: string,
        nextToken?: string
    ): Promise<{ files: FileView[]; status: string; nextToken?: string }> {
        return paced(() =>
            apiClient.get(`${base(sessionId)}/files`, {
                ...OPTIONS,
                queryStringParameters: nextToken ? { nextToken } : {},
            })
        );
    },

    partUrls(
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
    ): Promise<PartUrlsResponse> {
        return paced(() =>
            apiClient.post(`${base(sessionId)}/files/${encodeURIComponent(fileId)}/parts/urls`, {
                body: request,
                signal,
                ...OPTIONS,
            })
        );
    },

    /** Part URLs for several files in one call: `files` are `{ fileId, partNumbers }`. */
    partUrlsForFiles(
        sessionId: string,
        files: { fileId: string; partNumbers?: number[]; missing?: boolean }[],
        signal?: AbortSignal
    ): Promise<PartUrlsForFilesResponse> {
        return paced(() =>
            apiClient.post(`${base(sessionId)}/parts/urls`, { body: { files }, signal, ...OPTIONS })
        );
    },

    completeFile(sessionId: string, fileId: string): Promise<FileCompleteResult> {
        return paced(() =>
            apiClient.post(`${base(sessionId)}/files/${encodeURIComponent(fileId)}/complete`, {
                body: {},
                ...OPTIONS,
            })
        );
    },

    completeFiles(sessionId: string, fileIds: string[]): Promise<{ files: FileCompleteResult[] }> {
        return paced(() =>
            apiClient.post(`${base(sessionId)}/files/complete`, {
                body: { fileIds },
                ...OPTIONS,
            })
        );
    },

    completeSession(sessionId: string, skipFailed: boolean): Promise<{ status: string }> {
        return paced(() =>
            apiClient.post(`${base(sessionId)}/complete`, { body: { skipFailed }, ...OPTIONS })
        );
    },

    skipFile(sessionId: string, fileId: string): Promise<{ state: string }> {
        return paced(() =>
            apiClient.post(`${base(sessionId)}/files/${encodeURIComponent(fileId)}/skip`, {
                body: {},
                ...OPTIONS,
            })
        );
    },

    cancel(sessionId: string): Promise<{ status: string }> {
        return paced(() => apiClient.post(`${base(sessionId)}/cancel`, { body: {}, ...OPTIONS }));
    },
};

export type SessionApi = typeof sessionApi;
