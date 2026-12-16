/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { fetchBuckets } from "./APIService";
import { apiClient } from "./apiClient";

// Mock the apiClient so we can simulate API success/failure without auth/network.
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

const bucketsResponse = {
    Items: [
        {
            bucketId: "bucket-id-one",
            bucketName: "vams-asset-bucket-one",
            baseAssetsPrefix: "assets-one/",
        },
        {
            bucketId: "bucket-id-two",
            bucketName: "vams-asset-bucket-two",
            baseAssetsPrefix: "assets-two/",
        },
    ],
};

describe("fetchBuckets", () => {
    let logSpy: jest.SpyInstance;

    beforeEach(() => {
        jest.clearAllMocks();
        logSpy = jest.spyOn(console, "log").mockImplementation(() => {});
    });

    afterEach(() => {
        logSpy.mockRestore();
    });

    it("returns the buckets response", async () => {
        mockGet.mockResolvedValue(bucketsResponse);

        const result = await fetchBuckets();

        expect(mockGet).toHaveBeenCalledWith("buckets", {});
        expect(result).toEqual(bucketsResponse);
    });

    it("does not write the bucket list to the console", async () => {
        mockGet.mockResolvedValue(bucketsResponse);

        await fetchBuckets();

        const logged = JSON.stringify(logSpy.mock.calls);
        for (const bucket of bucketsResponse.Items) {
            expect(logged).not.toContain(bucket.bucketId);
            expect(logged).not.toContain(bucket.bucketName);
            expect(logged).not.toContain(bucket.baseAssetsPrefix);
        }
    });

    it("returns an empty list with the error message when the request fails", async () => {
        mockGet.mockRejectedValue(new Error("network down"));

        const result = await fetchBuckets();

        expect(result).toEqual({ Items: [], error: "network down" });
    });
});
