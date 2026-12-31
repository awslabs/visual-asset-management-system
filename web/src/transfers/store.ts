/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { TERMINAL_STATES, TransferItem, TransferSnapshot } from "./types";

const PROGRESS_NOTIFY_MS = 250;

/** The items the tab knows about, with a stable snapshot for useSyncExternalStore. */
export class TransferStore {
    private items = new Map<string, TransferItem>();
    private listeners = new Set<() => void>();
    private snapshot: TransferSnapshot = emptySnapshot();
    private timer: ReturnType<typeof setTimeout> | null = null;

    get(id: string): TransferItem | undefined {
        return this.items.get(id);
    }

    all(): TransferItem[] {
        return [...this.items.values()];
    }

    /** Add or replace an item and tell subscribers now. */
    put(item: TransferItem): void {
        this.items.set(item.id, item);
        this.notify(true);
    }

    remove(id: string): void {
        if (this.items.delete(id)) this.notify(true);
    }

    clear(): void {
        this.items.clear();
        this.notify(true);
    }

    /** A byte-progress change. Subscribers hear about it at most every PROGRESS_NOTIFY_MS. */
    touch(): void {
        this.notify(false);
    }

    /** A state change. Subscribers hear about it now. */
    changed(): void {
        this.notify(true);
    }

    subscribe = (listener: () => void): (() => void) => {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
    };

    getSnapshot = (): TransferSnapshot => this.snapshot;

    private notify(immediate: boolean): void {
        if (immediate) {
            if (this.timer) clearTimeout(this.timer);
            this.timer = null;
            this.publish();
            return;
        }
        if (this.timer) return;
        this.timer = setTimeout(() => {
            this.timer = null;
            this.publish();
        }, PROGRESS_NOTIFY_MS);
    }

    private publish(): void {
        this.snapshot = buildSnapshot(this.all());
        this.listeners.forEach((listener) => listener());
    }
}

export function emptySnapshot(): TransferSnapshot {
    return { items: [], activeCount: 0, aggregatePercent: 0, needsAttention: false };
}

export function itemBytes(item: TransferItem): { total: number; done: number } {
    let total = 0;
    let done = 0;
    for (const file of item.files) {
        if (file.state === "skipped") continue;
        total += file.sizeBytes;
        done +=
            file.state === "done" || file.state === "uploaded" ? file.sizeBytes : file.bytesDone;
    }
    return { total, done: Math.min(done, total) };
}

export function buildSnapshot(list: TransferItem[]): TransferSnapshot {
    const items = [...list].sort((a, b) => a.createdAt - b.createdAt);
    // A session held elsewhere is listed but is not work this browser is doing: it adds no progress.
    const open = items.filter((item) => !TERMINAL_STATES.includes(item.state) && !item.remote);
    let total = 0;
    let done = 0;
    for (const item of open) {
        const bytes = itemBytes(item);
        total += bytes.total;
        done += bytes.done;
    }
    return {
        items: items.map((item) => ({ ...item })),
        activeCount: open.length,
        openBytesTotal: total,
        openBytesDone: done,
        aggregatePercent: total === 0 ? (open.length ? 0 : 100) : Math.floor((done / total) * 100),
        needsAttention: open.some(
            (item) => item.state === "signInRequired" || item.state === "needsFiles"
        ),
    };
}
