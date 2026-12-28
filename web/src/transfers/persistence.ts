/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { ORPHAN_HANDLE_MS } from "../common/constants/transfers";
import type { TransferFile, TransferItem } from "./types";
import type { HandleBackend } from "./handleStore";
import { ITEM_STORE, withTransfersDb } from "./db";

export { DB_NAME } from "./db";
const STORE = ITEM_STORE;
export const FLUSH_INTERVAL_MS = 1_500;

/** What is written for a file. A fixed list of fields: nothing else reaches the store. */
export interface PersistedFile {
    relativeKey: string;
    sizeBytes: number;
    lastModified: number;
    contentType?: string;
    fileId?: string;
    partCount?: number;
    partSizeBytes?: number;
    state: TransferFile["state"];
    changed?: boolean;
    fingerprint?: string;
    notices?: { code: string; segment?: string }[];
}

export interface PersistedItem {
    id: string;
    userId: string;
    sessionId?: string;
    databaseId: string;
    assetId: string;
    assetLabel?: string;
    completionMode: TransferItem["completionMode"];
    state: TransferItem["state"];
    createdAt: number;
    expiresAt?: number;
    files: PersistedFile[];
}

/**
 * Copy an item to its stored form by naming each field. A presigned URL, a token or any other field
 * an item might gain later is dropped here, so none of them can reach the store (R24).
 */
export function toPersisted(item: TransferItem): PersistedItem {
    return {
        id: item.id,
        userId: item.userId,
        sessionId: item.sessionId,
        databaseId: item.databaseId,
        assetId: item.assetId,
        assetLabel: item.assetLabel,
        completionMode: item.completionMode,
        state: item.state,
        createdAt: item.createdAt,
        expiresAt: item.expiresAt,
        files: item.files.map((file) => ({
            relativeKey: file.relativeKey,
            sizeBytes: file.sizeBytes,
            lastModified: file.lastModified,
            contentType: file.contentType,
            fileId: file.fileId,
            partCount: file.partCount,
            partSizeBytes: file.partSizeBytes,
            state: file.state,
            changed: file.changed,
            fingerprint: file.fingerprint,
            notices: file.notices?.map((notice) => ({
                code: notice.code,
                segment: notice.segment,
            })),
        })),
    };
}

/** The storage the queue needs. IndexedDB in the browser, a Map in tests. */
export interface TransferBackend {
    putMany(records: PersistedItem[]): Promise<void>;
    remove(ids: string[]): Promise<void>;
    all(): Promise<PersistedItem[]>;
    clear(): Promise<void>;
}

export class MemoryBackend implements TransferBackend {
    readonly records = new Map<string, string>();
    async putMany(records: PersistedItem[]): Promise<void> {
        // Stored as text, like a structured clone, so a caller cannot mutate it afterwards.
        records.forEach((record) => this.records.set(record.id, JSON.stringify(record)));
    }
    async remove(ids: string[]): Promise<void> {
        ids.forEach((id) => this.records.delete(id));
    }
    async all(): Promise<PersistedItem[]> {
        return [...this.records.values()].map((text) => JSON.parse(text));
    }
    async clear(): Promise<void> {
        this.records.clear();
    }
}

export class IndexedDbBackend implements TransferBackend {
    /** Used for this tab when another tab blocks the database upgrade (see db.ts). */
    private memory = new MemoryBackend();

    private run<T>(
        mode: IDBTransactionMode,
        work: (store: IDBObjectStore) => IDBRequest<T> | void,
        fallback: () => Promise<T | undefined>
    ): Promise<T | undefined> {
        return withTransfersDb<T | undefined>(
            (db) =>
                new Promise((resolve, reject) => {
                    const tx = db.transaction(STORE, mode);
                    const request = work(tx.objectStore(STORE));
                    tx.oncomplete = () => resolve(request ? (request.result as T) : undefined);
                    tx.onerror = () => reject(tx.error);
                    tx.onabort = () => reject(tx.error);
                }),
            fallback
        );
    }

    async putMany(records: PersistedItem[]): Promise<void> {
        await this.run(
            "readwrite",
            (store) => {
                records.forEach((record) => store.put(record));
            },
            () => this.memory.putMany(records)
        );
    }

    async remove(ids: string[]): Promise<void> {
        await this.run(
            "readwrite",
            (store) => {
                ids.forEach((id) => store.delete(id));
            },
            () => this.memory.remove(ids)
        );
    }

    async all(): Promise<PersistedItem[]> {
        return (
            ((await this.run(
                "readonly",
                (store) => store.getAll(),
                () => this.memory.all()
            )) as PersistedItem[]) ?? []
        );
    }

    async clear(): Promise<void> {
        await this.run(
            "readwrite",
            (store) => {
                store.clear();
            },
            () => this.memory.clear()
        );
    }
}

/**
 * Writes state transitions in batches. `markDirty` records that an item changed; the next flush (every
 * FLUSH_INTERVAL_MS, or on `flushNow`) writes the latest copy of each dirty item once. Progress ticks
 * are not stored: a part's bytes are never a transition.
 */
export class TransferPersistence {
    private dirty = new Map<string, TransferItem>();
    private removed = new Set<string>();
    private timer: ReturnType<typeof setTimeout> | null = null;
    private inFlight: Promise<void> = Promise.resolve();

    constructor(
        private backend: TransferBackend,
        private schedule: (fn: () => void, ms: number) => ReturnType<typeof setTimeout> = (
            fn,
            ms
        ) => setTimeout(fn, ms),
        /** Saved file and folder handles of the same items. Removed whenever their item is. */
        private handles?: HandleBackend
    ) {}

    markDirty(item: TransferItem): void {
        this.removed.delete(item.id);
        this.dirty.set(item.id, item);
        if (!this.timer) {
            this.timer = this.schedule(() => {
                this.timer = null;
                void this.flushNow();
            }, FLUSH_INTERVAL_MS);
        }
    }

    markRemoved(id: string): void {
        this.dirty.delete(id);
        this.removed.add(id);
        void this.handles?.remove([id]).catch(() => undefined);
        if (!this.timer) {
            this.timer = this.schedule(() => {
                this.timer = null;
                void this.flushNow();
            }, FLUSH_INTERVAL_MS);
        }
    }

    flushNow(): Promise<void> {
        if (this.timer) {
            clearTimeout(this.timer);
            this.timer = null;
        }
        const writes = [...this.dirty.values()].map(toPersisted);
        const deletes = [...this.removed];
        this.dirty.clear();
        this.removed.clear();
        this.inFlight = this.inFlight
            .then(async () => {
                if (writes.length) await this.backend.putMany(writes);
                if (deletes.length) await this.backend.remove(deletes);
            })
            .catch(() => {
                // A failed write loses a resume hint, never the transfer itself.
            });
        return this.inFlight;
    }

    /** Load this user's records. Another user's records are deleted (user mismatch). */
    async loadForUser(userId: string, now: number): Promise<PersistedItem[]> {
        let records: PersistedItem[];
        try {
            records = await this.backend.all();
        } catch {
            return [];
        }
        const keep: PersistedItem[] = [];
        const drop: string[] = [];
        for (const record of records) {
            const expired = record.expiresAt !== undefined && record.expiresAt <= now;
            if (record.userId !== userId || expired) drop.push(record.id);
            else keep.push(record);
        }
        if (drop.length) await this.backend.remove(drop).catch(() => undefined);
        if (this.handles)
            await this.purgeHandles(userId, drop, new Set(keep.map((r) => r.id)), now);
        return keep;
    }

    /**
     * Remove the saved handles of dropped items, of other users, and of items that no longer exist (an
     * upload that finished before its record was written). A recent record is kept: its item may not be
     * written yet.
     */
    private async purgeHandles(
        userId: string,
        dropped: string[],
        live: Set<string>,
        now: number
    ): Promise<void> {
        try {
            const stale = new Set(dropped);
            for (const record of await this.handles!.all()) {
                if (record.userId !== userId) stale.add(record.id);
                else if (!live.has(record.id) && now - record.createdAt > ORPHAN_HANDLE_MS)
                    stale.add(record.id);
            }
            if (stale.size) await this.handles!.remove([...stale]);
        } catch {
            // Handles are a convenience; a failed cleanup is retried at the next load.
        }
    }

    /** Empty the store, after sign-out once revokeSession() has resolved. */
    async purgeAll(): Promise<void> {
        this.dirty.clear();
        this.removed.clear();
        if (this.timer) clearTimeout(this.timer);
        this.timer = null;
        await this.inFlight;
        await this.backend.clear().catch(() => undefined);
        await this.handles?.clear().catch(() => undefined);
    }
}

/**
 * Match a re-selected file to a stored one by path and size. A different size means the file changed. A
 * different modification time alone never does: a copy of the same bytes (re-downloaded, re-exported) gets a
 * new time. Same size with different bytes is found by the content fingerprint, which the engine compares.
 */
export function matchesStored(
    stored: Pick<TransferFile, "relativeKey" | "sizeBytes">,
    candidate: { relativeKey: string; sizeBytes: number }
): "same" | "changed" | "other" {
    if (stored.relativeKey !== candidate.relativeKey) return "other";
    return stored.sizeBytes === candidate.sizeBytes ? "same" : "changed";
}
