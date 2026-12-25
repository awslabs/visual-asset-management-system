/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

jest.mock("./index", () => ({
    currentUserKey: () => "user-1",
    getStreamScheduler: jest.fn(),
}));
jest.mock("../utils/sessionManager", () => ({ registerSignOutHook: jest.fn() }));

import { StreamScheduler } from "./scheduler";
import { DownloadQueue, buildDownloadSnapshot, type DownloadItem } from "./downloads";

function memoryStorage() {
    const data = new Map<string, string>();
    return {
        data,
        getItem: (k: string) => data.get(k) ?? null,
        setItem: (k: string, v: string) => void data.set(k, v),
        removeItem: (k: string) => void data.delete(k),
    };
}

function make(scheduler = new StreamScheduler(2), user = "user-1") {
    const storage = memoryStorage();
    const queue = new DownloadQueue({
        scheduler: () => scheduler,
        userId: () => user,
        storage: () => storage,
        online: () => true,
    });
    return { queue, storage, scheduler };
}

const request = (name: string, retry?: () => void) => ({
    databaseId: "db",
    assetId: "asset",
    fileName: name,
    sizeBytes: 100,
    retry,
});

describe("DownloadQueue", () => {
    it("moves an item from queued to active to succeeded and reports progress", async () => {
        const { queue } = make();
        const h = queue.begin(request("a.bin"));
        expect(queue.get(h.id)?.state).toBe("queued");
        await h.acquire();
        expect(queue.get(h.id)?.state).toBe("active");
        h.progress(40, 100);
        expect(queue.get(h.id)?.bytesDone).toBe(40);
        h.succeed();
        expect(queue.get(h.id)?.state).toBe("succeeded");
        expect(queue.get(h.id)?.bytesDone).toBe(100);
        expect(queue.getSnapshot().activeCount).toBe(0);
    });

    it("shows retrying, then active again on the next progress", async () => {
        const { queue } = make();
        const h = queue.begin(request("a.bin"));
        await h.acquire();
        h.retrying();
        expect(queue.get(h.id)?.state).toBe("retrying");
        h.progress(10, 100);
        expect(queue.get(h.id)?.state).toBe("active");
    });

    it("shows offline when the device is offline", async () => {
        const scheduler = new StreamScheduler(2);
        const queue = new DownloadQueue({
            scheduler: () => scheduler,
            userId: () => "user-1",
            storage: () => memoryStorage(),
            online: () => false,
        });
        const h = queue.begin(request("a.bin"));
        await h.acquire();
        h.retrying();
        expect(queue.get(h.id)?.state).toBe("offline");
    });

    it("flags a download that cannot resume", async () => {
        const { queue } = make();
        const h = queue.begin(request("a.bin"));
        await h.acquire();
        h.notResumable();
        expect(queue.get(h.id)?.resumable).toBe(false);
    });

    it("takes streams from the shared scheduler, so uploads and downloads share one cap", async () => {
        const scheduler = new StreamScheduler(2);
        const { queue } = make(scheduler);
        // An upload part holds one of the two streams.
        const uploadRelease = await scheduler.acquire();
        const first = queue.begin(request("a.bin"));
        const second = queue.begin(request("b.bin"));
        await first.acquire();
        expect(scheduler.inFlight).toBe(2);
        let secondStarted = false;
        const waiting = second.acquire().then(() => (secondStarted = true));
        await Promise.resolve();
        expect(secondStarted).toBe(false);
        expect(queue.get(second.id)?.state).toBe("queued");
        // Finishing the upload part frees a stream for the queued download.
        uploadRelease();
        await waiting;
        expect(queue.get(second.id)?.state).toBe("active");
        first.succeed();
        second.succeed();
        expect(scheduler.inFlight).toBe(0);
    });

    it("cancels a queued item without it ever taking a stream", async () => {
        const scheduler = new StreamScheduler(2);
        const { queue } = make(scheduler);
        const holdA = await scheduler.acquire();
        const holdB = await scheduler.acquire();
        const h = queue.begin(request("a.bin"));
        const acquiring = h.acquire();
        queue.cancel(h.id);
        await expect(acquiring).rejects.toMatchObject({ name: "AbortError" });
        expect(queue.get(h.id)?.state).toBe("cancelled");
        expect(h.cancelled).toBe(true);
        holdA();
        holdB();
        expect(scheduler.inFlight).toBe(0);
    });

    it("cancels a running item: the signal aborts and the stream is given back", async () => {
        const { queue, scheduler } = make();
        const h = queue.begin(request("a.bin"));
        await h.acquire();
        queue.cancel(h.id);
        expect(h.signal.aborted).toBe(true);
        expect(scheduler.inFlight).toBe(0);
        // A late success or failure from the aborted download does not change the cancelled row.
        h.fail("late");
        expect(queue.get(h.id)?.state).toBe("cancelled");
    });

    it("retries a failed item by running the download again as a new item", async () => {
        const { queue } = make();
        const run = jest.fn();
        const h = queue.begin(request("a.bin", run));
        await h.acquire();
        h.fail("The connection was lost");
        expect(queue.get(h.id)?.state).toBe("failed");
        expect(queue.get(h.id)?.message).toBe("The connection was lost");
        queue.retry(h.id);
        expect(run).toHaveBeenCalledTimes(1);
        expect(queue.get(h.id)).toBeUndefined();
    });

    it("does not retry without a way to run again, or an item that is still running", async () => {
        const { queue } = make();
        const run = jest.fn();
        const noRun = queue.begin(request("a.bin"));
        await noRun.acquire();
        noRun.fail("x");
        queue.retry(noRun.id);
        const running = queue.begin(request("b.bin", run));
        await running.acquire();
        queue.retry(running.id);
        expect(run).not.toHaveBeenCalled();
        expect(queue.get(noRun.id)?.canRetry).toBe(false);
    });

    it("keeps a running row as it was when the page unloads, so a failure from the aborted request is not stored (W6B-D2)", async () => {
        const { queue, storage } = make();
        const running = queue.begin(request("running.bin"));
        await running.acquire();
        running.progress(30, 100);
        // The page is going away: the browser aborts the request, and the abort reaches the row as a failure.
        queue.freeze();
        running.fail("The first request was not readable.");
        expect([...storage.data.values()].join("\n")).not.toContain("not readable");

        const reloaded = new DownloadQueue({
            scheduler: () => new StreamScheduler(2),
            userId: () => "user-1",
            storage: () => storage,
        });
        reloaded.load();
        const row = reloaded.getSnapshot().items[0];
        expect(row.state).toBe("interrupted");
        expect(row.message).toBeUndefined();
        expect(row.canRetry).toBe(false);
    });

    it("looks the asset's name up for a download whose surface gave none, and keeps the id when it cannot (W6B-D4)", async () => {
        const storage = new Map<string, string>();
        const lookup = jest.fn(async (_db: string, id: string) =>
            id === "a1" ? "Boom Box" : undefined
        );
        const queue = new DownloadQueue({
            scheduler: () => new StreamScheduler(2),
            userId: () => "user-1",
            storage: () => ({
                getItem: (k: string) => storage.get(k) ?? null,
                setItem: (k: string, v: string) => void storage.set(k, v),
                removeItem: (k: string) => void storage.delete(k),
            }),
            assetName: lookup,
        });
        const named = queue.begin({ databaseId: "db", assetId: "a1", fileName: "x", sizeBytes: 1 });
        const unknown = queue.begin({
            databaseId: "db",
            assetId: "a2",
            fileName: "y",
            sizeBytes: 1,
        });
        const given = queue.begin({
            databaseId: "db",
            assetId: "a3",
            assetLabel: "Given",
            fileName: "z",
            sizeBytes: 1,
        });
        await Promise.resolve();
        await Promise.resolve();
        expect(queue.get(named.id)?.assetLabel).toBe("Boom Box");
        expect(queue.get(unknown.id)?.assetLabel).toBeUndefined();
        expect(queue.get(given.id)?.assetLabel).toBe("Given");
        expect(lookup).not.toHaveBeenCalledWith("db", "a3");
    });

    it("stores no URL or token, and a reload turns an unfinished row into Interrupted", async () => {
        const { queue, storage } = make();
        const done = queue.begin(request("done.bin"));
        await done.acquire();
        done.succeed();
        const running = queue.begin(request("running.bin"));
        await running.acquire();
        running.progress(30, 100);
        running.retrying();

        const raw = [...storage.data.values()].join("\n");
        expect(raw).toContain("running.bin");
        expect(raw).not.toMatch(/https?:|X-Amz|token|Bearer|Signature/i);

        // A new page session reads the stored rows.
        const reloaded = new DownloadQueue({
            scheduler: () => new StreamScheduler(2),
            userId: () => "user-1",
            storage: () => storage,
        });
        reloaded.load();
        const items = reloaded.getSnapshot().items;
        const byName = Object.fromEntries(items.map((i) => [i.fileName, i]));
        expect(byName["done.bin"].state).toBe("succeeded");
        expect(byName["running.bin"].state).toBe("interrupted");
        expect(byName["running.bin"].canRetry).toBe(false);
        expect(reloaded.getSnapshot().activeCount).toBe(0);
        // Dismiss removes the row.
        reloaded.dismiss(byName["running.bin"].id);
        expect(reloaded.getSnapshot().items).toHaveLength(1);
    });

    it("does not show another user's stored rows", () => {
        const { queue, storage } = make();
        const h = queue.begin(request("mine.bin"));
        h.fail("x");
        const other = new DownloadQueue({
            scheduler: () => new StreamScheduler(2),
            userId: () => "user-2",
            storage: () => storage,
        });
        other.load();
        expect(other.getSnapshot().items).toHaveLength(0);
    });

    it("purge forgets the rows and the stored copy and stops running downloads", async () => {
        const { queue, storage, scheduler } = make();
        const h = queue.begin(request("a.bin"));
        await h.acquire();
        queue.purge();
        expect(h.signal.aborted).toBe(true);
        expect(scheduler.inFlight).toBe(0);
        expect(queue.getSnapshot().items).toHaveLength(0);
        expect(storage.data.size).toBe(0);
    });
});

describe("buildDownloadSnapshot", () => {
    const item = (over: Partial<DownloadItem>): DownloadItem => ({
        id: "x",
        userId: "u",
        databaseId: "d",
        assetId: "a",
        fileName: "f",
        sizeBytes: 100,
        bytesDone: 0,
        state: "active",
        resumable: true,
        createdAt: 1,
        canRetry: false,
        ...over,
    });

    it("counts only unfinished items in the totals", () => {
        const snapshot = buildDownloadSnapshot([
            item({ id: "1", bytesDone: 50 }),
            item({ id: "2", bytesDone: 0, state: "queued" }),
            item({ id: "3", state: "succeeded", bytesDone: 100 }),
            item({ id: "4", state: "interrupted", bytesDone: 10 }),
        ]);
        expect(snapshot.activeCount).toBe(2);
        expect(snapshot.openBytesTotal).toBe(200);
        expect(snapshot.openBytesDone).toBe(50);
        expect(snapshot.aggregatePercent).toBe(25);
    });
});
