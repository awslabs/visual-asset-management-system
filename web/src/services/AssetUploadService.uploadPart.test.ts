/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

jest.mock("./apiClient", () => ({ apiClient: { post: jest.fn(), get: jest.fn() } }));

import AssetUploadService from "./AssetUploadService";

describe("AssetUploadService.uploadPart", () => {
    const realFetch = global.fetch;
    afterEach(() => {
        global.fetch = realFetch;
    });

    it("hands the caller's abort signal to the request and returns the unquoted ETag", async () => {
        const fetchMock = jest.fn().mockResolvedValue({
            ok: true,
            headers: { get: () => '"abc123"' },
            text: jest.fn().mockResolvedValue(""),
        });
        global.fetch = fetchMock as unknown as typeof fetch;
        const controller = new AbortController();
        const part = new Blob(["x"]);

        const etag = await AssetUploadService.uploadPart(
            "https://bucket.example/part1",
            part,
            controller.signal
        );

        expect(etag).toBe("abc123");
        expect(fetchMock).toHaveBeenCalledWith("https://bucket.example/part1", {
            method: "PUT",
            body: part,
            signal: controller.signal,
        });
    });

    it("reads the response body to its end after taking the ETag (#1930)", async () => {
        // A response left unread is cancelled by the browser, which some Chromium releases log as a
        // failed request beside the 200; reading the body ends the request normally.
        const order: string[] = [];
        const text = jest.fn().mockImplementation(async () => {
            order.push("body read");
            return "";
        });
        global.fetch = jest.fn().mockResolvedValue({
            ok: true,
            headers: {
                get: (name: string) => {
                    order.push(`header ${name}`);
                    return '"abc123"';
                },
            },
            text,
        }) as unknown as typeof fetch;

        const etag = await AssetUploadService.uploadPart(
            "https://bucket.example/part1",
            new Blob(["x"])
        );

        expect(etag).toBe("abc123");
        expect(text).toHaveBeenCalledTimes(1);
        expect(order).toEqual(["header ETag", "body read"]);
    });

    it("returns the ETag when reading the body fails, so the stored part is not sent again", async () => {
        global.fetch = jest.fn().mockResolvedValue({
            ok: true,
            headers: { get: () => '"abc123"' },
            text: jest.fn().mockRejectedValue(new TypeError("network error")),
        }) as unknown as typeof fetch;

        await expect(
            AssetUploadService.uploadPart("https://bucket.example/part1", new Blob(["x"]))
        ).resolves.toBe("abc123");
    });

    it("does not read the body of a refused part", async () => {
        const text = jest.fn().mockResolvedValue("<Error/>");
        global.fetch = jest.fn().mockResolvedValue({
            ok: false,
            status: 403,
            statusText: "Forbidden",
            headers: { get: () => null },
            text,
        }) as unknown as typeof fetch;

        await expect(
            AssetUploadService.uploadPart("https://bucket.example/part1", new Blob(["x"]))
        ).rejects.toThrow("Failed to upload part: 403 Forbidden");
        expect(text).not.toHaveBeenCalled();
    });

    it("rejects when the request is aborted", async () => {
        global.fetch = jest.fn().mockRejectedValue(new DOMException("aborted", "AbortError"));

        await expect(
            AssetUploadService.uploadPart("https://bucket.example/part1", new Blob(["x"]))
        ).rejects.toThrow("aborted");
    });
});
