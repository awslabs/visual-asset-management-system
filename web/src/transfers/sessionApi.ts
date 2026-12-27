/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    cancelUploadSession,
    completeUploadFile,
    completeUploadFiles,
    completeUploadSession,
    createUploadSession,
    getUploadPartUrls,
    getUploadPartUrlsForFiles,
    getUploadSession,
    listUploadSessionFiles,
    listUploadSessions,
    registerUploadFiles,
    skipUploadFile,
} from "../services/UploadSessionService";
import type { UploadSessionResult } from "../services/UploadSessionService";
import type { SessionLimits } from "./types";
import { DEFAULT_LIMITS } from "./types";
import { SESSION_CREATE_BOUND } from "../common/constants/transfers";
import { ApiPacer, pacedCall, type PacedCallOptions } from "./pacing";

export type {
    CreateSessionResponse,
    FileCompleteResult,
    FileView,
    PartUrl,
    PartUrlsForFilesResponse,
    PartUrlsResponse,
    RegisterResult,
    SessionView,
} from "../services/UploadSessionService";

/**
 * The engine's view of the upload session service. The calls live in `services/UploadSessionService.ts`
 * (web Rule 3, `[boolean, data]` tuples); this adapter adds the pacing and hands the engine the value
 * or throws the original error, so the engine keeps classifying a failure by its status, body and type.
 */

/** Every call of the queue goes through this pacer, so the queue never outruns the server's rate. */
export const apiPacer = new ApiPacer();

async function run<T>(
    call: () => Promise<UploadSessionResult<T>>,
    options: PacedCallOptions = {}
): Promise<T> {
    const result = await pacedCall(
        apiPacer,
        async () => {
            const answer = await call();
            // A failed tuple is thrown inside the pacer so a 429 or 503 still slows it down.
            if (answer[0] === false) {
                throw answer[3] instanceof Error ? answer[3] : new Error(answer[1]);
            }
            return answer[1];
        },
        options
    );
    return result;
}

export function limitsFrom(response?: Partial<SessionLimits>): SessionLimits {
    return { ...DEFAULT_LIMITS, ...(response ?? {}) };
}

export const sessionApi = {
    // The create is bounded (a few attempts, about ten seconds): the page that asked says "Creating..."
    // and the asset is already there, so a server that stays unavailable must end the wait with a reason.
    create: (body: Parameters<typeof createUploadSession>[0]) =>
        run(() => createUploadSession(body, { retryUnavailable: 0 }), {
            bound: SESSION_CREATE_BOUND,
        }),
    list: (query?: Parameters<typeof listUploadSessions>[0]) =>
        run(() => listUploadSessions(query)),
    get: (sessionId: string) => run(() => getUploadSession(sessionId)),
    registerFiles: (sessionId: string, files: Parameters<typeof registerUploadFiles>[1]) =>
        run(() => registerUploadFiles(sessionId, files)),
    listFiles: (sessionId: string, nextToken?: string) =>
        run(() => listUploadSessionFiles(sessionId, nextToken)),
    partUrls: (
        sessionId: string,
        fileId: string,
        request: Parameters<typeof getUploadPartUrls>[2],
        signal?: AbortSignal
    ) => run(() => getUploadPartUrls(sessionId, fileId, request, signal)),
    /** Part URLs for several files in one call: `files` are `{ fileId, partNumbers }`. */
    partUrlsForFiles: (
        sessionId: string,
        files: Parameters<typeof getUploadPartUrlsForFiles>[1],
        signal?: AbortSignal
    ) => run(() => getUploadPartUrlsForFiles(sessionId, files, signal)),
    completeFile: (sessionId: string, fileId: string) =>
        run(() => completeUploadFile(sessionId, fileId)),
    completeFiles: (sessionId: string, fileIds: string[]) =>
        run(() => completeUploadFiles(sessionId, fileIds)),
    completeSession: (sessionId: string, skipFailed: boolean) =>
        run(() => completeUploadSession(sessionId, skipFailed)),
    skipFile: (sessionId: string, fileId: string) => run(() => skipUploadFile(sessionId, fileId)),
    cancel: (sessionId: string) => run(() => cancelUploadSession(sessionId)),
};

export type SessionApi = typeof sessionApi;
