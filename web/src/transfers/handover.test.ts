/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { handOverToQueue, sourcesForItem } from "./handover";
import { registerFileOrigin } from "./handleStore";
import type { TransferItem } from "./types";

jest.mock("./index", () => ({
    uploadSessionsEnabled: jest.fn(() => false),
    getTransferEngine: jest.fn(),
    getHandleStore: jest.fn(),
    currentUserKey: jest.fn(() => "user-1"),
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
        // Without a stored choice the session holds its files until it completes (#1528, owner UAT).
        expect(request.completionMode).toBe("holdUntilComplete");
    });

    it("uses the user's last choice of how files are added", async () => {
        index.uploadSessionsEnabled.mockReturnValue(true);
        const enqueue = jest.fn(async () => ({ kind: "queued", id: "i" }));
        index.getTransferEngine.mockReturnValue({ enqueue });
        window.localStorage.setItem("vams.uploadCompletionMode.user-1", "autoMove");
        try {
            await handOverToQueue({ databaseId: "d", assetId: "a" }, [
                { relativePath: "x", size: 1, name: "x", handle: new File(["a"], "x") },
            ]);
            expect((enqueue.mock.calls[0] as any[])[0].completionMode).toBe("autoMove");
        } finally {
            window.localStorage.removeItem("vams.uploadCompletionMode.user-1");
        }
    });
});

describe("handOverToQueue saved handles (#2932)", () => {
    beforeEach(() => {
        index.uploadSessionsEnabled.mockReturnValue(true);
    });
    afterEach(() => {
        delete (window as any).showDirectoryPicker;
        delete (window as any).showOpenFilePicker;
    });

    it("saves the handles of a queued transfer in Chromium", async () => {
        (window as any).showDirectoryPicker = () => undefined;
        (window as any).showOpenFilePicker = () => undefined;
        (globalThis as any).indexedDB = (globalThis as any).indexedDB ?? {};
        const save = jest.fn(async () => true);
        index.getHandleStore.mockReturnValue({ save });
        index.getTransferEngine.mockReturnValue({
            enqueue: async () => ({ kind: "queued", id: "t9" }),
        });
        const file = new File(["abc"], "x.txt");
        const dir = { kind: "directory", name: "pack" } as any;
        registerFileOrigin(file, { kind: "directory", directory: dir, path: "x.txt" });
        await handOverToQueue({ databaseId: "d", assetId: "a" }, [
            { relativePath: "/pack/x.txt", size: 3, name: "x.txt", handle: file },
        ]);
        expect(save).toHaveBeenCalledWith("t9", [
            {
                relativeKey: "/pack/x.txt",
                origin: { kind: "directory", directory: dir, path: "x.txt" },
            },
        ]);
    });

    it("saves nothing where the browser has no File System Access API", async () => {
        const save = jest.fn();
        index.getHandleStore.mockReturnValue({ save });
        index.getTransferEngine.mockReturnValue({
            enqueue: async () => ({ kind: "queued", id: "t9" }),
        });
        await handOverToQueue({ databaseId: "d", assetId: "a" }, [
            { relativePath: "x", size: 1, name: "x", handle: new File(["a"], "x") },
        ]);
        expect(save).not.toHaveBeenCalled();
    });

    it("saves nothing when the surface keeps its own upload path", async () => {
        (window as any).showDirectoryPicker = () => undefined;
        (window as any).showOpenFilePicker = () => undefined;
        const save = jest.fn();
        index.getHandleStore.mockReturnValue({ save });
        index.getTransferEngine.mockReturnValue({
            enqueue: async () => ({ kind: "legacy", reason: "denied" }),
        });
        await handOverToQueue({ databaseId: "d", assetId: "a" }, [
            { relativePath: "x", size: 1, name: "x", handle: new File(["a"], "x") },
        ]);
        expect(save).not.toHaveBeenCalled();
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
