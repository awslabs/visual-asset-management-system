/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, renderHook } from "@testing-library/react";
import {
    getDataCatalogQuery,
    getDataCatalogQueryResults,
    startDatabaseDataCatalogQuery,
} from "./api/assetDataCatalogAPIService";
import { QUERY_HISTORY_STORAGE_KEY } from "./useDataCatalogQuery";
import { useIncludedAssets } from "./useIncludedAssets";

jest.mock("./api/assetDataCatalogAPIService", () => ({
    ...jest.requireActual("./api/assetDataCatalogAPIService"),
    startDatabaseDataCatalogQuery: jest.fn(),
    getDataCatalogQuery: jest.fn(),
    getDataCatalogQueryResults: jest.fn(),
}));
jest.mock("../../features/orchestration/components/ToastProvider", () => ({
    useToast: () => ({ notify: jest.fn() }),
}));
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ userId: "u1" }),
}));

const start = startDatabaseDataCatalogQuery as jest.Mock;
const status = getDataCatalogQuery as jest.Mock;
const results = getDataCatalogQueryResults as jest.Mock;

const flush = async (ms = 1500) => {
    await act(async () => {
        await jest.advanceTimersByTimeAsync(ms);
    });
};

beforeEach(() => {
    jest.useFakeTimers();
    jest.resetAllMocks();
    window.sessionStorage.clear();
    let n = 0;
    start.mockImplementation(async () => [
        true,
        { queryId: `q${++n}`, status: "QUEUED", warnings: [] },
    ]);
    status.mockImplementation(async (queryId: string) => [
        true,
        { queryId, status: "SUCCEEDED", scope: {}, createdAt: "t" },
    ]);
    results.mockImplementation(async (queryId: string) =>
        queryId === "q1"
            ? [
                  true,
                  {
                      columns: [
                          { name: "asset_id" },
                          { name: "file_count" },
                          { name: "last_cataloged" },
                      ],
                      rows: [["a1", 5, "2026-12-01T00:00:00Z"]],
                      truncated: false,
                      warnings: [],
                  },
              ]
            : [
                  true,
                  {
                      columns: [{ name: "asset_id" }, { name: "format" }, { name: "table_names" }],
                      rows: [
                          ["a1", "csv", '["data"]'],
                          ["a1", "csv", '["data"]'],
                          ["a1", "other", "[]"],
                      ],
                      truncated: false,
                      warnings: [],
                  },
              ]
    );
});
afterEach(() => jest.useRealTimers());

test("does nothing until load is called", async () => {
    const { result } = renderHook(() => useIncludedAssets("db1"));
    await flush();
    expect(start).not.toHaveBeenCalled();
    expect(result.current.phase).toBe("idle");
});

test("runs the totals, then the per-file table_names read, and merges them without touching the recent queries", async () => {
    const { result } = renderHook(() => useIncludedAssets("db1"));
    act(() => result.current.load());
    await flush(1500);
    await flush(1500);
    await flush(1500);
    expect(start).toHaveBeenCalledTimes(2);
    expect(result.current.phase).toBe("ready");
    expect(result.current.assets).toEqual([
        {
            assetId: "a1",
            fileCount: 5,
            tableFileCount: 2,
            tableFormats: ["csv"],
            lastCataloged: "2026-12-01T00:00:00Z",
        },
    ]);
    expect(window.sessionStorage.getItem(QUERY_HISTORY_STORAGE_KEY + ":u1")).toBeNull();
    expect(JSON.stringify(Object.entries(window.sessionStorage))).not.toContain("q1");
});

test("a failed formats query still gives the list", async () => {
    start.mockReset();
    let n = 0;
    start.mockImplementation(async () =>
        ++n === 1
            ? [true, { queryId: "q1", status: "QUEUED", warnings: [] }]
            : [false, { status: 500, message: "boom", blocked: false }]
    );
    const { result } = renderHook(() => useIncludedAssets("db1"));
    act(() => result.current.load());
    await flush(1500);
    await flush(1500);
    await flush(1500);
    expect(result.current.phase).toBe("ready");
    expect(result.current.formatsMissing).toBe(true);
    expect(result.current.assets[0].tableFormats).toEqual([]);
});

test("a refused first query ends in failed with its message", async () => {
    start.mockReset();
    start.mockResolvedValue([false, { status: 403, message: "Forbidden", blocked: false }]);
    const { result } = renderHook(() => useIncludedAssets("db1"));
    act(() => result.current.load());
    await flush(1500);
    expect(result.current.phase).toBe("failed");
    expect(result.current.error).toBeTruthy();
});
