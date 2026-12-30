/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Usage metrics service calls (#3103): tuple results, the routes and methods, and the words of a
 * refused favorite change. The database and file listings send `includeMetrics` only when asked.
 */

import {
    ASSET_NOT_FOUND_MESSAGE,
    FAVORITES_BUSY_MESSAGE,
    FAVORITES_FAILED_MESSAGE,
    METRICS_FAILED_MESSAGE,
    favoriteFailureMessage,
    fetchAssetMetrics,
    setAssetFavorite,
} from "./UsageMetricsService";
import { fetchAllDatabases, fetchAssetS3FilesPage } from "./APIService";
import { FAVORITES_OFF_MESSAGE } from "../common/constants/usageMetricsLabels";
import { ApiError, apiClient } from "./apiClient";

jest.mock("./apiClient", () => {
    class ApiError extends Error {
        status: number;
        body: any;
        constructor(message: string, status: number, body?: any) {
            super(message);
            this.status = status;
            this.body = body;
        }
    }
    return {
        ApiError,
        isRequestBlocked: () => false,
        NETWORK_FAILURE_MESSAGE: "network",
        isNetworkFailure: () => false,
        apiClient: { get: jest.fn(), put: jest.fn(), del: jest.fn(), post: jest.fn() },
    };
});

const get = apiClient.get as jest.Mock;
const put = apiClient.put as jest.Mock;
const del = apiClient.del as jest.Mock;

beforeEach(() => {
    jest.clearAllMocks();
    jest.spyOn(console, "log").mockImplementation(() => {});
});

describe("fetchAssetMetrics", () => {
    it("returns the counters and the caller's own favorite flag", async () => {
        get.mockResolvedValue({ metrics: { dl: { count: 3 } }, isFavorite: true });
        const result = await fetchAssetMetrics({ databaseId: "d b", assetId: "a1" });
        expect(get.mock.calls[0][0]).toBe("database/d%20b/assets/a1/metrics");
        expect(result).toEqual([true, { metrics: { dl: { count: 3 } }, isFavorite: true }]);
    });

    it("reads a null or missing flag as unknown, never as not a favorite", async () => {
        get.mockResolvedValue({ metrics: {}, isFavorite: null });
        expect((await fetchAssetMetrics({ databaseId: "d", assetId: "a" }))[1]).toMatchObject({
            isFavorite: null,
        });
        get.mockResolvedValue({ metrics: {} });
        expect((await fetchAssetMetrics({ databaseId: "d", assetId: "a" }))[1]).toMatchObject({
            isFavorite: null,
        });
        get.mockResolvedValue({ metrics: {}, isFavorite: false });
        expect((await fetchAssetMetrics({ databaseId: "d", assetId: "a" }))[1]).toMatchObject({
            isFavorite: false,
        });
    });

    it("fails with the status and never returns zeros for a failed read", async () => {
        get.mockRejectedValue(new ApiError("x", 500, { message: "boom" }));
        expect(await fetchAssetMetrics({ databaseId: "d", assetId: "a" })).toEqual([
            false,
            "boom",
            500,
        ]);
        get.mockResolvedValue({ nothing: true });
        expect(await fetchAssetMetrics({ databaseId: "d", assetId: "a" })).toEqual([
            false,
            METRICS_FAILED_MESSAGE,
        ]);
    });
});

describe("setAssetFavorite", () => {
    it("adds with PUT and removes with DELETE on the favorite route", async () => {
        put.mockResolvedValue({ isFavorite: true, changed: true });
        del.mockResolvedValue({ isFavorite: false, changed: true });
        expect(await setAssetFavorite({ databaseId: "d", assetId: "a", favorite: true })).toEqual([
            true,
            { isFavorite: true, changed: true },
        ]);
        expect(put.mock.calls[0][0]).toBe("database/d/assets/a/favorite");
        await setAssetFavorite({ databaseId: "d", assetId: "a", favorite: false });
        expect(del.mock.calls[0][0]).toBe("database/d/assets/a/favorite");
    });

    it("returns the status of a refusal", async () => {
        put.mockRejectedValue(
            new ApiError("limit", 409, { message: "You have reached the limit" })
        );
        expect(await setAssetFavorite({ databaseId: "d", assetId: "a", favorite: true })).toEqual([
            false,
            "You have reached the limit",
            409,
        ]);
    });
});

describe("favoriteFailureMessage", () => {
    it("words the cap with the API's text, a busy answer, the switch off and a missing asset", () => {
        expect(favoriteFailureMessage("You have reached the limit of 5000 favorites.", 409)).toBe(
            "You have reached the limit of 5000 favorites."
        );
        expect(favoriteFailureMessage("anything", 429)).toBe(FAVORITES_BUSY_MESSAGE);
        expect(favoriteFailureMessage("Not found", 404)).toBe(FAVORITES_OFF_MESSAGE);
        expect(favoriteFailureMessage("Asset not found", 404)).toBe(ASSET_NOT_FOUND_MESSAGE);
        expect(favoriteFailureMessage("", 500)).toBe(FAVORITES_FAILED_MESSAGE);
    });
});

describe("includeMetrics is sent only when asked", () => {
    it("the database list", async () => {
        get.mockResolvedValue({ Items: [] });
        await fetchAllDatabases();
        expect(get).toHaveBeenLastCalledWith("database", {});
        await fetchAllDatabases({ includeMetrics: true });
        expect(get).toHaveBeenLastCalledWith("database", {
            queryStringParameters: { includeMetrics: "true" },
        });
    });

    it("the file listing", async () => {
        get.mockResolvedValue({ items: [] });
        await fetchAssetS3FilesPage({ databaseId: "d", assetId: "a" });
        expect(get.mock.calls[0][1].queryStringParameters).not.toHaveProperty("includeMetrics");
        await fetchAssetS3FilesPage({ databaseId: "d", assetId: "a", includeMetrics: true });
        expect(get.mock.calls[1][1].queryStringParameters.includeMetrics).toBe("true");
    });
});
