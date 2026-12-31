/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useSyncExternalStore } from "react";
import { DOWNLOADS_MAX_STORED, DOWNLOADS_STORAGE_KEY } from "../common/constants/transfers";
import { fetchAsset } from "../services/APIService";
import { registerSignOutHook } from "../utils/sessionManager";
import { currentUserKey, getStreamScheduler } from "./index";
import type { StreamScheduler } from "./scheduler";

/**
 * Browser downloads in the transfer queue (#2938, part of #1528).
 *
 * Each file the page downloads to a chosen folder or file is one item here. The item shows in the top-bar
 * panel and on the Transfers page's Downloads segment with a state, progress, Retry and Cancel. An item
 * takes one stream from the same scheduler the upload parts use, so uploads and downloads share one cap.
 *
 * What is stored: only the row's text and numbers (`sessionStorage`, per signed-in user). Never a URL, a
 * token or file bytes. A page reload ends the download (the file handle's writable commits on close), so a
 * row that was still running when the tab went away comes back as "Interrupted" and the user downloads the
 * file again. A download that cannot resume (another browser engine, or a bucket that does not allow Range
 * and If-Match) is a plain item that says so.
 */

export type DownloadState =
    | "queued"
    | "active"
    | "retrying"
    | "offline"
    | "interrupted"
    | "succeeded"
    | "handedOff"
    | "failed"
    | "cancelled";

export const DOWNLOAD_TERMINAL_STATES: readonly DownloadState[] = [
    "interrupted",
    "succeeded",
    "handedOff",
    "failed",
    "cancelled",
];

export interface DownloadItem {
    id: string;
    userId: string;
    databaseId: string;
    assetId: string;
    assetLabel?: string;
    /** The file's path in the asset, as the user reads it. */
    fileName: string;
    sizeBytes: number;
    bytesDone: number;
    state: DownloadState;
    /** False when the download cannot pick up after a dropped connection (whole-file fallback). */
    resumable: boolean;
    /** True when the browser's own download manager owns the file (a plain link click): no progress here. */
    handoff?: boolean;
    /** A reason the user can act on. Never carries a URL. */
    message?: string;
    createdAt: number;
    /** True while this tab holds a way to run the download again (not after a reload). */
    canRetry: boolean;
    /** "processed": an archive from the Processed Download Queue, not a file of the asset. */
    kind?: "processed";
}

export interface DownloadSnapshot {
    items: DownloadItem[];
    /** Items that are not finished. */
    activeCount: number;
    openBytesTotal: number;
    openBytesDone: number;
    aggregatePercent: number;
}

export function emptyDownloadSnapshot(): DownloadSnapshot {
    return {
        items: [],
        activeCount: 0,
        openBytesTotal: 0,
        openBytesDone: 0,
        aggregatePercent: 0,
    };
}

export function buildDownloadSnapshot(list: DownloadItem[]): DownloadSnapshot {
    const items = [...list].sort((a, b) => a.createdAt - b.createdAt);
    const open = items.filter((item) => !DOWNLOAD_TERMINAL_STATES.includes(item.state));
    const total = open.reduce((sum, item) => sum + item.sizeBytes, 0);
    const done = open.reduce((sum, item) => sum + Math.min(item.bytesDone, item.sizeBytes), 0);
    return {
        items: items.map((item) => ({ ...item })),
        activeCount: open.length,
        openBytesTotal: total,
        openBytesDone: done,
        aggregatePercent: total === 0 ? (open.length ? 0 : 100) : Math.floor((done / total) * 100),
    };
}

/** What a surface hands over to start tracking one file's download. */
export interface BeginDownload {
    databaseId: string;
    assetId: string;
    assetLabel?: string;
    fileName: string;
    sizeBytes: number;
    /** Runs the whole download again. The queue's Retry calls it; leave it out when it cannot run again. */
    retry?: () => void;
    /** "processed": an archive from the Processed Download Queue, not a file of the asset. */
    kind?: "processed";
}

/** A download the browser performs itself, from a plain link (no File System Access API, or no Range). */
export type BeginHandoff = Omit<BeginDownload, "sizeBytes"> & { sizeBytes?: number };

/** The surface's handle on its item. */
export interface DownloadHandle {
    id: string;
    /** Aborted when the user cancels the item. */
    signal: AbortSignal;
    /** Waits for a stream (the cap shared with uploads). Rejects with AbortError on cancel. */
    acquire(): Promise<void>;
    /** Gives the stream back. Safe to call more than once. */
    release(): void;
    progress(loaded: number, total?: number): void;
    retrying(): void;
    /** Marks the download as one that cannot pick up after a dropped connection. */
    notResumable(): void;
    succeed(): void;
    fail(message: string): void;
    readonly cancelled: boolean;
}

export interface DownloadQueueDeps {
    scheduler: () => StreamScheduler;
    userId: () => string;
    storage?: () => Pick<Storage, "getItem" | "setItem" | "removeItem"> | null;
    online?: () => boolean;
    now?: () => number;
    /**
     * The asset's name for a download whose surface did not know it. A row shows the name, never the bare id;
     * the id stays the fallback while no name is known. A lookup that fails leaves the id.
     */
    assetName?: (databaseId: string, assetId: string) => Promise<string | undefined>;
}

const STORAGE_KEY = DOWNLOADS_STORAGE_KEY;
const MAX_STORED = DOWNLOADS_MAX_STORED;

let counter = 0;

export class DownloadQueue {
    private items = new Map<string, DownloadItem>();
    private controllers = new Map<string, AbortController>();
    private retries = new Map<string, () => void>();
    private releases = new Map<string, () => void>();
    private listeners = new Set<() => void>();
    private snapshot: DownloadSnapshot = emptyDownloadSnapshot();
    private loadedFor: string | null = null;
    /** True from `pagehide` on: the page is going away, so what it stored stays as it was. */
    private frozen = false;

    constructor(private deps: DownloadQueueDeps) {}

    subscribe = (listener: () => void): (() => void) => {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
    };

    getSnapshot = (): DownloadSnapshot => this.snapshot;

    get(id: string): DownloadItem | undefined {
        return this.items.get(id);
    }

    /** Loads the signed-in user's stored rows. Rows that were still running come back Interrupted. */
    load(): void {
        const user = this.deps.userId();
        if (!user || this.loadedFor === user) return;
        this.loadedFor = user;
        const storage = this.storage();
        if (!storage) return;
        try {
            const raw = storage.getItem(`${STORAGE_KEY}.${user}`);
            const rows: DownloadItem[] = raw ? JSON.parse(raw) : [];
            for (const row of rows) {
                if (!row?.id || row.userId !== user || this.items.has(row.id)) continue;
                const live = !DOWNLOAD_TERMINAL_STATES.includes(row.state);
                this.items.set(row.id, {
                    ...row,
                    state: live ? "interrupted" : row.state,
                    message: live ? undefined : row.message,
                    canRetry: false,
                });
            }
        } catch {
            // A damaged stored list is dropped; nothing in it is needed to download.
        }
        this.publish(true);
    }

    begin(request: BeginDownload): DownloadHandle {
        this.load();
        const id = `dl-${(this.deps.now ?? Date.now)()}-${++counter}`;
        const controller = new AbortController();
        const item: DownloadItem = {
            id,
            userId: this.deps.userId(),
            databaseId: request.databaseId,
            assetId: request.assetId,
            assetLabel: request.assetLabel,
            fileName: request.fileName,
            sizeBytes: request.sizeBytes,
            bytesDone: 0,
            state: "queued",
            resumable: true,
            createdAt: (this.deps.now ?? Date.now)(),
            canRetry: !!request.retry,
            ...(request.kind ? { kind: request.kind } : {}),
        };
        this.items.set(id, item);
        this.controllers.set(id, controller);
        if (!request.assetLabel) void this.resolveName(id, request.databaseId, request.assetId);
        if (request.retry) this.retries.set(id, request.retry);
        this.publish(true);

        const isOpen = () => {
            const current = this.items.get(id);
            return !!current && !DOWNLOAD_TERMINAL_STATES.includes(current.state);
        };
        const handle: DownloadHandle = {
            id,
            signal: controller.signal,
            acquire: async () => {
                const release = await this.deps.scheduler().acquire(controller.signal);
                if (controller.signal.aborted) {
                    release();
                    throw abortError();
                }
                this.releases.set(id, release);
                if (isOpen()) this.update(id, { state: "active" });
            },
            release: () => this.releaseStream(id),
            progress: (loaded, total) => {
                if (!isOpen()) return;
                const current = this.items.get(id)!;
                const patch: Partial<DownloadItem> = { bytesDone: loaded };
                if (total && total > 0 && total !== current.sizeBytes) patch.sizeBytes = total;
                if (current.state !== "active") patch.state = "active";
                this.update(id, patch, current.state === "active" ? "touch" : "now");
            },
            retrying: () => {
                if (!isOpen()) return;
                const online = (this.deps.online ?? defaultOnline)();
                this.update(id, { state: online ? "retrying" : "offline" });
            },
            notResumable: () => {
                if (isOpen()) this.update(id, { resumable: false });
            },
            succeed: () => {
                this.releaseStream(id);
                if (!isOpen()) return;
                const current = this.items.get(id)!;
                this.update(id, {
                    state: "succeeded",
                    bytesDone: current.sizeBytes,
                    message: undefined,
                });
            },
            fail: (message) => {
                this.releaseStream(id);
                if (!isOpen()) return;
                this.update(id, { state: "failed", message });
            },
            get cancelled() {
                return controller.signal.aborted;
            },
        };
        return handle;
    }

    /**
     * Lists a download the browser performs itself (a plain link click) as one item in the "Handed to browser" state (never "Complete": the file is not known to be on disk) when
     * the click handed the file over. The browser reports no progress for such a download, so the row has
     * no bar and no Cancel; it says the browser's own download list shows the progress. Retry starts the
     * plain download again.
     */
    recordHandoff(request: BeginHandoff): string {
        this.load();
        const id = `dl-${(this.deps.now ?? Date.now)()}-${++counter}`;
        const size = request.sizeBytes ?? 0;
        this.items.set(id, {
            id,
            userId: this.deps.userId(),
            databaseId: request.databaseId,
            assetId: request.assetId,
            assetLabel: request.assetLabel,
            fileName: request.fileName,
            sizeBytes: size,
            bytesDone: size,
            state: "handedOff",
            resumable: false,
            handoff: true,
            createdAt: (this.deps.now ?? Date.now)(),
            canRetry: !!request.retry,
            ...(request.kind ? { kind: request.kind } : {}),
        });
        if (request.retry) this.retries.set(id, request.retry);
        if (!request.assetLabel) void this.resolveName(id, request.databaseId, request.assetId);
        this.publish(true);
        return id;
    }

    /** Shows why Retry of a browser-owned download could not start (the API's refusal); the row stays. */
    setHandoffMessage(id: string, message?: string): void {
        const item = this.items.get(id);
        if (item?.handoff) this.update(id, { message });
    }

    private async resolveName(id: string, databaseId: string, assetId: string): Promise<void> {
        const lookup = this.deps.assetName;
        if (!lookup) return;
        try {
            const name = await lookup(databaseId, assetId);
            if (name && this.items.get(id) && !this.items.get(id)!.assetLabel) {
                this.update(id, { assetLabel: name });
            }
        } catch {
            // The row keeps the id.
        }
    }

    /** Stops the download. A queued item never takes a stream. */
    cancel(id: string): void {
        const item = this.items.get(id);
        if (!item || DOWNLOAD_TERMINAL_STATES.includes(item.state)) return;
        this.controllers.get(id)?.abort();
        this.releaseStream(id);
        this.update(id, { state: "cancelled", message: undefined });
    }

    /** Runs a failed or cancelled download again, as a new item, when this tab can. */
    retry(id: string): void {
        const item = this.items.get(id);
        const run = this.retries.get(id);
        const again = item?.handoff
            ? ["handedOff", "failed", "cancelled"]
            : ["failed", "cancelled"];
        if (!item || !run || !again.includes(item.state)) return;
        // A browser-owned download keeps its row until the new link arrives (its retry replaces the row).
        if (!item.handoff) this.dismiss(id);
        run();
    }

    dismiss(id: string): void {
        const item = this.items.get(id);
        if (!item || !DOWNLOAD_TERMINAL_STATES.includes(item.state)) return;
        this.items.delete(id);
        this.controllers.delete(id);
        this.retries.delete(id);
        this.publish(true);
    }

    /** Forgets every row and the stored copy (sign-out). Running downloads are stopped. */
    purge(): void {
        for (const controller of this.controllers.values()) controller.abort();
        for (const id of [...this.releases.keys()]) this.releaseStream(id);
        const user = this.loadedFor;
        this.items.clear();
        this.controllers.clear();
        this.retries.clear();
        this.loadedFor = null;
        if (user) {
            try {
                this.storage()?.removeItem(`${STORAGE_KEY}.${user}`);
            } catch {
                // Nothing stored is needed to download.
            }
        }
        this.publish(true, false);
    }

    /**
     * The page is being unloaded (a reload or close). The browser aborts the requests of a download that is
     * still running, and that abort reaches the item as a failure; storing it would make a row that was
     * running come back as Failed. The stored copy is written once as it stands and then frozen, so the
     * next page session reads the running row and shows it as Interrupted.
     */
    freeze(): void {
        if (this.frozen) return;
        this.persist();
        this.frozen = true;
    }

    /** The page came back from the back/forward cache with its downloads still aborted but its state live. */
    thaw(): void {
        this.frozen = false;
    }

    private releaseStream(id: string): void {
        const release = this.releases.get(id);
        if (release) {
            this.releases.delete(id);
            release();
        }
    }

    private update(id: string, patch: Partial<DownloadItem>, mode: "now" | "touch" = "now") {
        const current = this.items.get(id);
        if (!current) return;
        this.items.set(id, { ...current, ...patch });
        this.publish(mode === "now", mode === "now");
    }

    private lastPublish = 0;

    private publish(immediate: boolean, persist = true): void {
        const now = (this.deps.now ?? Date.now)();
        if (!immediate && now - this.lastPublish < 250) return;
        this.lastPublish = now;
        this.snapshot = buildDownloadSnapshot([...this.items.values()]);
        if (persist) this.persist();
        this.listeners.forEach((listener) => listener());
    }

    private persist(): void {
        if (this.frozen) return;
        const user = this.loadedFor ?? this.deps.userId();
        const storage = this.storage();
        if (!user || !storage) return;
        try {
            const rows = [...this.items.values()]
                .filter((item) => item.userId === user)
                .sort((a, b) => b.createdAt - a.createdAt)
                .slice(0, MAX_STORED)
                .map((item) => ({ ...item, canRetry: false }));
            storage.setItem(`${STORAGE_KEY}.${user}`, JSON.stringify(rows));
        } catch {
            // Storage full or blocked: the list still works for this page session.
        }
    }

    private storage() {
        if (this.deps.storage) return this.deps.storage();
        try {
            return typeof sessionStorage === "undefined" ? null : sessionStorage;
        } catch {
            return null;
        }
    }
}

function defaultOnline(): boolean {
    return typeof navigator === "undefined" || navigator.onLine !== false;
}

function abortError(): Error {
    const error = new Error("Aborted");
    error.name = "AbortError";
    return error;
}

/** The URL-free text a row shows for each state (the uploads' wording where the state is shared). */
export const DOWNLOAD_STATE_COPY: Record<
    DownloadState,
    {
        label: string;
        detail: string;
        indicator: "pending" | "in-progress" | "warning" | "error" | "success" | "stopped";
    }
> = {
    queued: {
        label: "Queued",
        detail: "Waiting for a free transfer slot. It starts on its own.",
        indicator: "pending",
    },
    active: {
        label: "Downloading",
        detail: "Writing the file to your computer. Keep this tab open.",
        indicator: "in-progress",
    },
    retrying: {
        label: "Retrying",
        detail: "The connection dropped or the link expired. The download picks up where it stopped.",
        indicator: "warning",
    },
    offline: {
        label: "Offline",
        detail: "This device is offline. The download continues when the connection returns.",
        indicator: "warning",
    },
    interrupted: {
        label: "Interrupted",
        detail: "This tab was reloaded or closed while the file was downloading. Download the file again.",
        indicator: "error",
    },
    succeeded: {
        label: "Complete",
        detail: "The file was saved.",
        indicator: "success",
    },
    handedOff: {
        label: "Handed to browser",
        detail: "Your browser saves this file and shows its progress in its own download list.",
        indicator: "in-progress",
    },
    failed: {
        label: "Failed",
        detail: "The file could not be downloaded. Choose Retry to download it again.",
        indicator: "error",
    },
    cancelled: {
        label: "Cancelled",
        detail: "This download was cancelled. Nothing was saved for this file.",
        indicator: "stopped",
    },
};

export const NOT_RESUMABLE_COPY =
    "This download cannot pick up after a dropped connection (this browser or this bucket does not support it). If it stops, download the file again.";

export const HANDOFF_COPY =
    "Handed to your browser, which saves the file and shows its progress in its own download list. This download cannot pick up after a dropped connection.";

let queue: DownloadQueue | null = null;

/** The tab's one download queue. Its streams come from the same scheduler the uploads use. */
export function getDownloadQueue(): DownloadQueue {
    if (!queue) {
        const created = new DownloadQueue({
            scheduler: getStreamScheduler,
            userId: currentUserKey,
            assetName: async (databaseId, assetId) => {
                const asset: any = await fetchAsset({ databaseId, assetId });
                return typeof asset?.assetName === "string" && asset.assetName
                    ? asset.assetName
                    : undefined;
            },
        });
        registerSignOutHook(async () => created.purge());
        if (typeof window !== "undefined") {
            window.addEventListener("pagehide", () => created.freeze());
            window.addEventListener("pageshow", (event) => {
                if ((event as PageTransitionEvent).persisted) created.thaw();
            });
        }
        queue = created;
    }
    return queue;
}

/** The queue's items and totals, re-rendered when they change. */
export function useDownloadSnapshot(): DownloadSnapshot {
    const q = getDownloadQueue();
    const user = currentUserKey();
    // A new page session reads the rows the last one stored: a download that was running comes back
    // as Interrupted (W6-D6). Without this the rows are read only when a new download starts, so a
    // reload showed "No downloads". It retries when the signed-in user becomes known.
    useEffect(() => {
        q.load();
    }, [q, user]);
    return useSyncExternalStore(q.subscribe, q.getSnapshot, q.getSnapshot);
}

/** @internal Test-only. */
export function __resetDownloadQueueForTests(): void {
    queue = null;
}
