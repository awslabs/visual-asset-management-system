/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

jest.mock("./index", () => ({
    currentUserKey: () => "user-1",
    getStreamScheduler: jest.fn(),
}));
jest.mock("../utils/sessionManager", () => ({ registerSignOutHook: jest.fn() }));

const mockRange = jest.fn();
const mockProbe = jest.fn();
let mockSupported = true;
jest.mock("../utils/rangeDownload", () => ({
    ...jest.requireActual("../utils/rangeDownload"),
    isRangeDownloadSupported: () => mockSupported,
    probeCors: (...args: any[]) => mockProbe(...args),
    rangeDownload: (...args: any[]) => mockRange(...args),
}));

import { StreamScheduler } from "./scheduler";
import { __resetDownloadQueueForTests, getDownloadQueue } from "./downloads";
import { streamSingleFile } from "./singleFileDownload";
import { RangeDownloadUnsupportedError } from "../utils/rangeDownload";
import { getStreamScheduler } from "./index";

const request = () => ({
    databaseId: "db",
    assetId: "asset",
    filePath: "/folder/model.glb",
    sizeBytes: 1000,
    firstUrl: "https://bucket.s3.example/key?sig=1",
    requestUrl: jest.fn().mockResolvedValue("https://bucket.s3.example/key?sig=2"),
});

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => {
    sessionStorage.clear();
    __resetDownloadQueueForTests();
    (getStreamScheduler as jest.Mock).mockReturnValue(new StreamScheduler(2));
    mockRange.mockReset();
    mockProbe.mockReset().mockResolvedValue(undefined);
    mockSupported = true;
    (window as any).showSaveFilePicker = jest.fn().mockResolvedValue({
        createWritable: async () => ({ abort: jest.fn() }),
    });
});

afterEach(() => {
    delete (window as any).showSaveFilePicker;
});

describe("streamSingleFile", () => {
    it("is unsupported without the File System Access API, before any dialog", async () => {
        mockSupported = false;
        await expect(streamSingleFile(request())).resolves.toBe("unsupported");
        expect((window as any).showSaveFilePicker).not.toHaveBeenCalled();
    });

    it("is unsupported, with no save dialog, when the bucket refuses Range and If-Match", async () => {
        mockProbe.mockRejectedValue(new RangeDownloadUnsupportedError("no"));
        await expect(streamSingleFile(request())).resolves.toBe("unsupported");
        expect((window as any).showSaveFilePicker).not.toHaveBeenCalled();
        expect(getDownloadQueue().getSnapshot().items).toHaveLength(0);
    });

    it("starts nothing when the user closes the save dialog", async () => {
        (window as any).showSaveFilePicker.mockRejectedValue(
            Object.assign(new Error("closed"), { name: "AbortError" })
        );
        await expect(streamSingleFile(request())).resolves.toBe("cancelled");
        expect(getDownloadQueue().getSnapshot().items).toHaveLength(0);
    });

    it("falls back when the dialog cannot open", async () => {
        (window as any).showSaveFilePicker.mockRejectedValue(
            Object.assign(new Error("needs a click"), { name: "SecurityError" })
        );
        await expect(streamSingleFile(request())).resolves.toBe("unsupported");
    });

    it("runs the download as a queue item and marks it complete", async () => {
        mockRange.mockImplementation(async (options: any) => {
            expect(await options.getUrl()).toContain("sig=1");
            expect(await options.getUrl()).toContain("sig=2");
            expect(options.skipProbe).toBe(true);
            options.onProgress(500, 1000);
            return 1000;
        });
        await expect(streamSingleFile(request())).resolves.toBe("started");
        await flush();
        const [item] = getDownloadQueue().getSnapshot().items;
        expect(item.fileName).toBe("folder/model.glb");
        expect(item.state).toBe("succeeded");
    });

    it("marks the item failed with a reason and offers Retry", async () => {
        mockRange.mockRejectedValue(new Error("The download link was refused (403)."));
        await streamSingleFile(request());
        await flush();
        const [item] = getDownloadQueue().getSnapshot().items;
        expect(item.state).toBe("failed");
        expect(item.message).toBe("The download link was refused (403).");
        expect(item.canRetry).toBe(true);
    });

    it("hands the file to the browser when the started stream finds Content-Range unreadable", async () => {
        const abort = jest.fn();
        (window as any).showSaveFilePicker.mockResolvedValue({
            createWritable: async () => ({ abort }),
        });
        mockRange.mockRejectedValue(
            new RangeDownloadUnsupportedError("Content-Range is not readable.")
        );
        const onUnsupported = jest.fn();
        await expect(streamSingleFile({ ...request(), onUnsupported })).resolves.toBe("started");
        await flush();
        expect(onUnsupported).toHaveBeenCalledTimes(1);
        // The stream's row is gone (the browser's row replaces it) and the chosen file was discarded.
        expect(getDownloadQueue().getSnapshot().items).toHaveLength(0);
        expect(abort).toHaveBeenCalled();
    });

    it("without a fallback, the same case fails the row with the reason", async () => {
        mockRange.mockRejectedValue(
            new RangeDownloadUnsupportedError("Content-Range is not readable.")
        );
        await streamSingleFile(request());
        await flush();
        const [item] = getDownloadQueue().getSnapshot().items;
        expect(item.state).toBe("failed");
        expect(item.message).toBe("Content-Range is not readable.");
    });

    it("a failure after bytes were written still fails the row, with no fallback", async () => {
        mockRange.mockRejectedValue(new Error("The response carried no readable Content-Range."));
        const onUnsupported = jest.fn();
        await streamSingleFile({ ...request(), onUnsupported });
        await flush();
        expect(onUnsupported).not.toHaveBeenCalled();
        expect(getDownloadQueue().getSnapshot().items[0].state).toBe("failed");
    });

    it("keeps a cancelled item cancelled", async () => {
        let started: () => void = () => undefined;
        const running = new Promise<void>((resolve) => (started = resolve));
        mockRange.mockImplementation(
            (options: any) =>
                new Promise((_, reject) => {
                    options.signal.addEventListener("abort", () =>
                        reject(Object.assign(new Error("Aborted"), { name: "AbortError" }))
                    );
                    started();
                })
        );
        await streamSingleFile(request());
        await running;
        const [item] = getDownloadQueue().getSnapshot().items;
        getDownloadQueue().cancel(item.id);
        await flush();
        expect(getDownloadQueue().get(item.id)?.state).toBe("cancelled");
    });
});
