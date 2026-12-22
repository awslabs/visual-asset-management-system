/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    HandleStore,
    MAX_LOOSE_FILE_HANDLES,
    MemoryHandleBackend,
    buildRecord,
    handlesSupported,
    originOf,
    registerFileOrigin,
    reopenFiles,
    type HandleLike,
} from "./handleStore";
import { MemoryBackend, TransferPersistence } from "./persistence";
import type { TransferItem } from "./types";

type Tree = { [name: string]: Tree | number };

function fileHandle(name: string, size: number, perm = "granted"): HandleLike {
    return {
        kind: "file",
        name,
        queryPermission: jest.fn(async () => perm),
        requestPermission: jest.fn(async () => perm),
        getFile: async () => new File(["x".repeat(size)], name),
    };
}

/** A fake directory handle over a tree of names to sizes (numbers) or sub-trees. */
function dirHandle(name: string, tree: Tree, perm = "granted"): HandleLike {
    const handle: HandleLike = {
        kind: "directory",
        name,
        queryPermission: jest.fn(async () => (perm === "prompt" ? "prompt" : perm)),
        requestPermission: jest.fn(async () => (perm === "prompt" ? "granted" : perm)),
        getDirectoryHandle: async (child) => {
            const node = tree[child];
            if (!node || typeof node === "number") throw new DOMException("x", "NotFoundError");
            return dirHandle(child, node);
        },
        getFileHandle: async (child) => {
            const node = tree[child];
            if (typeof node !== "number") throw new DOMException("x", "NotFoundError");
            return fileHandle(child, node);
        },
    };
    return handle;
}

describe("buildRecord", () => {
    it("stores one directory handle for a folder, with paths as strings", () => {
        const dir = dirHandle("pack", {});
        const files = Array.from({ length: 10000 }, (_, i) => ({
            relativeKey: `/pack/sub${i % 50}/file${i}.bin`,
            origin: {
                kind: "directory" as const,
                directory: dir,
                path: `sub${i % 50}/file${i}.bin`,
            },
        }));
        const record = buildRecord("t1", "u1", 1, files)!;
        expect(record.directories).toHaveLength(1);
        expect(record.directories[0].handle).toBe(dir);
        expect(record.directories[0].prefix).toBe("/pack/");
        expect(record.directories[0].paths).toHaveLength(10000);
        expect(record.files).toHaveLength(0);
    });

    it("stays small for a large folder: the paths are the cost, not handles", () => {
        const dir = { kind: "directory", name: "pack" } as HandleLike;
        const files = Array.from({ length: 10000 }, (_, i) => ({
            relativeKey: `/pack/models/part-${String(i).padStart(5, "0")}.usd`,
            origin: {
                kind: "directory" as const,
                directory: dir,
                path: `models/part-${String(i).padStart(5, "0")}.usd`,
            },
        }));
        const record = buildRecord("t1", "u1", 1, files)!;
        const bytes = JSON.stringify(record).length;
        // About 30 bytes a file as strings; one handle in total.
        expect(bytes).toBeLessThan(10000 * 60);
    });

    it("leaves out a file whose key does not end with its folder path", () => {
        const dir = dirHandle("pack", {});
        const record = buildRecord("t", "u", 1, [
            {
                relativeKey: "/other/name.bin",
                origin: { kind: "directory", directory: dir, path: "a.bin" },
            },
        ]);
        expect(record).toBeUndefined();
    });

    it("keeps loose file handles only up to the limit and none for files without an origin", () => {
        const files = Array.from({ length: MAX_LOOSE_FILE_HANDLES + 20 }, (_, i) => ({
            relativeKey: `/f${i}`,
            origin: { kind: "file" as const, handle: fileHandle(`f${i}`, 1) },
        }));
        files.push({ relativeKey: "/none", origin: undefined as any });
        const record = buildRecord("t", "u", 1, files)!;
        expect(record.files).toHaveLength(MAX_LOOSE_FILE_HANDLES);
        expect(
            buildRecord("t", "u", 1, [{ relativeKey: "/none", origin: undefined }])
        ).toBeUndefined();
    });
});

describe("reopenFiles", () => {
    const tree: Tree = { sub: { "b.bin": 20 }, "a.bin": 10 };

    it("asks again for access, then reopens the files of a folder", async () => {
        const dir = dirHandle("pack", tree, "prompt");
        const record = buildRecord("t", "u", 1, [
            {
                relativeKey: "/pack/a.bin",
                origin: { kind: "directory", directory: dir, path: "a.bin" },
            },
            {
                relativeKey: "/pack/sub/b.bin",
                origin: { kind: "directory", directory: dir, path: "sub/b.bin" },
            },
        ])!;
        const result = await reopenFiles(record);
        expect(dir.requestPermission).toHaveBeenCalledWith({ mode: "read" });
        expect(result.kind).toBe("ready");
        if (result.kind !== "ready") return;
        expect(result.unresolved).toBe(0);
        expect(result.sources.map((s) => [s.relativeKey, s.sizeBytes]).sort()).toEqual([
            ["/pack/a.bin", 10],
            ["/pack/sub/b.bin", 20],
        ]);
        expect((await result.sources[0].getFile()).size).toBeGreaterThan(0);
    });

    it("starts every permission request before any of them is answered (one click, several handles)", async () => {
        const order: string[] = [];
        const make = (name: string): HandleLike => {
            const handle = fileHandle(name, 1);
            handle.requestPermission = jest.fn(async () => {
                order.push(`asked ${name}`);
                await Promise.resolve();
                order.push(`answered ${name}`);
                return "granted";
            });
            return handle;
        };
        const dirA = dirHandle("a", tree, "prompt");
        const dirB = dirHandle("b", tree, "prompt");
        const orig = [dirA, dirB].map((d) => d.requestPermission as jest.Mock);
        orig.forEach((fn, i) => {
            const real = fn.getMockImplementation()!;
            fn.mockImplementation(async (...args: any[]) => {
                order.push(`asked dir${i}`);
                await Promise.resolve();
                return real(...args);
            });
        });
        const record = buildRecord("t", "u", 1, [
            {
                relativeKey: "/a/a.bin",
                origin: { kind: "directory", directory: dirA, path: "a.bin" },
            },
            {
                relativeKey: "/b/a.bin",
                origin: { kind: "directory", directory: dirB, path: "a.bin" },
            },
            { relativeKey: "/x.bin", origin: { kind: "file", handle: make("x.bin") } },
            { relativeKey: "/y.bin", origin: { kind: "file", handle: make("y.bin") } },
        ])!;
        const promise = reopenFiles(record);
        // Synchronously, before the first await in the click handler returns: all four are asked.
        expect(order).toEqual(["asked dir0", "asked dir1", "asked x.bin", "asked y.bin"]);
        expect((await promise).kind).toBe("ready");
    });

    it("asks once per distinct handle", async () => {
        const dir = dirHandle("pack", tree, "granted");
        const record = buildRecord("t", "u", 1, [
            {
                relativeKey: "/pack/a.bin",
                origin: { kind: "directory", directory: dir, path: "a.bin" },
            },
            {
                relativeKey: "/pack/sub/b.bin",
                origin: { kind: "directory", directory: dir, path: "sub/b.bin" },
            },
        ])!;
        await reopenFiles(record);
        expect(dir.requestPermission).toHaveBeenCalledTimes(1);
    });

    it("answers denied when the user or browser refuses, and opens nothing", async () => {
        const dir = dirHandle("pack", tree, "denied");
        const record = buildRecord("t", "u", 1, [
            {
                relativeKey: "/pack/a.bin",
                origin: { kind: "directory", directory: dir, path: "a.bin" },
            },
        ])!;
        expect(await reopenFiles(record)).toEqual({ kind: "denied" });
    });

    it("answers denied when the permission call throws", async () => {
        const handle = fileHandle("a.bin", 1);
        handle.queryPermission = jest.fn(async () => {
            throw new Error("boom");
        });
        handle.requestPermission = handle.queryPermission;
        const record = buildRecord("t", "u", 1, [
            { relativeKey: "/a.bin", origin: { kind: "file", handle } },
        ])!;
        expect(await reopenFiles(record)).toEqual({ kind: "denied" });
    });

    it("answers stale when every file is gone", async () => {
        const dir = dirHandle("pack", {}, "granted");
        const record = buildRecord("t", "u", 1, [
            {
                relativeKey: "/pack/a.bin",
                origin: { kind: "directory", directory: dir, path: "a.bin" },
            },
        ])!;
        expect(await reopenFiles(record)).toEqual({ kind: "stale" });
    });

    it("returns what it could open and counts the rest", async () => {
        const dir = dirHandle("pack", tree, "granted");
        const record = buildRecord("t", "u", 1, [
            {
                relativeKey: "/pack/a.bin",
                origin: { kind: "directory", directory: dir, path: "a.bin" },
            },
            {
                relativeKey: "/pack/gone.bin",
                origin: { kind: "directory", directory: dir, path: "gone.bin" },
            },
        ])!;
        const result = await reopenFiles(record);
        expect(result).toMatchObject({ kind: "ready", unresolved: 1 });
    });
});

describe("HandleStore", () => {
    const origin = () => ({
        kind: "file" as const,
        handle: fileHandle("a.bin", 1),
    });

    it("saves for the signed-in user only and hides another user's record", async () => {
        const backend = new MemoryHandleBackend();
        let user = "u1";
        const store = new HandleStore(
            backend,
            () => user,
            () => 5
        );
        expect(await store.save("t1", [{ relativeKey: "/a.bin", origin: origin() }])).toBe(true);
        expect(backend.records.get("t1")?.userId).toBe("u1");
        expect(await store.get("t1")).toBeDefined();
        user = "u2";
        expect(await store.get("t1")).toBeUndefined();
    });

    it("saves nothing without a user or without origins, and never throws", async () => {
        const backend = new MemoryHandleBackend();
        expect(
            await new HandleStore(
                backend,
                () => "",
                () => 1
            ).save("t", [])
        ).toBe(false);
        expect(
            await new HandleStore(
                backend,
                () => "u",
                () => 1
            ).save("t", [{ relativeKey: "/a", origin: undefined }])
        ).toBe(false);
        const failing = new MemoryHandleBackend();
        failing.put = async () => {
            throw new Error("DataCloneError");
        };
        expect(
            await new HandleStore(
                failing,
                () => "u",
                () => 1
            ).save("t", [{ relativeKey: "/a", origin: origin() }])
        ).toBe(false);
    });
});

describe("file origins and feature detection", () => {
    it("remembers where a File came from", () => {
        const file = new File(["x"], "a.bin");
        expect(originOf(file)).toBeUndefined();
        const handle = fileHandle("a.bin", 1);
        registerFileOrigin(file, { kind: "file", handle });
        expect(originOf(file)).toEqual({ kind: "file", handle });
        expect(originOf(null)).toBeUndefined();
    });

    it("is supported only when the pickers and IndexedDB exist", () => {
        const w = window as any;
        expect(handlesSupported()).toBe(false);
        w.showDirectoryPicker = () => undefined;
        w.showOpenFilePicker = () => undefined;
        const had = (globalThis as any).indexedDB;
        (globalThis as any).indexedDB = {};
        expect(handlesSupported()).toBe(true);
        delete w.showDirectoryPicker;
        expect(handlesSupported()).toBe(false);
        delete w.showOpenFilePicker;
        (globalThis as any).indexedDB = had;
    });
});

describe("purging saved handles with the transfers", () => {
    const tItem = (id: string, userId: string, expiresAt?: number): TransferItem => ({
        id,
        userId,
        sessionId: "s",
        databaseId: "db",
        assetId: "a",
        completionMode: "autoMove",
        state: "needsFiles",
        createdAt: 1,
        expiresAt,
        files: [],
        canResume: false,
        canAbort: false,
    });
    const rec = (id: string, userId: string, createdAt = 1) => ({
        id,
        userId,
        createdAt,
        directories: [],
        files: [{ relativeKey: "/a", handle: fileHandle("a", 1) }],
    });
    const setup = async (items: TransferItem[], records: ReturnType<typeof rec>[]) => {
        const items_ = new MemoryBackend();
        const handles = new MemoryHandleBackend();
        const persistence = new TransferPersistence(items_, undefined, handles);
        await items_.putMany(items as any);
        for (const r of records) await handles.put(r as any);
        return { persistence, handles, items_ };
    };

    it("removes the handles with the item", async () => {
        const { persistence, handles } = await setup([], [rec("t1", "u1")]);
        persistence.markRemoved("t1");
        await persistence.flushNow();
        expect(handles.records.has("t1")).toBe(false);
    });

    it("removes the handles of an expired item and of another user's item at load", async () => {
        const { persistence, handles } = await setup(
            [tItem("old", "u1", 100), tItem("other", "u2"), tItem("keep", "u1", 10_000)],
            [rec("old", "u1"), rec("other", "u2"), rec("keep", "u1")]
        );
        await persistence.loadForUser("u1", 1000);
        expect([...handles.records.keys()]).toEqual(["keep"]);
    });

    it("removes another user's handles even when they have no item, and old orphans", async () => {
        const { persistence, handles } = await setup(
            [tItem("keep", "u1")],
            [
                rec("keep", "u1"),
                rec("theirs", "u2", 999_999_999),
                rec("orphan-old", "u1", 1),
                rec("orphan-new", "u1", 999_999_000),
            ]
        );
        await persistence.loadForUser("u1", 1_000_000_000);
        expect([...handles.records.keys()].sort()).toEqual(["keep", "orphan-new"]);
    });

    it("empties the handles at sign-out", async () => {
        const { persistence, handles } = await setup([], [rec("t1", "u1"), rec("t2", "u1")]);
        await persistence.purgeAll();
        expect(handles.records.size).toBe(0);
    });
});
