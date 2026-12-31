/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { TRANSFERS_DB_NAME } from "../common/constants/transfers";

export const DB_NAME = TRANSFERS_DB_NAME;
export const ITEM_STORE = "items";
/** Saved file-system handles, one record per transfer (handleStore.ts). Version 2 of the database. */
export const HANDLE_STORE = "handles";
const DB_VERSION = 2;

/**
 * The open request is held back by a connection another tab keeps at an older version, for example a tab
 * left open from the previous build. Thrown instead of waiting for that tab, so the queue never hangs.
 */
export class TransferDbBlockedError extends Error {
    constructor() {
        super("The transfer storage upgrade is blocked by another tab.");
        this.name = "TransferDbBlockedError";
    }
}

// ---- status the page can show -------------------------------------------------------------

let blocked = false;
const listeners = new Set<() => void>();

/** True once the upgrade was blocked: this tab keeps its transfers in memory only. */
export function isTransferStorageBlocked(): boolean {
    return blocked;
}

export function subscribeTransferStorage(listener: () => void): () => void {
    listeners.add(listener);
    return () => listeners.delete(listener);
}

function markBlocked(): void {
    if (blocked) return;
    blocked = true;
    listeners.forEach((listener) => listener());
}

// ---- the one shared connection --------------------------------------------------------------

let openDb: IDBDatabase | null = null;
let pending: Promise<IDBDatabase> | null = null;

/** @internal Test only: show or clear the blocked state (the Playwright harness shows the notice). */
export function __setStorageBlockedForTests(value: boolean): void {
    blocked = value;
    listeners.forEach((listener) => listener());
}

/** Forget the connection and the blocked state. Test only. */
export function __resetTransfersDbForTests(): void {
    openDb = null;
    pending = null;
    blocked = false;
    listeners.clear();
}

/**
 * The shared connection to the transfer database, opened on demand. It closes itself when another tab
 * asks for a newer version (`versionchange`), so this tab never holds up an upgrade, and the next call
 * opens it again. When an older tab holds the upgrade back (`blocked`) the call is refused with
 * TransferDbBlockedError and every later call is refused the same way for the life of the tab: the
 * request that is still waiting closes its connection as soon as it is let through.
 */
export function getTransfersDb(): Promise<IDBDatabase> {
    if (blocked) return Promise.reject(new TransferDbBlockedError());
    if (openDb) return Promise.resolve(openDb);
    if (pending) return pending;
    const attempt = new Promise<IDBDatabase>((resolve, reject) => {
        let settled = false;
        const request = indexedDB.open(DB_NAME, DB_VERSION);
        request.onupgradeneeded = () => {
            const db = request.result;
            if (!db.objectStoreNames.contains(ITEM_STORE)) {
                db.createObjectStore(ITEM_STORE, { keyPath: "id" });
            }
            if (!db.objectStoreNames.contains(HANDLE_STORE)) {
                db.createObjectStore(HANDLE_STORE, { keyPath: "id" });
            }
        };
        request.onblocked = () => {
            if (settled) return;
            settled = true;
            pending = null;
            markBlocked();
            reject(new TransferDbBlockedError());
        };
        request.onsuccess = () => {
            const db = request.result;
            db.onversionchange = () => {
                db.close();
                if (openDb === db) openDb = null;
            };
            db.onclose = () => {
                if (openDb === db) openDb = null;
            };
            if (settled) {
                // Let through after the caller was told it was blocked: step aside for the new version.
                db.close();
                return;
            }
            settled = true;
            openDb = db;
            pending = null;
            resolve(db);
        };
        request.onerror = () => {
            if (settled) return;
            settled = true;
            pending = null;
            reject(request.error);
        };
    });
    pending = attempt;
    return attempt;
}

/**
 * Run `work` on the connection, or `fallback` when the database is blocked by another tab. Any other
 * failure is the caller's, as before.
 */
export async function withTransfersDb<T>(
    work: (db: IDBDatabase) => Promise<T>,
    fallback: () => Promise<T>
): Promise<T> {
    let db: IDBDatabase;
    try {
        db = await getTransfersDb();
    } catch (error) {
        if (error instanceof TransferDbBlockedError) return fallback();
        throw error;
    }
    return work(db);
}
