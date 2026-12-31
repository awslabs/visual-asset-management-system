/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

jest.mock("./index", () => ({
    currentUserKey: () => "user-1",
    getStreamScheduler: jest.fn(),
}));
jest.mock("../utils/sessionManager", () => ({ registerSignOutHook: jest.fn() }));
jest.mock("../services/APIService", () => ({
    downloadAsset: jest.fn(),
    fetchAsset: jest.fn().mockResolvedValue({ assetName: "Survey scan" }),
}));
const mockStream = jest.fn();
jest.mock("./singleFileDownload", () => ({
    streamSingleFile: (...args: any[]) => mockStream(...args),
}));

import { downloadAsset } from "../services/APIService";
import { downloadFile } from "../components/filemanager/utils/FileManagerUtils";
import { startBrowserDownload } from "./browserDownload";
import {
    DOWNLOAD_STATE_COPY,
    __resetDownloadQueueForTests,
    getDownloadQueue,
    HANDOFF_COPY,
} from "./downloads";

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
const clicks: string[] = [];

beforeEach(() => {
    sessionStorage.clear();
    __resetDownloadQueueForTests();
    clicks.length = 0;
    mockStream.mockReset();
    (downloadAsset as jest.Mock)
        .mockReset()
        .mockResolvedValue([true, "https://bucket.s3.example/key?sig=1"]);
    jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
        this: HTMLAnchorElement
    ) {
        clicks.push(this.href);
    });
});

afterEach(() => jest.restoreAllMocks());

describe("Download File fallback rows (#2938)", () => {
    it("lists a plain download as one Handed-to-browser row that says it cannot resume", async () => {
        mockStream.mockResolvedValue("unsupported");
        const result = await downloadFile(
            "asset",
            "db",
            "/folder/model.glb",
            "v1",
            undefined,
            1000
        );
        expect(result.ok).toBe(true);
        expect(clicks).toEqual(["https://bucket.s3.example/key?sig=1"]);
        const [item] = getDownloadQueue().getSnapshot().items;
        expect(item.fileName).toBe("folder/model.glb");
        expect(item.state).toBe("handedOff");
        expect(DOWNLOAD_STATE_COPY.handedOff.label).toBe("Handed to browser");
        expect(item.handoff).toBe(true);
        expect(item.resumable).toBe(false);
        expect(item.canRetry).toBe(true);
        expect(HANDOFF_COPY).toMatch(/cannot pick up/);
    });

    it("lists no row when the streaming path took the download (it makes its own)", async () => {
        mockStream.mockResolvedValue("started");
        await downloadFile("asset", "db", "/a.txt");
        expect(clicks).toHaveLength(0);
        expect(getDownloadQueue().getSnapshot().items).toHaveLength(0);
    });

    it("lists no row when the API refuses the download", async () => {
        (downloadAsset as jest.Mock).mockResolvedValue([false, "denied", 403]);
        const result = await downloadFile("asset", "db", "/a.txt");
        expect(result.ok).toBe(false);
        expect(getDownloadQueue().getSnapshot().items).toHaveLength(0);
    });

    it("Retry asks the API for a new link and starts the plain download again", async () => {
        const request = jest.fn().mockResolvedValue("https://bucket.s3.example/key?sig=2");
        startBrowserDownload({
            databaseId: "db",
            assetId: "asset",
            filePath: "/a.txt",
            sizeBytes: 5,
            url: "https://bucket.s3.example/key?sig=1",
            requestUrl: request,
        });
        const queue = getDownloadQueue();
        queue.retry(queue.getSnapshot().items[0].id);
        await flush();
        expect(request).toHaveBeenCalledTimes(1);
        expect(clicks).toHaveLength(2);
        expect(clicks[1]).toContain("sig=2");
        // The first row was replaced by the new one.
        expect(queue.getSnapshot().items).toHaveLength(1);
    });

    it("shows the API's refusal on the row when Retry is refused, and clears it on the next Retry", async () => {
        (downloadAsset as jest.Mock).mockResolvedValue([
            true,
            "https://bucket.s3.example/key?sig=1",
        ]);
        mockStream.mockResolvedValue("unsupported");
        await downloadFile("asset", "db", "/a.txt", "v1", undefined, 5);
        (downloadAsset as jest.Mock).mockResolvedValue([false, "File is quarantined", 403]);
        const queue = getDownloadQueue();
        const id = queue.getSnapshot().items[0].id;
        queue.retry(id);
        await flush();
        const [row] = queue.getSnapshot().items;
        expect(row.id).toBe(id);
        expect(row.state).toBe("handedOff");
        expect(row.message).toBe("Download refused (403): File is quarantined");
        expect(clicks).toHaveLength(1);
        // Allowed again: the new download replaces the row and the refusal is gone.
        (downloadAsset as jest.Mock).mockResolvedValue([
            true,
            "https://bucket.s3.example/key?sig=3",
        ]);
        queue.retry(id);
        await flush();
        expect(queue.getSnapshot().items).toHaveLength(1);
        expect(queue.getSnapshot().items[0].message).toBeUndefined();
        expect(clicks).toHaveLength(2);
    });

    it("keeps the row when the API refuses a new link on Retry", async () => {
        const request = jest.fn().mockRejectedValue(new Error("denied"));
        startBrowserDownload({
            databaseId: "db",
            assetId: "asset",
            filePath: "/a.txt",
            sizeBytes: 5,
            url: "https://bucket.s3.example/key?sig=1",
            requestUrl: request,
        });
        const queue = getDownloadQueue();
        queue.retry(queue.getSnapshot().items[0].id);
        await flush();
        expect(clicks).toHaveLength(1);
        expect(queue.getSnapshot().items).toHaveLength(1);
    });

    it("dismisses the row", () => {
        startBrowserDownload({
            databaseId: "db",
            assetId: "asset",
            filePath: "/a.txt",
            sizeBytes: 5,
            url: "https://bucket.s3.example/key?sig=1",
            requestUrl: jest.fn(),
        });
        const queue = getDownloadQueue();
        queue.dismiss(queue.getSnapshot().items[0].id);
        expect(queue.getSnapshot().items).toHaveLength(0);
    });
});
