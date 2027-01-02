/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, renderHook } from "@testing-library/react";
import { NETWORK_FAILURE_MESSAGE } from "../../services/networkFailure";
import * as api from "./api/assetDataCatalogAPIService";
import {
    CANCEL_DENIED_MESSAGE,
    GENERIC_THROTTLE_MESSAGE,
    QUERY_HISTORY_LIMIT,
    QUERY_HISTORY_STORAGE_KEY,
    QUERY_START_OUTCOME_UNKNOWN_MESSAGE,
    POLL_FAILURE_WINDOW_MESSAGE,
    POLL_FAILURE_WINDOW_MS,
    QUERY_ACCESS_ENDED_MESSAGE,
    QUERY_GONE_MESSAGE,
    readQueryHistory,
    useDataCatalogQuery,
} from "./useDataCatalogQuery";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { clearPresignedUrlCache } from "../../visualizerPlugin/core/presignedUrlCache";
import type { DataCatalogQueryRequest } from "./dslTypes";

jest.mock("./api/assetDataCatalogAPIService", () => ({
    ...jest.requireActual("./api/assetDataCatalogAPIService"),
    startAssetDataCatalogQuery: jest.fn(),
    startDatabaseDataCatalogQuery: jest.fn(),
    getDataCatalogQuery: jest.fn(),
    cancelDataCatalogQuery: jest.fn(),
}));
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: jest.fn(),
}));
const mockRoutes = useAllowedRoutes as jest.Mock;
const mockNotify = jest.fn();
jest.mock("../../features/orchestration/components/ToastProvider", () => ({
    useToast: () => ({ notify: mockNotify }),
}));

const startAsset = api.startAssetDataCatalogQuery as jest.Mock;
const startDatabase = api.startDatabaseDataCatalogQuery as jest.Mock;
const getQuery = api.getDataCatalogQuery as jest.Mock;
const cancelQuery = api.cancelDataCatalogQuery as jest.Mock;

const request: DataCatalogQueryRequest = {
    table: "t",
    select: [{ kind: "column", ref: { column: "ts" } }],
    where: { kind: "cmp", ref: { column: "ts" }, op: "ge", literal: 1730000000123456789n },
};
const assetScope: { databaseId: string; assetId?: string } = { databaseId: "db1", assetId: "a1" };
const dbScope = { databaseId: "db1" };
const failure = (over: Record<string, unknown>) => [
    false,
    { message: "x", blocked: false, ...over },
];
const started = (extra: Record<string, unknown> = {}) => [
    true,
    { queryId: "q1", status: "QUEUED", warnings: [], ...extra },
];
const status = (s: string, extra: Record<string, unknown> = {}) => [
    true,
    { queryId: "q1", status: s, scope: {}, mode: "rows", createdAt: "", ...extra },
];

const flush = async (ms = 0) => {
    await act(async () => {
        jest.advanceTimersByTime(ms);
        await Promise.resolve();
        await Promise.resolve();
    });
};
const begin = async (scope = assetScope) => {
    const hook = renderHook(() => useDataCatalogQuery(scope));
    act(() => hook.result.current.start(request));
    await flush();
    return hook;
};

beforeEach(() => {
    jest.useFakeTimers();
    jest.clearAllMocks();
    window.sessionStorage.clear();
    mockRoutes.mockReturnValue({ userId: "u1" });
    startAsset.mockResolvedValue(started());
    startDatabase.mockResolvedValue(started());
    getQuery.mockResolvedValue(status("RUNNING"));
    cancelQuery.mockResolvedValue([true, { queryId: "q1", status: "CANCELLED" }]);
});
afterEach(() => jest.useRealTimers());

describe("useDataCatalogQuery", () => {
    test("starts A4 for an asset scope and A6 for a database scope with the serialised body", async () => {
        await begin(assetScope);
        expect(startAsset).toHaveBeenCalledWith("db1", "a1", expect.anything());
        const body = startAsset.mock.calls[0][2];
        expect(JSON.stringify(body)).toContain('"literal":1730000000123456789');
        await begin(dbScope);
        expect(startDatabase).toHaveBeenCalledWith("db1", expect.anything());
    });

    test("polls A7 at 1, 2, 4, 8, 10, 10 s until a terminal state", async () => {
        const { result } = await begin();
        const expected = [1000, 2000, 4000, 8000, 10000, 10000];
        for (let i = 0; i < expected.length; i++) {
            expect(getQuery).toHaveBeenCalledTimes(i);
            await flush(expected[i] - 1);
            expect(getQuery).toHaveBeenCalledTimes(i);
            await flush(1);
            expect(getQuery).toHaveBeenCalledTimes(i + 1);
        }
        getQuery.mockResolvedValue(status("SUCCEEDED", { dataScannedInBytes: 5 }));
        await flush(10000);
        expect(result.current.state.phase).toBe("succeeded");
        expect(result.current.state.dataScannedInBytes).toBe(5);
        const calls = getQuery.mock.calls.length;
        await flush(60000);
        expect(getQuery).toHaveBeenCalledTimes(calls);
    });

    test("keeps the asset counts of a logical-table query from the start answer, counts only", async () => {
        startDatabase.mockResolvedValue(
            started({
                assetsIncluded: 2,
                assetsExcluded: { schemaMismatch: 1, truncated: 3, ids: ["a9"] },
                assetsReadable: 7,
            })
        );
        const { result } = await begin(dbScope);
        expect(result.current.state.assetsIncluded).toBe(2);
        expect(result.current.state.assetsReadable).toBe(7);
        expect(result.current.state.assetsExcluded).toEqual({
            schemaMismatch: 1,
            noSuchTable: 0,
            outOfTimeRange: 0,
            unsupportedSource: 0,
            truncated: 3,
            tableNotRegistered: 0,
        });
        // The status route does not repeat them; they stay.
        getQuery.mockResolvedValue(status("SUCCEEDED", {}));
        await flush(1000);
        expect(result.current.state.phase).toBe("succeeded");
        expect(result.current.state.assetsIncluded).toBe(2);
    });

    test("a scope too large for one summary names the limit and how to narrow it, not the code", async () => {
        startDatabase.mockResolvedValue(
            failure({
                status: 400,
                code: "DATA_CATALOG_SCOPE_TOO_LARGE",
                message: "The query scope exceeds the maximum number of assets.",
            })
        );
        const { result } = await begin(dbScope);
        expect(result.current.state.phase).toBe("failed");
        expect(result.current.state.error).toContain("250");
        expect(result.current.state.error).toMatch(/shorter time range/);
        expect(result.current.state.error).not.toContain("DATA_CATALOG_SCOPE_TOO_LARGE");
    });

    test("the refusal's own numbers are used when the API sends them", async () => {
        startDatabase.mockResolvedValue(
            failure({
                status: 400,
                code: "DATA_CATALOG_SCOPE_TOO_LARGE",
                message: "x",
                maxAssetsPerSummary: 300,
                assetsInScope: 1200,
            })
        );
        const { result } = await begin(dbScope);
        expect(result.current.state.error).toContain("at most 300");
        expect(result.current.state.error).toContain("1,200");
    });

    test("unmounting aborts the poll in flight", async () => {
        const { unmount } = await begin();
        await flush(1000);
        const signal = getQuery.mock.calls[0][1].signal as AbortSignal;
        expect(signal.aborted).toBe(false);
        unmount();
        expect(signal.aborted).toBe(true);
        await flush(60000);
        expect(getQuery).toHaveBeenCalledTimes(1);
    });

    test.each([
        ["A4", assetScope],
        ["A6", dbScope],
    ])("a start that got no reply says the outcome is unknown (%s)", async (_name, scope) => {
        const unanswered = failure({ message: NETWORK_FAILURE_MESSAGE, unanswered: true });
        startAsset.mockResolvedValue(unanswered);
        startDatabase.mockResolvedValue(unanswered);
        const { result } = await begin(scope);
        expect(result.current.state.phase).toBe("failed");
        expect(result.current.state.error).toBe(QUERY_START_OUTCOME_UNKNOWN_MESSAGE);
        expect(readQueryHistory("u1")).toEqual([]);
        await flush(60000);
        expect(getQuery).not.toHaveBeenCalled();
        expect(mockNotify).toHaveBeenCalledWith("error", QUERY_START_OUTCOME_UNKNOWN_MESSAGE, {
            duration: 0,
        });
    });

    test("a failed poll keeps the last answer and keeps polling", async () => {
        const { result } = await begin();
        getQuery.mockResolvedValueOnce(failure({ status: 503, message: "Service unavailable" }));
        await flush(1000);
        expect(result.current.state.phase).toBe("running");
        expect(result.current.state.refreshError).toBe("Service unavailable");
        getQuery.mockResolvedValue(status("SUCCEEDED"));
        await flush(2000);
        expect(result.current.state.phase).toBe("succeeded");
        expect(result.current.state.refreshError).toBeUndefined();
    });

    test("a failed poll with no reply is a refresh failure, not an unknown outcome", async () => {
        const { result } = await begin();
        getQuery.mockResolvedValueOnce(
            failure({ message: NETWORK_FAILURE_MESSAGE, unanswered: true })
        );
        await flush(1000);
        expect(result.current.state.phase).toBe("running");
        expect(result.current.state.refreshError).toBe(NETWORK_FAILURE_MESSAGE);
    });

    test("a start refused for a disconnected bucket shows the API's message", async () => {
        const message = "The storage bucket of this asset is not connected.";
        startAsset.mockResolvedValue(failure({ status: 409, message }));
        const { result } = await begin();
        expect(result.current.state).toMatchObject({ phase: "failed", error: message });
    });

    test("failures are announced and a throttle is not", async () => {
        startAsset.mockResolvedValue(failure({ status: 400, message: "Bad" }));
        await begin();
        // The panel's live region announces it; no second channel for an ordinary failure.
        expect(mockNotify).not.toHaveBeenCalled();
        mockNotify.mockClear();
        startAsset.mockResolvedValue(
            failure({ status: 429, code: api.DATA_CATALOG_CONCURRENCY_LIMIT })
        );
        await begin();
        expect(mockNotify).not.toHaveBeenCalled();
    });

    test("the concurrency limit shows its text and enables Retry after 5 s", async () => {
        startAsset.mockResolvedValue(
            failure({ status: 429, code: api.DATA_CATALOG_CONCURRENCY_LIMIT })
        );
        const { result } = await begin();
        expect(result.current.state).toMatchObject({
            phase: "throttled",
            error: "Too many concurrent queries. Retry in 5 s.",
            canRetry: false,
        });
        await flush(4999);
        expect(result.current.state.canRetry).toBe(false);
        await flush(1);
        expect(result.current.state.canRetry).toBe(true);
        startAsset.mockResolvedValue(started());
        act(() => result.current.retry());
        await flush();
        expect(result.current.state.phase).toBe("running");
    });

    test("the bytes budget shows the API message and the local reset time", async () => {
        jest.setSystemTime(new Date("2026-12-15T10:00:00Z"));
        startAsset.mockResolvedValue(
            failure({
                status: 429,
                code: api.DATA_CATALOG_BYTES_BUDGET_EXCEEDED,
                message: "Budget used up.",
                retryAfterSeconds: 1800,
            })
        );
        const { result } = await begin();
        expect(result.current.state.error).toBe(
            `Budget used up. The budget resets at ${new Date(
                Date.now() + 1_800_000
            ).toLocaleTimeString()}.`
        );
        expect(result.current.state.canRetry).toBe(false);
    });

    test("a 429 without a data catalog code shows the generic message", async () => {
        startAsset.mockResolvedValue(failure({ status: 429 }));
        const { result } = await begin();
        expect(result.current.state).toMatchObject({
            phase: "throttled",
            error: GENERIC_THROTTLE_MESSAGE,
            canRetry: true,
        });
    });

    test("a WAF block shows the block message with its request id", async () => {
        const message = "Request blocked by the deployment's AWS WAF web ACL (request ID r-1)";
        startAsset.mockResolvedValue(
            failure({ status: 403, blocked: true, requestId: "r-1", message })
        );
        const { result } = await begin();
        expect(result.current.state).toMatchObject({ phase: "blocked", error: message });
    });

    test("a 403 start shows the permission sentence", async () => {
        startAsset.mockResolvedValue(failure({ status: 403 }));
        const { result } = await begin();
        expect(result.current.state.error).toBe("You do not have permission to query this asset.");
        startDatabase.mockResolvedValue(failure({ status: 403 }));
        const db = await begin(dbScope);
        expect(db.result.current.state.error).toBe(
            "You do not have permission to query this database."
        );
    });

    test("a quarantined asset's start shows the API's refusal", async () => {
        const Q = "Asset is quarantined and cannot be queried";
        startAsset.mockResolvedValue(failure({ status: 400, message: Q }));
        const { result } = await begin();
        expect(result.current.state).toMatchObject({ phase: "failed", error: Q });
    });

    test("keeps the start response's warnings", async () => {
        startDatabase.mockResolvedValue(started({ warnings: ["excluded:quarantined"] }));
        const { result } = await begin(dbScope);
        getQuery.mockResolvedValue(status("SUCCEEDED"));
        await flush(1000);
        expect(result.current.state.warnings).toEqual(["excluded:quarantined"]);
    });

    test("a FAILED query shows the A7 message", async () => {
        const { result } = await begin();
        getQuery.mockResolvedValue(
            status("FAILED", {
                code: "DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED",
                message: "The query exceeded the bytes-scanned limit.",
            })
        );
        await flush(1000);
        expect(result.current.state).toMatchObject({
            phase: "failed",
            error: "The query exceeded the bytes-scanned limit.",
        });
    });

    test("a CANCELLED query keeps the runtime-cap message", async () => {
        const { result } = await begin();
        getQuery.mockResolvedValue(
            status("CANCELLED", { message: "The query exceeded the maximum runtime." })
        );
        await flush(1000);
        expect(result.current.state).toMatchObject({
            phase: "cancelled",
            error: "The query exceeded the maximum runtime.",
        });
    });

    test("cancel calls A7 DELETE with the hook's signal; a 403 shows the permission sentence", async () => {
        const { result } = await begin();
        cancelQuery.mockResolvedValue(failure({ status: 403 }));
        act(() => result.current.cancel());
        await flush();
        expect(cancelQuery).toHaveBeenCalledWith("q1", { signal: expect.any(AbortSignal) });
        expect(result.current.state.error).toBe(CANCEL_DENIED_MESSAGE);
        expect(mockNotify).not.toHaveBeenCalled();
    });

    test("a WAF block on cancel shows the block message, not the permission sentence", async () => {
        const { result } = await begin();
        const message = "Request blocked by the deployment's AWS WAF web ACL (request ID r-1)";
        cancelQuery.mockResolvedValue(
            failure({ status: 403, blocked: true, requestId: "r-1", message })
        );
        act(() => result.current.cancel());
        await flush();
        expect(result.current.state.error).toBe(message);
    });

    test("a cancelled query is read again at once", async () => {
        const { result } = await begin();
        getQuery.mockResolvedValue(status("CANCELLED"));
        act(() => result.current.cancel());
        await flush();
        await flush(0);
        expect(result.current.state.phase).toBe("cancelled");
    });

    test("history keeps the 20 newest queries of this session, newest first", async () => {
        const { result } = renderHook(() => useDataCatalogQuery(assetScope));
        for (let i = 0; i < 22; i++) {
            startAsset.mockResolvedValue(started({ queryId: `q${i}` }));
            act(() => result.current.start(request));
            await flush();
        }
        const history = readQueryHistory("u1");
        expect(history).toHaveLength(QUERY_HISTORY_LIMIT);
        expect(history[0].queryId).toBe("q21");
        expect(history[19].queryId).toBe("q2");
        expect(window.sessionStorage.getItem(`${QUERY_HISTORY_STORAGE_KEY}.u1`)).toContain(
            "1730000000123456789"
        );
        expect(window.localStorage.getItem(`${QUERY_HISTORY_STORAGE_KEY}.u1`)).toBeNull();
        expect(readQueryHistory("u2")).toEqual([]);
        expect(readQueryHistory(undefined)).toEqual([]);
    });

    test("sign-out clears every user's history (the core's cache-clear listener)", async () => {
        await begin();
        window.sessionStorage.setItem(`${QUERY_HISTORY_STORAGE_KEY}.u2`, "[]");
        window.sessionStorage.setItem("unrelated", "keep");
        expect(readQueryHistory("u1")).toHaveLength(1);
        clearPresignedUrlCache();
        expect(readQueryHistory("u1")).toEqual([]);
        expect(window.sessionStorage.getItem(`${QUERY_HISTORY_STORAGE_KEY}.u2`)).toBeNull();
        expect(window.sessionStorage.getItem("unrelated")).toBe("keep");
    });

    test("no history is kept while the signed-in user is unknown", async () => {
        mockRoutes.mockReturnValue({ userId: undefined });
        await begin();
        expect(window.sessionStorage.length).toBe(0);
    });

    describe("a status read that keeps failing", () => {
        const gone = failure({ status: 404, message: "Not found" });

        test("stops at once on 404 with a Refresh action, and Refresh reads again", async () => {
            const { result } = await begin();
            getQuery.mockResolvedValue(gone);
            await flush(1000);
            expect(result.current.state).toMatchObject({
                pollStopped: true,
                error: QUERY_GONE_MESSAGE,
            });
            await flush(60000);
            expect(getQuery).toHaveBeenCalledTimes(1);
            getQuery.mockResolvedValue(status("SUCCEEDED"));
            act(() => result.current.refresh());
            await flush();
            expect(result.current.state.phase).toBe("succeeded");
            expect(result.current.state.pollStopped).toBe(false);
            expect(result.current.state.error).toBeUndefined();
        });

        test("stops on a second consecutive 403, not on the first", async () => {
            const { result } = await begin();
            getQuery.mockResolvedValue(failure({ status: 403, message: "Forbidden" }));
            await flush(1000);
            expect(result.current.state.pollStopped).toBeUndefined();
            expect(result.current.state.refreshError).toBe("Forbidden");
            await flush(2000);
            expect(result.current.state).toMatchObject({
                pollStopped: true,
                error: QUERY_ACCESS_ENDED_MESSAGE,
            });
            await flush(60000);
            expect(getQuery).toHaveBeenCalledTimes(2);
        });

        test("a success between two 403s resets the count", async () => {
            const { result } = await begin();
            getQuery.mockResolvedValueOnce(failure({ status: 403 }));
            await flush(1000);
            getQuery.mockResolvedValueOnce(status("RUNNING"));
            await flush(2000);
            getQuery.mockResolvedValueOnce(failure({ status: 403 }));
            await flush(4000);
            expect(result.current.state.pollStopped).toBeUndefined();
        });

        test("stops on a second consecutive WAF block with its message", async () => {
            const message = "Request blocked by the deployment's AWS WAF web ACL (request ID r-1)";
            const { result } = await begin();
            getQuery.mockResolvedValue(failure({ status: 403, blocked: true, message }));
            await flush(1000);
            await flush(2000);
            expect(result.current.state).toMatchObject({ pollStopped: true, error: message });
        });

        test("stops after about 5 minutes of other failures", async () => {
            const { result } = await begin();
            getQuery.mockResolvedValue(failure({ status: 503, message: "Service unavailable" }));
            for (let elapsed = 0; elapsed < POLL_FAILURE_WINDOW_MS - 20000; elapsed += 1000) {
                await flush(1000);
            }
            expect(result.current.state.pollStopped).toBeUndefined();
            expect(result.current.state.refreshError).toBe("Service unavailable");
            for (let elapsed = 0; elapsed < 40000; elapsed += 1000) await flush(1000);
            expect(result.current.state).toMatchObject({
                pollStopped: true,
                error: POLL_FAILURE_WINDOW_MESSAGE,
            });
            const calls = getQuery.mock.calls.length;
            await flush(120000);
            expect(getQuery).toHaveBeenCalledTimes(calls);
        });
    });

    describe("a hidden tab", () => {
        const setVisibility = (value: "hidden" | "visible") => {
            Object.defineProperty(document, "visibilityState", { value, configurable: true });
            document.dispatchEvent(new Event("visibilitychange"));
        };
        afterEach(() => setVisibility("visible"));

        test("pauses status reads and resumes when the tab is visible", async () => {
            await begin();
            setVisibility("hidden");
            await flush(60000);
            expect(getQuery).not.toHaveBeenCalled();
            setVisibility("visible");
            await flush();
            expect(getQuery).toHaveBeenCalledTimes(1);
        });
    });
});
