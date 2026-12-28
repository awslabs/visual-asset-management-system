/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Saved file-system handles (#2932). Where the browser has the File System Access API (Chromium), a
 * file or folder the user picked can be reopened after a reload, once the user allows it again. This
 * file holds the handles, never file bytes, URLs or tokens.
 *
 * What is stored for a transfer, in the `handles` object store of the `vams-transfers` database:
 * - one directory handle per chosen folder, with the folder's relative paths as plain strings (a
 *   folder of 10,000 files is one handle and 10,000 short strings, never 10,000 handles), and
 * - one file handle per loose file, only for a handful of loose files.
 *
 * Whether a handle may be used again is the browser's decision (`queryPermission`, `requestPermission`).
 * Nothing here grants access to anything: the upload session's own routes still decide what may be sent.
 */

import { MAX_LOOSE_FILE_HANDLES } from "../common/constants/transfers";
import { HANDLE_STORE, withTransfersDb } from "./db";
import type { FileSource } from "./types";

export { MAX_LOOSE_FILE_HANDLES };
/** Files resolved at the same time while resuming. */
const RESOLVE_CONCURRENCY = 16;

/** A browser FileSystemHandle, as far as this code uses it. */
export interface HandleLike {
    kind: "file" | "directory";
    name: string;
    queryPermission?: (descriptor: { mode: "read" | "readwrite" }) => Promise<string>;
    requestPermission?: (descriptor: { mode: "read" | "readwrite" }) => Promise<string>;
    getFile?: () => Promise<File>;
    getFileHandle?: (name: string) => Promise<HandleLike>;
    getDirectoryHandle?: (name: string) => Promise<HandleLike>;
}

/** The files of one chosen folder: asset key = `prefix` + a path inside the folder. */
export interface DirectoryGroup {
    handle: HandleLike;
    prefix: string;
    paths: string[];
}

export interface FileHandleEntry {
    relativeKey: string;
    handle: HandleLike;
}

export interface HandleRecord {
    /** The transfer's local id. */
    id: string;
    userId: string;
    createdAt: number;
    directories: DirectoryGroup[];
    files: FileHandleEntry[];
}

export interface HandleBackend {
    put(record: HandleRecord): Promise<void>;
    get(id: string): Promise<HandleRecord | undefined>;
    all(): Promise<HandleRecord[]>;
    remove(ids: string[]): Promise<void>;
    clear(): Promise<void>;
}

/** Keeps the records as they are, so a test can use fake handles (which cannot be serialised). */
export class MemoryHandleBackend implements HandleBackend {
    readonly records = new Map<string, HandleRecord>();
    async put(record: HandleRecord): Promise<void> {
        this.records.set(record.id, record);
    }
    async get(id: string): Promise<HandleRecord | undefined> {
        return this.records.get(id);
    }
    async all(): Promise<HandleRecord[]> {
        return [...this.records.values()];
    }
    async remove(ids: string[]): Promise<void> {
        ids.forEach((id) => this.records.delete(id));
    }
    async clear(): Promise<void> {
        this.records.clear();
    }
}

export class IndexedDbHandleBackend implements HandleBackend {
    /** Used for this tab when another tab blocks the database upgrade (see db.ts). */
    private memory = new MemoryHandleBackend();

    private run<T>(
        mode: IDBTransactionMode,
        work: (store: IDBObjectStore) => IDBRequest<T> | void,
        fallback: () => Promise<T | undefined>
    ): Promise<T | undefined> {
        return withTransfersDb<T | undefined>(
            (db) =>
                new Promise((resolve, reject) => {
                    const tx = db.transaction(HANDLE_STORE, mode);
                    const request = work(tx.objectStore(HANDLE_STORE));
                    tx.oncomplete = () => resolve(request ? (request.result as T) : undefined);
                    tx.onerror = () => reject(tx.error);
                    tx.onabort = () => reject(tx.error);
                }),
            fallback
        );
    }

    async put(record: HandleRecord): Promise<void> {
        await this.run(
            "readwrite",
            (store) => {
                store.put(record);
            },
            () => this.memory.put(record)
        );
    }
    async get(id: string): Promise<HandleRecord | undefined> {
        return (await this.run(
            "readonly",
            (store) => store.get(id),
            () => this.memory.get(id)
        )) as HandleRecord | undefined;
    }
    async all(): Promise<HandleRecord[]> {
        return (
            ((await this.run(
                "readonly",
                (store) => store.getAll(),
                () => this.memory.all()
            )) as HandleRecord[]) ?? []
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

// ---- where a picked file came from ----------------------------------------------------------

/** How a File was opened: from a folder the user picked, or as a file the user picked. */
export type FileOrigin =
    | { kind: "directory"; directory: HandleLike; path: string }
    | { kind: "file"; handle: HandleLike };

const origins = new WeakMap<object, FileOrigin>();

/** Remember where a File came from. The picker code calls this; the entry lives as long as the File. */
export function registerFileOrigin(file: File, origin: FileOrigin): void {
    origins.set(file, origin);
}

export function originOf(file: unknown): FileOrigin | undefined {
    return file && typeof file === "object" ? origins.get(file as object) : undefined;
}

/** True when this browser can reopen a picked file or folder later. Feature detection only. */
export function handlesSupported(): boolean {
    return (
        typeof window !== "undefined" &&
        typeof (window as any).showDirectoryPicker === "function" &&
        typeof (window as any).showOpenFilePicker === "function" &&
        typeof indexedDB !== "undefined"
    );
}

// ---- building and reading a record ----------------------------------------------------------

/**
 * Build the record for a transfer from its files' origins. Returns undefined when nothing can be
 * reopened. A file whose key does not end with its folder path, or loose files past the limit, are left
 * out: the user chooses those again.
 */
export function buildRecord(
    id: string,
    userId: string,
    createdAt: number,
    files: { relativeKey: string; origin: FileOrigin | undefined }[]
): HandleRecord | undefined {
    const groups = new Map<HandleLike, Map<string, string[]>>();
    const loose: FileHandleEntry[] = [];
    for (const { relativeKey, origin } of files) {
        if (!origin) continue;
        if (origin.kind === "directory") {
            if (!relativeKey.endsWith(origin.path)) continue;
            const prefix = relativeKey.slice(0, relativeKey.length - origin.path.length);
            let byPrefix = groups.get(origin.directory);
            if (!byPrefix) groups.set(origin.directory, (byPrefix = new Map()));
            const paths = byPrefix.get(prefix) ?? [];
            paths.push(origin.path);
            byPrefix.set(prefix, paths);
        } else if (loose.length < MAX_LOOSE_FILE_HANDLES) {
            loose.push({ relativeKey, handle: origin.handle });
        }
    }
    const directories: DirectoryGroup[] = [];
    groups.forEach((byPrefix, handle) =>
        byPrefix.forEach((paths, prefix) => directories.push({ handle, prefix, paths }))
    );
    if (directories.length === 0 && loose.length === 0) return undefined;
    return { id, userId, createdAt, directories, files: loose };
}

export type AccessResult =
    | { kind: "ready"; sources: FileSource[]; unresolved: number }
    | { kind: "denied" }
    | { kind: "stale" };

/**
 * Ask for read access to one handle. `requestPermission` answers "granted" without a prompt when access is
 * already there, so it is the only call made, and it is made synchronously so that every handle's request
 * starts inside the user's click (the browser needs that activation for the prompt).
 */
function requestAccess(handle: HandleLike): Promise<boolean> {
    const descriptor = { mode: "read" as const };
    try {
        const ask = handle.requestPermission ?? handle.queryPermission;
        if (!ask) return Promise.resolve(false);
        return ask.call(handle, descriptor).then(
            (answer) => answer === "granted",
            () => false
        );
    } catch {
        return Promise.resolve(false);
    }
}

async function fileAt(directory: HandleLike, path: string): Promise<HandleLike> {
    const segments = path.split("/").filter((segment) => segment !== "");
    let current = directory;
    for (const segment of segments.slice(0, -1)) {
        if (!current.getDirectoryHandle) throw new Error("stale");
        current = await current.getDirectoryHandle(segment);
    }
    if (!current.getFileHandle || segments.length === 0) throw new Error("stale");
    return current.getFileHandle(segments[segments.length - 1]);
}

async function sourceFrom(relativeKey: string, handle: HandleLike): Promise<FileSource> {
    if (!handle.getFile) throw new Error("stale");
    const file = await handle.getFile();
    return {
        relativeKey,
        sizeBytes: file.size,
        lastModified: file.lastModified,
        contentType: file.type || undefined,
        getFile: async () => (await handle.getFile!()) as Blob,
    };
}

/**
 * Ask for read access again and reopen every file of a record. Must run from a user gesture (the
 * Resume button), because `requestPermission` needs one. `denied` means the user or the browser said no;
 * `stale` means nothing could be reopened (the folder or files were moved or removed). A partial result
 * is `ready` with the number of files still to choose.
 */
export async function reopenFiles(record: HandleRecord): Promise<AccessResult> {
    // Every request starts here, before the first await, so each one still has the click's activation.
    const answers = await Promise.all(handlesOf(record).map(requestAccess));
    if (answers.some((granted) => !granted)) return { kind: "denied" };
    return resolveSources(record);
}

/**
 * Reopen a record's files only when the browser still grants read access without asking (`queryPermission`
 * answers "granted", as Chromium does for a site the user let keep access). Never prompts, so it can run
 * at page load with no user gesture. `needsGesture` means the user has to allow access from a click.
 */
export async function reopenIfGranted(
    record: HandleRecord
): Promise<AccessResult | { kind: "needsGesture" }> {
    const answers = await Promise.all(handlesOf(record).map(alreadyGranted));
    if (answers.some((granted) => !granted)) return { kind: "needsGesture" };
    return resolveSources(record);
}

function handlesOf(record: HandleRecord): HandleLike[] {
    return [
        ...new Set([
            ...record.directories.map((group) => group.handle),
            ...record.files.map((f) => f.handle),
        ]),
    ];
}

async function alreadyGranted(handle: HandleLike): Promise<boolean> {
    try {
        if (!handle.queryPermission) return false;
        return (await handle.queryPermission({ mode: "read" })) === "granted";
    } catch {
        return false;
    }
}

async function resolveSources(record: HandleRecord): Promise<AccessResult> {
    const jobs: (() => Promise<FileSource>)[] = [];
    for (const group of record.directories) {
        for (const path of group.paths) {
            jobs.push(async () =>
                sourceFrom(group.prefix + path, await fileAt(group.handle, path))
            );
        }
    }
    for (const entry of record.files) {
        jobs.push(() => sourceFrom(entry.relativeKey, entry.handle));
    }
    const sources: FileSource[] = [];
    let next = 0;
    const worker = async () => {
        while (next < jobs.length) {
            const job = jobs[next++];
            try {
                sources.push(await job());
            } catch {
                // A moved or removed file: left for the user to choose again.
            }
        }
    };
    await Promise.all(Array.from({ length: Math.min(RESOLVE_CONCURRENCY, jobs.length) }, worker));
    if (sources.length === 0) return { kind: "stale" };
    return { kind: "ready", sources, unresolved: jobs.length - sources.length };
}

/** The signed-in user's saved handles, by transfer. */
export class HandleStore {
    constructor(
        private backend: HandleBackend,
        private userId: () => string,
        private now: () => number = () => Date.now()
    ) {}

    /** Save the handles of a transfer that was just handed over. Never throws: a failure only means the user re-chooses. */
    async save(
        id: string,
        files: { relativeKey: string; origin: FileOrigin | undefined }[]
    ): Promise<boolean> {
        try {
            const user = this.userId();
            if (!user) return false;
            const record = buildRecord(id, user, this.now(), files);
            if (!record) return false;
            await this.backend.put(record);
            return true;
        } catch {
            return false;
        }
    }

    /** The record of a transfer, when it is this user's. */
    async get(id: string): Promise<HandleRecord | undefined> {
        try {
            const record = await this.backend.get(id);
            return record && record.userId === this.userId() ? record : undefined;
        } catch {
            return undefined;
        }
    }

    async remove(id: string): Promise<void> {
        await this.backend.remove([id]).catch(() => undefined);
    }
}
