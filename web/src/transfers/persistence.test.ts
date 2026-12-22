/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    FLUSH_INTERVAL_MS,
    MemoryBackend,
    TransferPersistence,
    matchesStored,
    toPersisted,
} from "./persistence";
import type { TransferItem } from "./types";

function item(overrides: Partial<TransferItem> = {}): TransferItem {
    return {
        id: "i1",
        userId: "u1",
        sessionId: "s1",
        databaseId: "db",
        assetId: "a",
        completionMode: "autoMove",
        state: "active",
        createdAt: 1,
        files: [
            {
                relativeKey: "x.bin",
                sizeBytes: 10,
                lastModified: 3,
                state: "uploading",
                partsDone: 2,
                bytesDone: 7,
            },
        ],
        canResume: true,
        canAbort: true,
        ...overrides,
    };
}

describe("what is stored", () => {
    it("holds no URL, token or progress, even when an item carries extra fields", () => {
        const dirty: any = item({ message: "see https://x.example/y?X-Amz-Signature=abc" });
        dirty.uploadUrl = "https://bucket/k?X-Amz-Signature=secret";
        dirty.token = "Bearer eyJ";
        dirty.files[0].url = "https://bucket/k?X-Amz-Credential=abc";
        dirty.files[0].etag = "e";
        const text = JSON.stringify(toPersisted(dirty));
        expect(text).not.toMatch(/X-Amz|https?:|Bearer|eyJ|token|url/i);
        expect(text).not.toContain("bytesDone");
        expect(text).not.toContain("message");
    });
});

describe("TransferPersistence", () => {
    beforeEach(() => jest.useFakeTimers());
    afterEach(() => jest.useRealTimers());

    it("writes state transitions in one batch every 1.5 seconds", async () => {
        const backend = new MemoryBackend();
        const spy = jest.spyOn(backend, "putMany");
        const persistence = new TransferPersistence(backend);
        const one = item();
        persistence.markDirty(one);
        one.state = "paused";
        persistence.markDirty(one);
        persistence.markDirty(item({ id: "i2" }));
        expect(spy).not.toHaveBeenCalled();
        jest.advanceTimersByTime(FLUSH_INTERVAL_MS);
        await persistence.flushNow();
        expect(spy).toHaveBeenCalledTimes(1);
        expect(spy.mock.calls[0][0]).toHaveLength(2);
        expect(JSON.parse(backend.records.get("i1")!).state).toBe("paused");
    });

    it("deletes removed items at the next flush", async () => {
        const backend = new MemoryBackend();
        const persistence = new TransferPersistence(backend);
        persistence.markDirty(item());
        await persistence.flushNow();
        persistence.markRemoved("i1");
        await persistence.flushNow();
        expect(backend.records.size).toBe(0);
    });

    it("drops another user's records and expired records on load", async () => {
        const backend = new MemoryBackend();
        await backend.putMany([
            toPersisted(item({ id: "mine" })),
            toPersisted(item({ id: "theirs", userId: "u2" })),
            toPersisted(item({ id: "old", expiresAt: 50 })),
        ]);
        const persistence = new TransferPersistence(backend);
        const kept = await persistence.loadForUser("u1", 100);
        expect(kept.map((r) => r.id)).toEqual(["mine"]);
        expect([...backend.records.keys()]).toEqual(["mine"]);
    });

    it("purges everything, including writes still waiting", async () => {
        const backend = new MemoryBackend();
        const persistence = new TransferPersistence(backend);
        persistence.markDirty(item());
        await persistence.purgeAll();
        jest.advanceTimersByTime(FLUSH_INTERVAL_MS * 2);
        await persistence.flushNow();
        expect(backend.records.size).toBe(0);
    });
});

describe("matchesStored", () => {
    const stored = { relativeKey: "d/x.bin", sizeBytes: 10, lastModified: 3 };
    it("matches on path, size and time", () => {
        expect(
            matchesStored(stored, { relativeKey: "d/x.bin", sizeBytes: 10, lastModified: 3 })
        ).toBe("same");
    });
    it("reports a changed size or time as changed", () => {
        expect(
            matchesStored(stored, { relativeKey: "d/x.bin", sizeBytes: 11, lastModified: 3 })
        ).toBe("changed");
        expect(
            matchesStored(stored, { relativeKey: "d/x.bin", sizeBytes: 10, lastModified: 4 })
        ).toBe("changed");
    });
    it("ignores another path", () => {
        expect(
            matchesStored(stored, { relativeKey: "d/y.bin", sizeBytes: 10, lastModified: 3 })
        ).toBe("other");
    });
});

describe("default timer (browser behaviour)", () => {
    it("calls setTimeout without the persistence object as `this`", () => {
        // A browser throws "Illegal invocation" when setTimeout is called with another object as this;
        // Node does not, so the stand-in checks it.
        const spy = jest
            .spyOn(globalThis, "setTimeout")
            .mockImplementation(function (this: unknown) {
                if (this !== undefined && this !== globalThis)
                    throw new TypeError("Illegal invocation");
                return 0 as any;
            } as any);
        try {
            const persistence = new TransferPersistence(new MemoryBackend());
            expect(() => persistence.markDirty(item())).not.toThrow();
            expect(() => persistence.markRemoved("i1")).not.toThrow();
        } finally {
            spy.mockRestore();
        }
    });
});
