/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { FETCH_BUCKETS_MAX_PAGES, fetchBuckets } from "./APIService";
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

    // #1735: GET /buckets answers one table scan per page (at most 1 MB), so a deployment with many
    // registrations answers more than one page.
    it("follows NextToken until the scan ends", async () => {
        mockGet
            .mockResolvedValueOnce({ Items: [bucketsResponse.Items[0]], NextToken: "t2" })
            .mockResolvedValueOnce({ Items: [], NextToken: "t3" })
            .mockResolvedValueOnce({ Items: [bucketsResponse.Items[1]] });

        const result = await fetchBuckets();

        expect(result).toEqual({ Items: bucketsResponse.Items });
        expect(mockGet.mock.calls).toEqual([
            ["buckets", {}],
            ["buckets", { queryStringParameters: { startingToken: "t2" } }],
            ["buckets", { queryStringParameters: { startingToken: "t3" } }],
        ]);
    });

    it("stops at a token it has sent before and after the page bound", async () => {
        mockGet.mockResolvedValue({ Items: [bucketsResponse.Items[0]], NextToken: "same" });
        const repeated = await fetchBuckets();
        expect(mockGet).toHaveBeenCalledTimes(2);
        expect(repeated.Items).toHaveLength(2);

        mockGet.mockReset();
        let page = 0;
        mockGet.mockImplementation(async () => ({ Items: [], NextToken: `t${(page += 1)}` }));
        await fetchBuckets();
        expect(mockGet).toHaveBeenCalledTimes(FETCH_BUCKETS_MAX_PAGES);
    });

    it("keeps the rows read before a page that fails, with the error", async () => {
        mockGet
            .mockResolvedValueOnce({ Items: [bucketsResponse.Items[0]], NextToken: "t2" })
            .mockRejectedValueOnce(new Error("network down"));

        const result = await fetchBuckets();

        expect(result).toEqual({ Items: [bucketsResponse.Items[0]], error: "network down" });
    });
});
