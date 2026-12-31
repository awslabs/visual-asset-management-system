/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Shared set-up of the Transfers harness pages: an in-memory session server, a part sender the spec
 * controls (`window.__harness`), and a real transfer engine installed as the tab's engine. Imported by
 * `transfers.tsx` (the panel) and `transfers-page.tsx` (the page). Not app code.
 */
import {
    __installTransfersForTests,
    __setHandleStoreForTests,
    __setLoadStateForTests,
    getHandleStore,
    refreshRemoteSessions,
} from "../../src/transfers";
import { __setStorageBlockedForTests } from "../../src/transfers/db";
import { DOWNLOADS_STORAGE_KEY } from "../../src/common/constants/transfers";
import {
    DOWNLOAD_TERMINAL_STATES,
    getDownloadQueue,
    type DownloadHandle,
} from "../../src/transfers/downloads";
import { startBrowserDownload } from "../../src/transfers/browserDownload";
import { HandleStore, MemoryHandleBackend } from "../../src/transfers/handleStore";
import { continueAfterReload } from "../../src/transfers/reloadResume";
import { buildEngine, fakeServer, fileSource } from "../../src/transfers/testHarness";
import type { TransferItem, TransferState } from "../../src/transfers/types";

localStorage.setItem("user", JSON.stringify({ username: "user-1" }));

type PutMode = "pass" | "hold" | "slow" | "fail";

const server = fakeServer();
const MB = 1024 * 1024;
const control = {
    mode: "pass" as PutMode,
    inFlight: 0,
    maxInFlight: 0,
    gates: [] as (() => void)[],
    failures: 0,
};

interface HarnessConfig {
    features?: string[];
    apiRoutes?: string[];
    webRoutes?: string[];
    zipJobs?: any[];
}

/** The spec's answers for the app's API calls, from `window.__harnessConfig` (see transfers-page.tsx). */
function defaultApi(method: string, path: string, options?: any) {
    const config: HarnessConfig = (window as any).__harnessConfig ?? {};
    if (method === "GET" && path === "auth/routes/api/allowed") {
        return {
            userId: "user-1",
            routes: (config.apiRoutes ?? []).map((entry) => {
                const [m, p] = entry.split(" ");
                return { path: p, methods: [m], category: "test" };
            }),
        };
    }
    if (method === "POST" && path === "auth/routes") {
        const asked: { method: string; route__path: string }[] = options?.body?.routes ?? [];
        return {
            allowedRoutes: asked.filter(
                (route) => !config.webRoutes || config.webRoutes.includes(route.route__path)
            ),
        };
    }
    if (method === "GET" && path === "download/zip") {
        return { Items: config.zipJobs ?? [], NextToken: null };
    }
    // A ready archive's download link: a same-page hash URL, so the browser's download goes nowhere.
    const zipUrl = /download\/zip\/([^/]+)\/url$/.exec(path);
    if (method === "POST" && zipUrl) {
        const job = (config.zipJobs ?? []).find(
            (j: any) => j.requestId === decodeURIComponent(zipUrl[1])
        );
        return {
            url: `${window.location.pathname}#zip-download`,
            archiveFileName: job?.archiveFileName ?? "archive.zip",
        };
    }
    return {};
}

export const built = buildEngine(server, {
    sleep: (ms: number) => new Promise((resolve) => setTimeout(resolve, Math.min(ms, 50))),
    putPart: async (_url, body, options) => {
        control.inFlight += 1;
        control.maxInFlight = Math.max(control.maxInFlight, control.inFlight);
        try {
            if (control.mode === "fail" && control.failures > 0) {
                control.failures -= 1;
                throw Object.assign(new Error("Part failed"), { status: 500 });
            }
            const steps = control.mode === "slow" || control.mode === "hold" ? 10 : 1;
            for (let step = 1; step <= steps; step++) {
                if (control.mode === "hold") {
                    await new Promise<void>((resolve) => control.gates.push(resolve));
                } else if (control.mode === "slow") {
                    await new Promise((resolve) => setTimeout(resolve, 120));
                }
                if (options.signal?.aborted) throw new DOMException("Aborted", "AbortError");
                options.onProgress?.(Math.floor((body.size * step) / steps));
            }
        } finally {
            control.inFlight -= 1;
        }
    },
});
__installTransfersForTests(built.store, built.engine);

/** Saved file handles of the harness: fake handles in memory (a real one cannot be made without a picker). */
const handleBackend = new MemoryHandleBackend();
__setHandleStoreForTests(new HandleStore(handleBackend, () => "user-1"));
const downloads = new Map<string, { handle: DownloadHandle; sizeBytes: number }>();
const handleCalls = { getFile: 0, requestPermission: 0 };
function fakeFileHandle(name: string, permission: string, gone: boolean, query = permission) {
    return {
        kind: "file" as const,
        name,
        queryPermission: async () => query,
        requestPermission: async () => {
            handleCalls.requestPermission += 1;
            return permission;
        },
        getFile: async () => {
            handleCalls.getFile += 1;
            if (gone) throw new DOMException("gone", "NotFoundError");
            return new File(["12345"], name);
        },
    };
}

let counter = 0;
const base = (state: TransferState, extra: Partial<TransferItem> = {}): TransferItem => ({
    id: `seed-${++counter}`,
    userId: "user-1",
    sessionId: `sess-${counter}`,
    databaseId: "db-1",
    assetId: `asset-${counter}`,
    assetLabel: `Survey scan ${counter}`,
    completionMode: "autoMove",
    state,
    createdAt: 1_700_000_000_000 + counter,
    files: [
        {
            relativeKey: "/scans/cloud.laz",
            sizeBytes: 200 * MB,
            lastModified: 1,
            state: "uploading",
            partsDone: 0,
            bytesDone: 80 * MB,
        },
        {
            relativeKey: "/scans/readme.txt",
            sizeBytes: 2 * MB,
            lastModified: 1,
            state: "done",
            partsDone: 1,
            bytesDone: 2 * MB,
        },
    ],
    canResume: true,
    canAbort: true,
    ...extra,
});

(window as any).__harness = Object.assign((window as any).__harness ?? {}, {
    server,
    control,
    seed(list: { state: TransferState; extra?: Partial<TransferItem> }[]) {
        built.store.clear();
        for (const entry of list) built.store.put(base(entry.state, entry.extra));
    },
    clear: () => built.store.clear(),
    setMode(mode: PutMode, failures = 0) {
        control.mode = mode;
        control.failures = failures;
    },
    release() {
        control.mode = "pass";
        control.gates.splice(0).forEach((open) => open());
    },
    stats: () => ({ inFlight: control.inFlight, maxInFlight: control.maxInFlight }),
    async enqueue(label: string, files: { name: string; sizeMb: number }[]) {
        return built.engine.enqueue({
            databaseId: "db-1",
            assetId: label,
            assetLabel: label,
            files: files.map((file) => fileSource(file.name, file.sizeMb * MB)),
        });
    },
    setOnline: (online: boolean) => built.engine.setOnline(online),
    api: defaultApi,
    /**
     * Downloads (#2938): `beginDownload` adds one to the queue and returns its key; `downloadStep(key, step)`
     * moves it: "start" (takes a stream), "progress" (half done), "retrying", "offline", "succeed", "fail",
     * "notResumable". `interruptDownload` shows what a reload makes of a running download.
     */
    async beginDownload(fileName: string, sizeMb = 50, assetLabel = "Survey scan") {
        const key = `dl-${downloads.size + 1}`;
        const handle = getDownloadQueue().begin({
            databaseId: "db-1",
            assetId: assetLabel,
            assetLabel,
            fileName,
            sizeBytes: sizeMb * MB,
            retry: () => (window as any).__harness.downloadRetries.push(key),
        });
        downloads.set(key, { handle, sizeBytes: sizeMb * MB });
        return key;
    },
    downloadRetries: [] as string[],
    /** A plain browser download (Safari, Firefox, or a bucket without Range): the queue lists one row. */
    startPlainDownload(fileName: string, refuseRetry = false) {
        startBrowserDownload({
            databaseId: "db-1",
            assetId: "Survey scan",
            assetLabel: "Survey scan",
            filePath: `/${fileName}`,
            sizeBytes: 50 * MB,
            // Same-page hash link: the click navigates nowhere.
            url: `${window.location.pathname}#plain-download`,
            requestUrl: async () => {
                (window as any).__harness.downloadRetries.push(fileName);
                if (refuseRetry) throw new Error("Download refused (403): File is quarantined");
                return `${window.location.pathname}#plain-download`;
            },
        });
    },
    async downloadStep(key: string, step: string) {
        const entry = downloads.get(key)!;
        const h = entry.handle;
        if (step === "start") void h.acquire().catch(() => undefined);
        else if (step === "progress") h.progress(entry.sizeBytes / 2, entry.sizeBytes);
        else if (step === "retrying") h.retrying();
        else if (step === "offline") window.dispatchEvent(new Event("offline"));
        else if (step === "succeed") h.succeed();
        else if (step === "fail") h.fail("The connection was lost");
        else if (step === "notResumable") h.notResumable();
    },
    /** What a reload makes of a running download: a stored running row comes back as Interrupted. */
    async interruptDownload(fileName: string) {
        const queue = getDownloadQueue();
        const row = {
            id: `dl-stored-${Date.now()}`,
            userId: "user-1",
            databaseId: "db-1",
            assetId: "Survey scan",
            assetLabel: "Survey scan",
            fileName,
            sizeBytes: 50 * MB,
            bytesDone: 25 * MB,
            state: "active",
            resumable: true,
            createdAt: Date.now(),
            canRetry: false,
        };
        const key = `${DOWNLOADS_STORAGE_KEY}.user-1`;
        const stored = JSON.parse(sessionStorage.getItem(key) || "[]");
        sessionStorage.setItem(key, JSON.stringify([...stored, row]));
        // A new page session reads the stored rows: let this queue read them again.
        (queue as any).loadedFor = undefined;
        queue.load();
    },
    clearDownloads() {
        const queue = getDownloadQueue();
        for (const item of queue.getSnapshot().items) {
            if (!DOWNLOAD_TERMINAL_STATES.includes(item.state)) queue.cancel(item.id);
            queue.dismiss(item.id);
        }
        sessionStorage.removeItem(`${DOWNLOADS_STORAGE_KEY}.user-1`);
        downloads.clear();
    },
    /** Save a fake handle for a transfer: `permission` is what the browser answers, `gone` makes it stale. */
    /** `query` is what the handle answers without a prompt (`queryPermission`); `permission` the prompt's answer. */
    saveHandle(
        id: string,
        relativeKey: string,
        permission = "granted",
        gone = false,
        query = permission
    ) {
        const name = relativeKey.split("/").pop() as string;
        return handleBackend.put({
            id,
            userId: "user-1",
            createdAt: Date.now(),
            directories: [],
            files: [{ relativeKey, handle: fakeFileHandle(name, permission, gone, query) as any }],
        });
    },
    handleCalls,
    /** What the app runs right after the stored uploads load (src/transfers/index.ts). */
    reloadResume: () => {
        const handles = getHandleStore();
        return continueAfterReload({
            items: () => built.store.all(),
            getRecord: (id) => handles.get(id),
            removeRecord: (id) => handles.remove(id),
            reselect: (id, sources) => built.engine.reselect(id, sources),
        });
    },
    handleRecords: () => handleBackend.records.size,
    /** Sessions the server's list route answers with (started in the CLI or another browser), and their files. */
    setRemote(sessions: any[], files?: any[]) {
        server.listed = sessions;
        server.listedFiles = files;
    },
    refreshRemote: () => refreshRemoteSessions(true),
    setStorageBlocked: __setStorageBlockedForTests,
    setLoadState: __setLoadStateForTests,
    states: () => built.store.all().map((item) => ({ id: item.id, state: item.state })),
});
