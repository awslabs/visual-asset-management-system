/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { HandleLike, HandleRecord } from "./handleStore";
import {
    __resetReloadResumeForTests,
    allowAccessAndContinue,
    continueAfterReload,
    getReloadPrompt,
} from "./reloadResume";
import type { TransferItem } from "./types";

function fileHandle(name: string, permission: string, requestAnswer = "granted"): HandleLike {
    return {
        kind: "file",
        name,
        queryPermission: jest.fn(async () => permission),
        requestPermission: jest.fn(async () => requestAnswer),
        getFile: async () => new File(["x".repeat(10)], name),
    } as unknown as HandleLike;
}

function record(id: string, handle: HandleLike): HandleRecord {
    return {
        id,
        userId: "u",
        origin: "https://example",
        directories: [],
        files: [{ relativeKey: "/a.bin", handle }],
    } as unknown as HandleRecord;
}

function item(id: string, state: TransferItem["state"] = "needsFiles"): TransferItem {
    return {
        id,
        userId: "u",
        sessionId: `s-${id}`,
        databaseId: "db",
        assetId: "a",
        completionMode: "autoMove",
        state,
        createdAt: 1,
        files: [
            {
                relativeKey: "/a.bin",
                sizeBytes: 10,
                lastModified: 1,
                state: "pending",
                partsDone: 0,
                bytesDone: 0,
            },
        ],
        canResume: true,
        canAbort: true,
    };
}

describe("continue after a reload", () => {
    beforeEach(() => __resetReloadResumeForTests());

    it("continues an upload whose saved handle is still readable, without a prompt", async () => {
        const handle = fileHandle("a.bin", "granted");
        const reselect = jest.fn();
        const prompt = await continueAfterReload({
            items: () => [item("one")],
            getRecord: async () => record("one", handle),
            removeRecord: async () => undefined,
            reselect,
        });
        expect(prompt.continued).toEqual(["one"]);
        expect(reselect).toHaveBeenCalledWith("one", [
            expect.objectContaining({ relativeKey: "/a.bin", sizeBytes: 10 }),
        ]);
        expect(handle.requestPermission).not.toHaveBeenCalled();
    });

    it("asks once for every upload whose handles need permission, then continues them", async () => {
        const handles = { one: fileHandle("a.bin", "prompt"), two: fileHandle("a.bin", "prompt") };
        const reselect = jest.fn();
        const prompt = await continueAfterReload({
            items: () => [item("one"), item("two")],
            getRecord: async (id) => record(id, handles[id as "one" | "two"]),
            removeRecord: async () => undefined,
            reselect,
        });
        expect(prompt.needsAccess).toEqual(["one", "two"]);
        expect(reselect).not.toHaveBeenCalled();
        const done = allowAccessAndContinue();
        // Both permission requests start inside the click, before anything is awaited.
        expect(handles.one.requestPermission).toHaveBeenCalled();
        expect(handles.two.requestPermission).toHaveBeenCalled();
        await done;
        expect(reselect).toHaveBeenCalledTimes(2);
        expect(getReloadPrompt().needsAccess).toEqual([]);
    });

    it("keeps an upload waiting and says so when access is not allowed", async () => {
        const handle = fileHandle("a.bin", "prompt", "denied");
        await continueAfterReload({
            items: () => [item("one")],
            getRecord: async () => record("one", handle),
            removeRecord: async () => undefined,
            reselect: jest.fn(),
        });
        await allowAccessAndContinue();
        expect(getReloadPrompt().needsAccess).toEqual(["one"]);
        expect(getReloadPrompt().note).toBe("denied");
    });

    it("asks for the files of an upload with no saved handles, and skips other states", async () => {
        const prompt = await continueAfterReload({
            items: () => [item("one"), item("two", "failed")],
            getRecord: async () => undefined,
            removeRecord: async () => undefined,
            reselect: jest.fn(),
        });
        expect(prompt.needsFiles).toEqual(["one"]);
        expect(prompt.needsAccess).toEqual([]);
    });

    it("forgets a stale record and asks for the files", async () => {
        const handle = {
            kind: "file",
            name: "a.bin",
            queryPermission: async () => "granted",
            getFile: async () => {
                throw new Error("gone");
            },
        } as unknown as HandleLike;
        const removeRecord = jest.fn(async () => undefined);
        const prompt = await continueAfterReload({
            items: () => [item("one")],
            getRecord: async () => record("one", handle),
            removeRecord,
            reselect: jest.fn(),
        });
        expect(prompt.needsFiles).toEqual(["one"]);
        expect(prompt.note).toBe("stale");
        expect(removeRecord).toHaveBeenCalledWith("one");
    });
});
