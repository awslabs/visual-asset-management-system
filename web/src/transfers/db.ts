/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

export const DB_NAME = "vams-transfers";
export const ITEM_STORE = "items";
/** Saved file-system handles, one record per transfer (handleStore.ts). Version 2 of the database. */
export const HANDLE_STORE = "handles";
const DB_VERSION = 2;

/** Open the transfer database, creating whichever store is missing. Shared by the item and handle stores. */
export function openTransfersDb(): Promise<IDBDatabase> {
    return new Promise((resolve, reject) => {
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
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
    });
}
