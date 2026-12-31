/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Shared set-up of the Transfers harness pages: an in-memory session server, a part sender the spec
 * controls (`window.__harness`), and a real transfer engine installed as the tab's engine. Imported by
 * `transfers.tsx` (the panel) and `transfers-page.tsx` (the page). Not app code.
 */
import { __installTransfersForTests, __setLoadStateForTests } from "../../src/transfers";
import { buildEngine, fakeServer, fileSource } from "../../src/transfers/testHarness";
import type { TransferItem, TransferState } from "../../src/transfers/types";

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
    setLoadState: __setLoadStateForTests,
    states: () => built.store.all().map((item) => ({ id: item.id, state: item.state })),
});
