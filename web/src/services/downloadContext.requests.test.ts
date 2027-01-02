/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The download route's request body carries the `downloadContext` the caller named, and carries
 * nothing for `standard` (the API default): single, bulk and share-link requests (#3103).
 */

import { downloadAsset } from "./APIService";
import { generateBulkDownloadUrlMap, generatePresignedUrls } from "./FileOperationsService";
import { apiClient } from "./apiClient";

jest.mock("./apiClient", () => ({
    ApiError: class extends Error {},
    apiClient: { get: jest.fn(), post: jest.fn() },
}));

const mockPost = apiClient.post as jest.Mock;
const bodyOf = (call = 0) => mockPost.mock.calls[call][1].body;

describe("download route requests carry the download context", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockPost.mockResolvedValue({ downloadUrl: "https://s3/x", files: [] });
    });

    it.each(["viewer", "preview"] as const)("sends %s on a single download", async (ctx) => {
        await downloadAsset({ databaseId: "d", assetId: "a", key: "/k", downloadContext: ctx });
        expect(bodyOf().downloadContext).toBe(ctx);
    });

    it("sends nothing for standard on a single download", async () => {
        await downloadAsset({
            databaseId: "d",
            assetId: "a",
            key: "/k",
            downloadContext: "standard",
        });
        expect(bodyOf()).not.toHaveProperty("downloadContext");
    });

    it("sends isResume only when true, and keeps the context", async () => {
        await downloadAsset({
            databaseId: "d",
            assetId: "a",
            key: "/k",
            downloadContext: "standard",
            isResume: true,
        });
        expect(bodyOf()).toMatchObject({ isResume: true });
        expect(bodyOf()).not.toHaveProperty("downloadContext");
        mockPost.mockClear();
        await downloadAsset({
            databaseId: "d",
            assetId: "a",
            key: "/k",
            downloadContext: "viewer",
            isResume: false,
        });
        expect(bodyOf()).not.toHaveProperty("isResume");
        expect(bodyOf().downloadContext).toBe("viewer");
        mockPost.mockClear();
        await downloadAsset({
            databaseId: "d",
            assetId: "a",
            key: "/k",
            downloadContext: "standard",
        });
        expect(bodyOf()).not.toHaveProperty("isResume");
    });

    it("sends the context on an asset preview download", async () => {
        await downloadAsset({
            databaseId: "d",
            assetId: "a",
            downloadType: "assetPreview",
            downloadContext: "preview",
        });
        expect(bodyOf()).toMatchObject({
            downloadType: "assetPreview",
            downloadContext: "preview",
        });
    });

    it("carries the context on the bulk helper and sends nothing for standard", async () => {
        await generateBulkDownloadUrlMap("d", "a", ["/k"], "viewer");
        expect(bodyOf().downloadContext).toBe("viewer");
        mockPost.mockClear();
        await generateBulkDownloadUrlMap("d", "a", ["/k"], "standard");
        expect(bodyOf()).not.toHaveProperty("downloadContext");
    });

    it("carries the context on the share-link request", async () => {
        await generatePresignedUrls({
            databaseId: "d",
            assetId: "a",
            downloadContext: "viewer",
            files: [{ key: "/k", name: "k" }],
        });
        expect(bodyOf().downloadContext).toBe("viewer");
    });
});
