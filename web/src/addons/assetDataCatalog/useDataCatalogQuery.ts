/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useToast } from "../../features/orchestration/components/ToastProvider";
import Synonyms from "../../synonyms";
import {
    DATA_CATALOG_BYTES_BUDGET_EXCEEDED,
    DATA_CATALOG_CONCURRENCY_LIMIT,
    cancelDataCatalogQuery,
    getDataCatalogQuery,
    startAssetDataCatalogQuery,
    startDatabaseDataCatalogQuery,
    type DataCatalogApiFailure,
} from "./api/assetDataCatalogAPIService";
import { nextPollDelayMs } from "./constants";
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
    error?: string;
    refreshError?: string;
    retryAt?: number;
    canRetry: boolean;
}

export const GENERIC_THROTTLE_MESSAGE = "Too many requests. Wait a moment, then try again.";
export const QUERY_START_OUTCOME_UNKNOWN_MESSAGE =
    "The query request got no reply, so a query may be running. It counts toward the concurrent-query limit until it ends. Wait a moment before running it again.";
export const QUERY_HISTORY_STORAGE_KEY = "vams.assetDataCatalog.queryHistory";
export const QUERY_HISTORY_LIMIT = 20;
export const CANCEL_DENIED_MESSAGE = "You do not have permission to cancel this query";
const QUERY_FAILED_MESSAGE = "The query failed.";

type Scope = { databaseId: string; assetId?: string };
export interface QueryHistoryEntry {
    queryId: string;
    scope: Scope;
    requestJson: string;
    startedAt: string;
}

export function readQueryHistory(): QueryHistoryEntry[] {
    try {
        const parsed = JSON.parse(window.sessionStorage.getItem(QUERY_HISTORY_STORAGE_KEY) ?? "[]");
        return Array.isArray(parsed) ? parsed.slice(0, QUERY_HISTORY_LIMIT) : [];
    } catch {
        return [];
    }
}

function addQueryHistory(entry: QueryHistoryEntry): void {
    try {
        const next = [
            entry,
            ...readQueryHistory().filter((e) => e.queryId !== entry.queryId),
        ].slice(0, QUERY_HISTORY_LIMIT);
        window.sessionStorage.setItem(QUERY_HISTORY_STORAGE_KEY, JSON.stringify(next));
    } catch {
        // Session storage may be unavailable or full; the history is a convenience.
    }
}

const IDLE: DataCatalogQueryState = { phase: "idle", warnings: [], canRetry: false };

export function useDataCatalogQuery(scope: Scope): {
    state: DataCatalogQueryState;
    start(request: DataCatalogQueryRequest): void;
    cancel(): void;
    retry(): void;
} {
    const { notify } = useToast();
    const [state, setState] = useState<DataCatalogQueryState>(IDLE);
    const stateRef = useRef(state);
    stateRef.current = state;
    const scopeRef = useRef(scope);
    scopeRef.current = scope;
    const notifyRef = useRef(notify);
    notifyRef.current = notify;
    const controller = useRef<AbortController | null>(null);
    const runId = useRef(0);
    const pollSeq = useRef(0);
    const pollTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
    const retryTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
    const unmounted = useRef(false);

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

    const update = useCallback((patch: Partial<DataCatalogQueryState>) => {
        if (unmounted.current) return;
        setState((current) => ({ ...current, ...patch }));
    }, []);

    const announce = (text: string) => notifyRef.current("error", text, { duration: 0 });

    const fail = (id: number, phase: "failed" | "blocked", text: string) => {
        if (id !== runId.current) return;
        update({ phase, error: text, canRetry: false });
        announce(text);
    };

    const poll = (id: number, queryId: string, attempt: number, delay?: number) => {
        const wait = delay ?? nextPollDelayMs(attempt);
        clearTimeout(pollTimer.current);
        pollSeq.current += 1;
        const seq = pollSeq.current;
        pollTimer.current = setTimeout(async () => {
            const sig = signal();
            const [ok, result] = await getDataCatalogQuery(queryId, { signal: sig });
            if (id !== runId.current || seq !== pollSeq.current || sig.aborted) return;
            if (!ok) {
                update({ refreshError: (result as DataCatalogApiFailure).message });
                poll(id, queryId, attempt + 1);
                return;
            }
            const patch: Partial<DataCatalogQueryState> = {
                refreshError: undefined,
                mode: result.mode,
                dataScannedInBytes: result.dataScannedInBytes ?? undefined,
            };
            if (result.status === "SUCCEEDED") {
                update({ ...patch, phase: "succeeded" });
            } else if (result.status === "FAILED") {
                const text = result.message || QUERY_FAILED_MESSAGE;
                update({ ...patch, phase: "failed", error: text });
                announce(text);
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
            addQueryHistory({
                queryId: result.queryId,
                scope: { databaseId: current.databaseId, assetId: current.assetId },
                requestJson,
                startedAt: new Date().toISOString(),
            });
            update({
                phase: "running",
                queryId: result.queryId,
                warnings: result.warnings ?? [],
                error: undefined,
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
            announce(text);
        })();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    const retry = useCallback(() => {
        const request = stateRef.current.request;
        if (request) start(request);
    }, [start]);

    return { state, start, cancel, retry };
}
