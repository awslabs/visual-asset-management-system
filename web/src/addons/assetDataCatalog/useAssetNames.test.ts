/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, renderHook, waitFor } from "@testing-library/react";
import { fetchAssetWithStatus } from "../../services/APIService";
import { ASSET_NAME_CONCURRENCY, useAssetNames } from "./useAssetNames";

jest.mock("../../services/APIService", () => ({ fetchAssetWithStatus: jest.fn() }));
const mockFetch = fetchAssetWithStatus as jest.Mock;

beforeEach(() => jest.resetAllMocks());

test("resolves names, and keeps the id for a 403, a 404 and a failed read", async () => {
    mockFetch.mockImplementation(async ({ assetId }: { assetId: string }) => {
        if (assetId === "ok") return [true, { assetName: "Robot arm" }];
        if (assetId === "denied") return [false, "denied", 403];
        if (assetId === "gone") return [false, "not found", 404];
        throw new Error("network");
    });
    const { result } = renderHook(() => useAssetNames("db1"));
    act(() => result.current.request(["ok", "denied", "gone", "boom"]));
    await waitFor(() => expect(Object.keys(result.current.names)).toHaveLength(4));
    expect(result.current.names.ok.name).toBe("Robot arm");
    expect(result.current.names.denied.name).toBeUndefined();
    expect(result.current.names.gone.name).toBeUndefined();
    expect(result.current.names.boom.name).toBeUndefined();
});

test("asks once per id and never more than the concurrency at a time", async () => {
    let running = 0;
    let peak = 0;
    mockFetch.mockImplementation(async () => {
        running += 1;
        peak = Math.max(peak, running);
        await new Promise((resolve) => setTimeout(resolve, 5));
        running -= 1;
        return [true, { assetName: "n" }];
    });
    const { result } = renderHook(() => useAssetNames("db1"));
    const ids = Array.from({ length: 10 }, (_, i) => `a${i}`);
    act(() => result.current.request(ids));
    act(() => result.current.request(ids));
    await waitFor(() => expect(Object.keys(result.current.names)).toHaveLength(10));
    expect(mockFetch).toHaveBeenCalledTimes(10);
    expect(peak).toBeLessThanOrEqual(ASSET_NAME_CONCURRENCY);
});
