/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { handOverToQueue, sourcesForItem } from "./handover";
import type { TransferItem } from "./types";

jest.mock("./index", () => ({
    uploadSessionsEnabled: jest.fn(() => false),
    getTransferEngine: jest.fn(),
}));

const index = jest.requireMock("./index");

const item = {
    files: [
        { relativeKey: "scene/a.usd", sizeBytes: 3, lastModified: 1 },
        { relativeKey: "b.png", sizeBytes: 3, lastModified: 1 },
    ],
} as unknown as TransferItem;

describe("handOverToQueue", () => {
    it("answers legacy without reading a file when the deployment has no upload sessions", async () => {
        const handle = { getFile: jest.fn() };
        const result = await handOverToQueue({ databaseId: "d", assetId: "a" }, [
            { relativePath: "x", size: 1, name: "x", handle },
        ]);
        expect(result).toEqual({ kind: "legacy", reason: "disabled" });
        expect(handle.getFile).not.toHaveBeenCalled();
        expect(index.getTransferEngine).not.toHaveBeenCalled();
    });

    it("passes each file's size and modification time to the engine", async () => {
        index.uploadSessionsEnabled.mockReturnValue(true);
        const enqueue = jest.fn(async () => ({ kind: "queued", id: "i" }));
        index.getTransferEngine.mockReturnValue({ enqueue });
        const file = new File(["abc"], "x.txt", { lastModified: 77, type: "text/plain" });
        await handOverToQueue({ databaseId: "d", assetId: "a", assetLabel: "A" }, [
            { relativePath: "dir/x.txt", size: 3, name: "x.txt", handle: file },
        ]);
        const request = (enqueue.mock.calls[0] as any[])[0];
        expect(request).toMatchObject({ databaseId: "d", assetId: "a", assetLabel: "A" });
        expect(request.files[0]).toMatchObject({
            relativeKey: "dir/x.txt",
            sizeBytes: 3,
            lastModified: 77,
        });
        expect(await request.files[0].getFile()).toBe(file);
    });
});

describe("sourcesForItem", () => {
    it("matches loose files by name and folder files by path with or without the folder's name", () => {
        const loose = new File(["abc"], "b.png", { lastModified: 5 });
        const inFolder = new File(["abc"], "a.usd", { lastModified: 6 });
        Object.defineProperty(inFolder, "webkitRelativePath", { value: "scene/a.usd" });
        const unknown = new File(["x"], "zzz.txt");
        const sources = sourcesForItem(item, [loose, inFolder, unknown]);
        expect(sources.map((s) => s.relativeKey)).toEqual(["b.png", "scene/a.usd"]);
        expect(sources[1].lastModified).toBe(6);
    });

    it("matches a folder chosen from inside the asset's folder", () => {
        const file = new File(["abc"], "a.usd", { lastModified: 6 });
        Object.defineProperty(file, "webkitRelativePath", { value: "scene/a.usd" });
        expect(sourcesForItem(item, [file])).toHaveLength(1);
    });
});
