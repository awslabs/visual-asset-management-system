/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { fetchUserRoles } from "./APIService";
import { apiClient } from "./apiClient";

jest.mock("./apiClient", () => ({
    ApiError: class extends Error {},
    apiClient: { get: jest.fn() },
}));

const mockGet = apiClient.get as jest.Mock;

describe("fetchUserRoles", () => {
    beforeEach(() => {
        jest.clearAllMocks();
    });

    it("asks each page again on a 503 (the listing is being prepared) and keeps every page", async () => {
        mockGet
            .mockResolvedValueOnce({ message: { Items: [{ userId: "a" }], NextToken: "t1" } })
            .mockResolvedValueOnce({ message: { Items: [{ userId: "b" }] } });

        const result = await fetchUserRoles();

        expect(result).toEqual([{ userId: "a" }, { userId: "b" }]);
        expect(mockGet).toHaveBeenCalledTimes(2);
        for (const call of mockGet.mock.calls) {
            expect(call[1].retryUnavailable).toBeGreaterThan(0);
        }
        expect(mockGet.mock.calls[1][1].queryStringParameters.startingToken).toBe("t1");
    });
});
