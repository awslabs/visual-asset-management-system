/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useToast } from "../../features/orchestration/components/ToastProvider";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { onPresignedUrlCacheCleared } from "../../visualizerPlugin/core/presignedUrlCache";
import Synonyms from "../../synonyms";
import { readAssetsExcluded } from "./assetCoverage";
import type { AssetsExcluded } from "./assetCoverage";
import {
    DATA_CATALOG_BYTES_BUDGET_EXCEEDED,
    DATA_CATALOG_CONCURRENCY_LIMIT,
    cancelDataCatalogQuery,
    getDataCatalogQuery,
    startAssetDataCatalogQuery,
    startDatabaseDataCatalogQuery,
    type DataCatalogApiFailure,
} from "./api/assetDataCatalogAPIService";
import { nextPollDelayMs, DATA_CATALOG_SCOPE_TOO_LARGE, scopeTooLargeMessage } from "./constants";
import { DslSerializationError, toRequestBody } from "./dslTypes";
import type { DataCatalogQueryRequest } from "./dslTypes";

export type DataCatalogQueryPhase =
    | "idle"
    | "starting"
    | "running"
    | "succeeded"
    | "failed"
    | "cancelled"
    | "throttled"
    | "blocked";

export interface DataCatalogQueryState {
    phase: DataCatalogQueryPhase;
    queryId?: string;
    request?: DataCatalogQueryRequest;
    mode?: string;
    warnings: string[];
    dataScannedInBytes?: number;
    assetsIncluded?: number;
    assetsExcluded?: AssetsExcluded;
    /** The assets the caller may read that hold the table, when the API says. */
    assetsReadable?: number;
    error?: string;
    refreshError?: string;
    retryAt?: number;
    canRetry: boolean;
    /** Status reads stopped (query gone, access ended, or reads kept failing); Refresh reads again. */
    pollStopped?: boolean;
}

export const GENERIC_THROTTLE_MESSAGE = "Too many requests. Wait a moment, then try again.";
export const QUERY_START_OUTCOME_UNKNOWN_MESSAGE =
    "The query request got no reply, so a query may be running. It counts toward the concurrent-query limit until it ends. Wait a moment before running it again.";
/** The prefix of the history key; the signed-in user's id follows it. */
export const QUERY_HISTORY_STORAGE_KEY = "vams.assetDataCatalog.queryHistory";
export const QUERY_HISTORY_LIMIT = 20;
export const QUERY_GONE_MESSAGE = "This query is no longer available.";
export const QUERY_ACCESS_ENDED_MESSAGE = "You no longer have access to this query.";
export const POLL_FAILURE_WINDOW_MS = 5 * 60 * 1000;
export const POLL_FAILURE_WINDOW_MESSAGE =
    "The query status could not be read for 5 minutes. Check the connection, then select Refresh.";
const PERMANENT_FAILURES_BEFORE_STOP = 2;
export const CANCEL_DENIED_MESSAGE = "You do not have permission to cancel this query";
const QUERY_FAILED_MESSAGE = "The query failed.";

type Scope = { databaseId: string; assetId?: string };
export interface QueryHistoryEntry {
    queryId: string;
    scope: Scope;
    requestJson: string;
    startedAt: string;
}

const historyKey = (userId: string) => `${QUERY_HISTORY_STORAGE_KEY}.${userId}`;

/** The signed-in user's history for this browser session; nothing without a user id. */
export function readQueryHistory(userId: string | undefined): QueryHistoryEntry[] {
    if (!userId) return [];
    try {
        const parsed = JSON.parse(window.sessionStorage.getItem(historyKey(userId)) ?? "[]");
        return Array.isArray(parsed) ? parsed.slice(0, QUERY_HISTORY_LIMIT) : [];
    } catch {
        return [];
    }
}

function addQueryHistory(userId: string, entry: QueryHistoryEntry): void {
    try {
        const next = [
            entry,
            ...readQueryHistory(userId).filter((e) => e.queryId !== entry.queryId),
        ].slice(0, QUERY_HISTORY_LIMIT);
        window.sessionStorage.setItem(historyKey(userId), JSON.stringify(next));
    } catch {
        // Session storage may be unavailable or full; the history is a convenience.
    }
}

/** Removes every user's history. Runs on sign-out, with the core's cache clear. */
export function clearQueryHistory(): void {
    try {
        const doomed: string[] = [];
        for (let index = 0; index < window.sessionStorage.length; index++) {
            const key = window.sessionStorage.key(index);
            if (key && key.startsWith(QUERY_HISTORY_STORAGE_KEY)) doomed.push(key);
        }
        doomed.forEach((key) => window.sessionStorage.removeItem(key));
    } catch {
        // Nothing to clear when session storage is unavailable.
    }
}

// The core calls this listener on sign-out (clearStoredSession), as it does for the viewers' URLs.
onPresignedUrlCacheCleared(clearQueryHistory);

const IDLE: DataCatalogQueryState = { phase: "idle", warnings: [], canRetry: false };

export function useDataCatalogQuery(
    scope: Scope,
    options?: {
        /**
         * Whether a started query is added to the session's recent queries (default true). The
         * database page's own reads (the Assets included list) set it to false, so the user's
         * "Recent queries" holds only what the user ran.
         */
        recordHistory?: boolean;
    }
): {
    state: DataCatalogQueryState;
    start(request: DataCatalogQueryRequest): void;
    cancel(): void;
    retry(): void;
    refresh(): void;
} {
    const { notify } = useToast();
    const { userId } = useAllowedRoutes();
    const userIdRef = useRef(userId);
    userIdRef.current = userId;
    const [state, setState] = useState<DataCatalogQueryState>(IDLE);
    const stateRef = useRef(state);
    stateRef.current = state;
    const scopeRef = useRef(scope);
    scopeRef.current = scope;
    const recordHistoryRef = useRef(true);
    recordHistoryRef.current = options?.recordHistory !== false;
    const notifyRef = useRef(notify);
    notifyRef.current = notify;
    const controller = useRef<AbortController | null>(null);
    const runId = useRef(0);
    const pollSeq = useRef(0);
    const pollTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
    const retryTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
    const unmounted = useRef(false);
    const failures = useRef({ consecutive: 0, permanent: 0, since: 0 });
    const paused = useRef<{ id: number; queryId: string } | undefined>(undefined);

    const signal = (): AbortSignal => {
        if (!controller.current || controller.current.signal.aborted) {
            controller.current = new AbortController();
        }
        return controller.current.signal;
    };

    useEffect(() => {
        unmounted.current = false;
        return () => {
            unmounted.current = true;
            runId.current += 1;
            controller.current?.abort();
            clearTimeout(pollTimer.current);
            clearTimeout(retryTimer.current);
        };
    }, []);

    // Reads pause while the tab is hidden and resume at once when it is visible again.
    useEffect(() => {
        const onVisible = () => {
            if (document.visibilityState !== "visible" || !paused.current) return;
            const { id, queryId } = paused.current;
            paused.current = undefined;
            if (id === runId.current) poll(id, queryId, 0, 0);
        };
        document.addEventListener("visibilitychange", onVisible);
        return () => document.removeEventListener("visibilitychange", onVisible);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    const update = useCallback((patch: Partial<DataCatalogQueryState>) => {
        if (unmounted.current) return;
        setState((current) => ({ ...current, ...patch }));
    }, []);

    // A failure is announced once, by the panel's assertive live region. Only a start that got no
    // reply is also toasted: it asks the user to wait, and the toast stays until dismissed.
    const fail = (id: number, phase: "failed" | "blocked", text: string) => {
        if (id !== runId.current) return;
        update({ phase, error: text, canRetry: false });
        if (text === QUERY_START_OUTCOME_UNKNOWN_MESSAGE) {
            notifyRef.current("error", text, { duration: 0 });
        }
    };

    const stopPolling = (text: string) => {
        update({ error: text, refreshError: undefined, pollStopped: true });
    };

    /** Counts a failed status read and says whether polling goes on. */
    const onPollFailure = (failure: DataCatalogApiFailure): boolean => {
        const counts = failures.current;
        const now = Date.now();
        if (counts.consecutive === 0) counts.since = now;
        counts.consecutive += 1;
        if (failure.status === 404) {
            stopPolling(QUERY_GONE_MESSAGE);
            return false;
        }
        if (failure.status === 403 || failure.blocked) {
            counts.permanent += 1;
            if (counts.permanent >= PERMANENT_FAILURES_BEFORE_STOP) {
                stopPolling(failure.blocked ? failure.message : QUERY_ACCESS_ENDED_MESSAGE);
                return false;
            }
        } else {
            counts.permanent = 0;
        }
        if (now - counts.since >= POLL_FAILURE_WINDOW_MS) {
            stopPolling(POLL_FAILURE_WINDOW_MESSAGE);
            return false;
        }
        update({ refreshError: failure.message });
        return true;
    };

    const poll = (id: number, queryId: string, attempt: number, delay?: number) => {
        const wait = delay ?? nextPollDelayMs(attempt);
        clearTimeout(pollTimer.current);
        pollSeq.current += 1;
        const seq = pollSeq.current;
        pollTimer.current = setTimeout(async () => {
            if (document.visibilityState === "hidden") {
                paused.current = { id, queryId };
                return;
            }
            const sig = signal();
            const [ok, result] = await getDataCatalogQuery(queryId, { signal: sig });
            if (id !== runId.current || seq !== pollSeq.current || sig.aborted) return;
            if (!ok) {
                if (onPollFailure(result as DataCatalogApiFailure)) poll(id, queryId, attempt + 1);
                return;
            }
            failures.current = { consecutive: 0, permanent: 0, since: 0 };
            const patch: Partial<DataCatalogQueryState> = {
                refreshError: undefined,
                mode: result.mode,
                dataScannedInBytes: result.dataScannedInBytes ?? undefined,
                // The start warnings come with the query's job after its first read.
                ...(result.warnings && result.warnings.length > 0
                    ? { warnings: result.warnings }
                    : {}),
                // So do a logical-table query's asset counts (the job's progress).
                ...(typeof result.assetsIncluded === "number"
                    ? { assetsIncluded: result.assetsIncluded }
                    : {}),
                ...(result.assetsExcluded
                    ? { assetsExcluded: readAssetsExcluded(result.assetsExcluded) }
                    : {}),
                ...(typeof result.assetsReadable === "number"
                    ? { assetsReadable: result.assetsReadable }
                    : {}),
            };
            if (result.status === "SUCCEEDED") {
                update({ ...patch, phase: "succeeded" });
            } else if (result.status === "FAILED") {
                const text = result.message || QUERY_FAILED_MESSAGE;
                update({ ...patch, phase: "failed", error: text });
            } else if (result.status === "CANCELLED") {
                update({ ...patch, phase: "cancelled", error: result.message || undefined });
            } else {
                update({ ...patch, phase: "running" });
                poll(id, queryId, attempt + 1);
            }
        }, wait);
    };

    const startFailure = (id: number, failure: DataCatalogApiFailure) => {
        if (id !== runId.current) return;
        if (failure.unanswered) {
            fail(id, "failed", QUERY_START_OUTCOME_UNKNOWN_MESSAGE);
            return;
        }
        if (failure.blocked) {
            fail(id, "blocked", failure.message);
            return;
        }
        if (failure.status === 429) {
            const seconds = failure.retryAfterSeconds;
            let text = GENERIC_THROTTLE_MESSAGE;
            let retryAt: number | undefined;
            if (failure.code === DATA_CATALOG_CONCURRENCY_LIMIT) {
                const wait = seconds ?? 5;
                text = `Too many concurrent queries. Retry in ${wait} s.`;
                retryAt = Date.now() + wait * 1000;
            } else if (failure.code === DATA_CATALOG_BYTES_BUDGET_EXCEEDED) {
                text =
                    seconds === undefined
                        ? failure.message
                        : `${failure.message} The budget resets at ${new Date(
                              Date.now() + seconds * 1000
                          ).toLocaleTimeString()}.`;
                retryAt = seconds === undefined ? undefined : Date.now() + seconds * 1000;
            }
            update({ phase: "throttled", error: text, retryAt, canRetry: retryAt === undefined });
            if (retryAt !== undefined) {
                clearTimeout(retryTimer.current);
                retryTimer.current = setTimeout(
                    () => update({ canRetry: true }),
                    Math.max(0, retryAt - Date.now())
                );
            }
            return;
        }
        if (failure.code === DATA_CATALOG_SCOPE_TOO_LARGE) {
            fail(
                id,
                "failed",
                scopeTooLargeMessage(failure.maxAssetsPerSummary, failure.assetsInScope)
            );
            return;
        }
        if (failure.status === 403) {
            fail(
                id,
                "failed",
                `You do not have permission to query this ${
                    scopeRef.current.assetId ? Synonyms.asset : Synonyms.database
                }.`
            );
            return;
        }
        fail(id, "failed", failure.message);
    };

    const start = useCallback((request: DataCatalogQueryRequest) => {
        runId.current += 1;
        const id = runId.current;
        clearTimeout(pollTimer.current);
        clearTimeout(retryTimer.current);
        failures.current = { consecutive: 0, permanent: 0, since: 0 };
        paused.current = undefined;
        setState({ phase: "starting", request, warnings: [], canRetry: false });
        let body;
        let requestJson: string;
        try {
            body = toRequestBody(request);
            requestJson = JSON.stringify(body);
        } catch (error) {
            if (error instanceof DslSerializationError) {
                fail(id, "failed", error.message);
                return;
            }
            throw error;
        }
        const current = scopeRef.current;
        void (async () => {
            const [ok, result] = current.assetId
                ? await startAssetDataCatalogQuery(current.databaseId, current.assetId, body)
                : await startDatabaseDataCatalogQuery(current.databaseId, body);
            if (id !== runId.current) return;
            if (!ok) {
                startFailure(id, result as DataCatalogApiFailure);
                return;
            }
            if (userIdRef.current && recordHistoryRef.current) {
                addQueryHistory(userIdRef.current, {
                    queryId: result.queryId,
                    scope: { databaseId: current.databaseId, assetId: current.assetId },
                    requestJson,
                    startedAt: new Date().toISOString(),
                });
            }
            // A logical-table query's asset counts come with the job's reads (poll below); a start
            // answer that carries them is used as well.
            const counts = result as {
                assetsIncluded?: unknown;
                assetsExcluded?: unknown;
                assetsReadable?: unknown;
            };
            update({
                phase: "running",
                queryId: result.queryId,
                warnings: result.warnings ?? [],
                error: undefined,
                assetsIncluded:
                    typeof counts.assetsIncluded === "number" ? counts.assetsIncluded : undefined,
                assetsExcluded: readAssetsExcluded(counts.assetsExcluded),
                assetsReadable:
                    typeof counts.assetsReadable === "number" ? counts.assetsReadable : undefined,
            });
            poll(id, result.queryId, 0);
        })();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    const cancel = useCallback(() => {
        const queryId = stateRef.current.queryId;
        const id = runId.current;
        if (!queryId) return;
        void (async () => {
            const [ok, result] = await cancelDataCatalogQuery(queryId, { signal: signal() });
            if (id !== runId.current) return;
            if (ok) {
                poll(id, queryId, 0, 0);
                return;
            }
            const failure = result as DataCatalogApiFailure;
            const text =
                failure.blocked || failure.status !== 403 ? failure.message : CANCEL_DENIED_MESSAGE;
            update({ error: text });
        })();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    const retry = useCallback(() => {
        const request = stateRef.current.request;
        if (request) start(request);
    }, [start]);

    /** Reads the status again after polling stopped. */
    const refresh = useCallback(() => {
        const queryId = stateRef.current.queryId;
        if (!queryId) return;
        failures.current = { consecutive: 0, permanent: 0, since: 0 };
        update({ error: undefined, refreshError: undefined, pollStopped: false });
        poll(runId.current, queryId, 0, 0);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    return { state, start, cancel, retry, refresh };
}
