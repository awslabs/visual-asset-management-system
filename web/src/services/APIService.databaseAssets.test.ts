/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { fetchDatabaseAssets } from "./APIService";
import { apiClient, ApiError } from "./apiClient";
import { NETWORK_FAILURE_MESSAGE } from "./networkFailure";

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

describe("fetchDatabaseAssets error contract", () => {
    beforeEach(() => {
        jest.clearAllMocks();
    });

    it("returns every page's items on success", async () => {
        mockGet
            .mockResolvedValueOnce({ Items: [{ assetId: "a1" }], NextToken: "t1" })
            .mockResolvedValueOnce({ Items: [{ assetId: "a2" }] });

        const result = await fetchDatabaseAssets({ databaseId: "db1" });

        expect(result).toEqual([{ assetId: "a1" }, { assetId: "a2" }]);
    });

    it("returns an empty array for a database with no assets", async () => {
        mockGet.mockResolvedValue({ Items: [] });

        expect(await fetchDatabaseAssets({ databaseId: "db1" })).toEqual([]);
    });

    it("returns the refusal message, not an empty list, when the listing answers 403", async () => {
        mockGet.mockRejectedValue(
            new ApiError("Not Authorized", 403, { message: "Not Authorized" })
        );

        const result = await fetchDatabaseAssets({ databaseId: "db1" });

        // ListPage shows a non-empty string as an error; an array would read as "no assets".
        expect(result).toBe("Not Authorized");
    });

    it("names a network failure with the standard message, not the browser's text", async () => {
        mockGet.mockRejectedValue(new TypeError("Failed to fetch"));

        const result = await fetchDatabaseAssets({ databaseId: "db1" });

        expect(result).toBe(NETWORK_FAILURE_MESSAGE);
    });

    it("returns a non-empty message for an error without one", async () => {
        mockGet.mockRejectedValue(new Error(""));

        const result = await fetchDatabaseAssets({ databaseId: "db1" });

        expect(typeof result).toBe("string");
        expect((result as string).length).toBeGreaterThan(0);
    });
});
