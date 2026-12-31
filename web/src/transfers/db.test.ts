/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, render, screen } from "@testing-library/react";
import {
    TransferDbBlockedError,
    __resetTransfersDbForTests,
    getTransfersDb,
    isTransferStorageBlocked,
} from "./db";
import { IndexedDbHandleBackend } from "./handleStore";
import { IndexedDbBackend } from "./persistence";
import { StorageBlockedNotice } from "./StorageNotice";

/** A fake indexedDB whose open request the test drives by hand. */
function fakeIndexedDb() {
    const requests: any[] = [];
    (globalThis as any).indexedDB = {
        open: jest.fn(() => {
            const request: any = {};
            requests.push(request);
            return request;
        }),
    };
    const fakeDb = () => ({
        objectStoreNames: { contains: () => true },
        close: jest.fn(),
        onversionchange: null as any,
        onclose: null as any,
    });
    return { requests, fakeDb };
}

describe("transfer database connection (#2932, S8-D1)", () => {
    const original = (globalThis as any).indexedDB;
    beforeEach(() => __resetTransfersDbForTests());
    afterEach(() => {
        (globalThis as any).indexedDB = original;
    });

    it("opens on demand and reuses the connection", async () => {
        const { requests, fakeDb } = fakeIndexedDb();
        const first = getTransfersDb();
        const db = fakeDb();
        requests[0].result = db;
        requests[0].onsuccess();
        expect(await first).toBe(db);
        expect(await getTransfersDb()).toBe(db);
        expect(requests).toHaveLength(1);
    });

    it("closes on versionchange and opens again on the next use", async () => {
        const { requests, fakeDb } = fakeIndexedDb();
        const first = getTransfersDb();
        const db = fakeDb();
        requests[0].result = db;
        requests[0].onsuccess();
        await first;
        db.onversionchange();
        expect(db.close).toHaveBeenCalled();
        const second = getTransfersDb();
        const db2 = fakeDb();
        requests[1].result = db2;
        requests[1].onsuccess();
        expect(await second).toBe(db2);
    });

    it("refuses with a blocked error instead of waiting, and flags the tab", async () => {
        const { requests } = fakeIndexedDb();
        const attempt = getTransfersDb();
        requests[0].onblocked();
        await expect(attempt).rejects.toBeInstanceOf(TransferDbBlockedError);
        expect(isTransferStorageBlocked()).toBe(true);
        // Later calls are refused at once, without a new open.
        await expect(getTransfersDb()).rejects.toBeInstanceOf(TransferDbBlockedError);
        expect(requests).toHaveLength(1);
    });

    it("closes the waiting connection when the old tab finally lets it through", async () => {
        const { requests, fakeDb } = fakeIndexedDb();
        const attempt = getTransfersDb();
        requests[0].onblocked();
        await attempt.catch(() => undefined);
        const db = fakeDb();
        requests[0].result = db;
        requests[0].onsuccess();
        expect(db.close).toHaveBeenCalled();
    });

    it("keeps the queue's records in memory for this tab while blocked", async () => {
        const { requests } = fakeIndexedDb();
        const items = new IndexedDbBackend();
        const handles = new IndexedDbHandleBackend();
        const write = items.putMany([{ id: "i1", userId: "u" } as any]);
        requests[0].onblocked();
        await write;
        expect((await items.all()).map((r) => r.id)).toEqual(["i1"]);
        await handles.put({ id: "i1", userId: "u", createdAt: 1, directories: [], files: [] });
        expect((await handles.get("i1"))?.id).toBe("i1");
        await items.remove(["i1"]);
        expect(await items.all()).toEqual([]);
        await handles.clear();
        expect(await handles.all()).toEqual([]);
        expect(requests).toHaveLength(1);
    });

    it("shows the close-other-tabs text once blocked and nothing before", async () => {
        const { requests } = fakeIndexedDb();
        render(React.createElement(StorageBlockedNotice));
        expect(screen.queryByTestId("transfer-storage-blocked")).toBeNull();
        const attempt = getTransfersDb();
        await act(async () => {
            requests[0].onblocked();
            await attempt.catch(() => undefined);
        });
        expect(screen.getByTestId("transfer-storage-blocked").textContent).toMatch(
            /Close the other VAMS tabs/
        );
    });
});
