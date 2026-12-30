/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset list fetchers with favoritesOnly and includeMetrics (#3103): every page is followed until
 * NextToken is absent (a favorites page can be short or even empty while a token is present), the two
 * parameters go in the query only when asked, and a 404 is read as "usage metrics off" only when its
 * body is the switch-off answer, never for an unknown database or any other 404.
 */

import { fetchAllAssets, fetchDatabaseAssets } from "./APIService";
import { apiClient, ApiError } from "./apiClient";
import { FAVORITES_OFF_MESSAGE } from "../common/constants/usageMetricsLabels";

jest.mock("./apiClient", () => {
    class MockApiError extends Error {
        status: number;
        body: any;
        constructor(message: string, status: number, body?: any) {
            super(message);
            this.name = "ApiError";
            this.status = status;
            this.body = body;
        }
    }
    return {
        ApiError: MockApiError,
        apiClient: { get: jest.fn() },
    };
});

const mockGet = apiClient.get as jest.Mock;

beforeEach(() => {
    jest.clearAllMocks();
    jest.spyOn(console, "log").mockImplementation(() => undefined);
});

describe.each([
    ["fetchAllAssets", (o: any) => fetchAllAssets(o), "assets"],
    [
        "fetchDatabaseAssets",
        (o: any) => fetchDatabaseAssets({ databaseId: "db1", ...o }),
        "database/db1/assets",
    ],
])("%s with favoritesOnly", (_name, fetcher, path) => {
    it("follows NextToken across short and empty pages until it is absent", async () => {
        // The fetcher reuses one query object across pages, so each call's query is copied when made.
        const queries: any[] = [];
        const pages = [
            { Items: [{ assetId: "a1" }], NextToken: "t1" },
            { Items: [], NextToken: "t2" },
            { Items: [{ assetId: "a2" }], NextToken: "t3" },
            { Items: [] },
        ];
        mockGet.mockImplementation(async (_path: string, init: any) => {
            queries.push({ ...init.queryStringParameters });
            return pages[queries.length - 1];
        });
        const result = await fetcher({ favoritesOnly: true, includeMetrics: true });
        expect(result.map((a: any) => a.assetId)).toEqual(["a1", "a2"]);
        expect(mockGet).toHaveBeenCalledTimes(4);
        expect(mockGet.mock.calls[0][0]).toBe(path);
        expect(queries.map((q) => q.startingToken)).toEqual([undefined, "t1", "t2", "t3"]);
        // Every page of one listing asks the same question, as the token is bound to the query.
        for (const q of queries) {
            expect(q.favoritesOnly).toBe("true");
            expect(q.includeMetrics).toBe("true");
        }
    });

    it("sends neither parameter unless asked", async () => {
        mockGet.mockResolvedValue({ Items: [] });
        await fetcher({});
        const q = mockGet.mock.calls[0][1].queryStringParameters;
        expect(q.favoritesOnly).toBeUndefined();
        expect(q.includeMetrics).toBeUndefined();
    });

    it("reads the switch-off answer (404 with the body 'Not found') as favorites off", async () => {
        mockGet.mockRejectedValue(new ApiError("Not found", 404, { message: "Not found" }));
        expect(await fetcher({ favoritesOnly: true })).toBe(FAVORITES_OFF_MESSAGE);
    });

    it("does not read another 404 as favorites off", async () => {
        mockGet.mockRejectedValue(
            new ApiError("Database not found", 404, { message: "Database not found" })
        );
        const result = await fetcher({ favoritesOnly: true });
        expect(typeof result).toBe("string");
        expect(result).not.toBe(FAVORITES_OFF_MESSAGE);
    });

    it("does not read a 404 as favorites off when favorites were not asked for", async () => {
        mockGet.mockRejectedValue(new ApiError("Not found", 404, { message: "Not found" }));
        const result = await fetcher({ includeMetrics: true });
        expect(result).not.toBe(FAVORITES_OFF_MESSAGE);
    });
});
