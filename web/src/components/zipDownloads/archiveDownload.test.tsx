/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import { queueArchiveDownload } from "./archiveDownload";
import { DownloadQueue } from "../../transfers/downloads";
import DownloadRow from "../../features/transfers/components/DownloadRow";
import type { ZipDownloadJob } from "./zipDownloads";

const mockGetZipDownloadUrl = jest.fn();
jest.mock("../../services/APIService", () => ({
    getZipDownloadUrl: (...args: unknown[]) => mockGetZipDownloadUrl(...args),
    fetchAsset: jest.fn(),
}));
const mockStream = jest.fn();
jest.mock("../../transfers/singleFileDownload", () => ({
    streamSingleFile: (...args: unknown[]) => mockStream(...args),
}));
const mockBrowser = jest.fn();
jest.mock("../../transfers/browserDownload", () => ({
    startBrowserDownload: (...args: unknown[]) => mockBrowser(...args),
}));

const job = (over: Partial<ZipDownloadJob> = {}): ZipDownloadJob =>
    ({
        requestId: "r1",
        databaseId: "db1",
        assetId: "a1",
        assetName: "Boom Box",
        archiveFileName: "boom.zip",
        archiveSizeBytes: 2048,
        status: "SUCCEEDED",
        ...over,
    } as ZipDownloadJob);

describe("queueArchiveDownload", () => {
    beforeEach(() => {
        mockGetZipDownloadUrl.mockReset();
        mockStream.mockReset();
        mockBrowser.mockReset();
    });

    it("hands a ready archive to the transfer download queue as a processed download", async () => {
        mockStream.mockResolvedValue("started");
        await queueArchiveDownload(job(), "https://first", "boom-final.zip");
        expect(mockStream).toHaveBeenCalledTimes(1);
        const request = mockStream.mock.calls[0][0];
        expect(request).toMatchObject({
            databaseId: "db1",
            assetId: "a1",
            assetLabel: "Boom Box",
            filePath: "boom-final.zip",
            sizeBytes: 2048,
            firstUrl: "https://first",
            kind: "processed",
        });
        expect(mockBrowser).not.toHaveBeenCalled();
    });

    it("asks the API for a new link for the same job when the download needs one (resume)", async () => {
        mockStream.mockResolvedValue("started");
        await queueArchiveDownload(job(), "https://first");
        mockGetZipDownloadUrl.mockResolvedValue([true, { url: "https://second" }]);
        const url = await mockStream.mock.calls[0][0].requestUrl();
        expect(url).toBe("https://second");
        expect(mockGetZipDownloadUrl).toHaveBeenCalledWith({
            databaseId: "db1",
            assetId: "a1",
            requestId: "r1",
        });
    });

    it("fails the renewal with the API's message when the job expired or was deleted", async () => {
        mockStream.mockResolvedValue("started");
        await queueArchiveDownload(job(), "https://first");
        mockGetZipDownloadUrl.mockResolvedValue([false, "The download job has expired."]);
        await expect(mockStream.mock.calls[0][0].requestUrl()).rejects.toThrow(
            "The download job has expired."
        );
        mockGetZipDownloadUrl.mockResolvedValue(false);
        await expect(mockStream.mock.calls[0][0].requestUrl()).rejects.toThrow(
            "The download link could not be created."
        );
    });

    it("falls back to the browser's download, still listed in the queue, where streaming is not possible", async () => {
        mockStream.mockResolvedValue("unsupported");
        await queueArchiveDownload(job({ archiveSizeBytes: null }), "https://first");
        expect(mockBrowser).toHaveBeenCalledWith(
            expect.objectContaining({
                url: "https://first",
                downloadName: "boom.zip",
                filePath: "boom.zip",
                sizeBytes: 0,
                kind: "processed",
            })
        );
        mockStream.mockRejectedValue(new Error("probe failed"));
        await queueArchiveDownload(job(), "https://again");
        expect(mockBrowser).toHaveBeenLastCalledWith(
            expect.objectContaining({ url: "https://again" })
        );
    });

    it("hands the archive to the browser with a fresh link when the started stream cannot read the range headers", async () => {
        mockStream.mockResolvedValue("started");
        await queueArchiveDownload(job(), "https://first");
        mockGetZipDownloadUrl.mockResolvedValue([true, { url: "https://fresh" }]);
        mockStream.mock.calls[0][0].onUnsupported();
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(mockBrowser).toHaveBeenCalledWith(
            expect.objectContaining({
                url: "https://fresh",
                downloadName: "boom.zip",
                kind: "processed",
            })
        );
    });

    it("starts nothing else when the user closes the save dialog", async () => {
        mockStream.mockResolvedValue("cancelled");
        await queueArchiveDownload(job(), "https://first");
        expect(mockBrowser).not.toHaveBeenCalled();
    });
});

describe("a processed download in the queue", () => {
    it("keeps its kind on the item, for the row's label", () => {
        const queue = new DownloadQueue({
            scheduler: () => ({ acquire: async () => () => undefined } as any),
            userId: () => "u",
            storage: () => null,
        });
        const handle = queue.begin({
            databaseId: "db1",
            assetId: "a1",
            assetLabel: "Boom Box",
            fileName: "boom.zip",
            sizeBytes: 10,
            kind: "processed",
        });
        expect(queue.get(handle.id)?.kind).toBe("processed");
        const plain = queue.begin({
            databaseId: "db1",
            assetId: "a1",
            assetLabel: "Boom Box",
            fileName: "a.bin",
            sizeBytes: 10,
        });
        expect(queue.get(plain.id)?.kind).toBeUndefined();
        const handed = queue.recordHandoff({
            databaseId: "db1",
            assetId: "a1",
            assetLabel: "Boom Box",
            fileName: "boom.zip",
            kind: "processed",
        });
        expect(queue.get(handed)?.kind).toBe("processed");
    });
});

describe("DownloadRow for a processed download", () => {
    it("says it is a processed download", () => {
        {
            render(
                <ul>
                    <DownloadRow
                        item={{
                            id: "d1",
                            userId: "u",
                            databaseId: "db1",
                            assetId: "a1",
                            assetLabel: "Boom Box",
                            fileName: "boom.zip",
                            sizeBytes: 2048,
                            bytesDone: 1024,
                            state: "active",
                            resumable: true,
                            createdAt: 1,
                            canRetry: true,
                            kind: "processed",
                        }}
                    />
                </ul>
            );
        }
        expect(screen.getByText(/Processed download · Boom Box/)).toBeInTheDocument();
    });
});
