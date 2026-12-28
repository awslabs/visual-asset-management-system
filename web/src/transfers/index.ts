/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useSyncExternalStore } from "react";
import { appCache } from "../services/appCache";
import { featuresEnabled, normalizeFeaturesEnabled } from "../common/constants/featuresEnabled";
import { ensureValidSession, registerSignOutHook } from "../utils/sessionManager";
import { CrossTabCoordinator } from "./crossTab";
import { TransferEngine } from "./engine";
import { putPart } from "./partUpload";
import { HandleStore, IndexedDbHandleBackend, type HandleBackend } from "./handleStore";
import { IndexedDbBackend, TransferPersistence } from "./persistence";
import { StreamScheduler } from "./scheduler";
import { apiPacer, sessionApi } from "./sessionApi";
import { TransferStore } from "./store";
import { REMOTE_SESSIONS_MIN_REFRESH_MS } from "../common/constants/transfers";
import { TERMINAL_STATES } from "./types";
import { continueAfterReload } from "./reloadResume";

let store: TransferStore | null = null;
let scheduler: StreamScheduler | null = null;
let engine: TransferEngine | null = null;
let persistence: TransferPersistence | null = null;
let handleBackend: HandleBackend | null = null;
let handleStore: HandleStore | null = null;

/** The signed-in user's id, as the stored login profile or the session's user name gives it. */
export function currentUserKey(): string {
    try {
        const profile = appCache.getItem("loginProfile");
        if (profile?.userId) return String(profile.userId);
        const user = JSON.parse(localStorage.getItem("user") || "null");
        return user?.username ? String(user.username) : "";
    } catch {
        return "";
    }
}

export function uploadSessionsEnabled(): boolean {
    return normalizeFeaturesEnabled(appCache.getItem("config")?.featuresEnabled).includes(
        featuresEnabled.UPLOADSESSIONS
    );
}

export function getTransferStore(): TransferStore {
    if (!store) store = new TransferStore();
    return store;
}

function getHandleBackend(): HandleBackend {
    if (!handleBackend) handleBackend = new IndexedDbHandleBackend();
    return handleBackend;
}

/** The signed-in user's saved file and folder handles (#2932). */
export function getHandleStore(): HandleStore {
    if (!handleStore) handleStore = new HandleStore(getHandleBackend(), currentUserKey);
    return handleStore;
}

/**
 * The tab's one stream scheduler. Upload parts and streaming downloads (#2938) both take a stream from
 * it, so the cap (at most MAX_STREAMS, 6 at the start) covers uploads and downloads together.
 */
export function getStreamScheduler(): StreamScheduler {
    if (!scheduler) scheduler = new StreamScheduler();
    return scheduler;
}

/** @internal Test-only: install a handle store built elsewhere (the Playwright harness). */
export function __setHandleStoreForTests(theStore: HandleStore): void {
    handleStore = theStore;
}

/** The tab's one engine, created on first use. */
export function getTransferEngine(): TransferEngine {
    if (engine) return engine;
    const theStore = getTransferStore();
    const theScheduler = getStreamScheduler();
    const crossTab = new CrossTabCoordinator({ onChange: () => theScheduler.kick() });
    persistence = new TransferPersistence(new IndexedDbBackend(), undefined, getHandleBackend());
    engine = new TransferEngine({
        api: sessionApi,
        store: theStore,
        persistence,
        scheduler: theScheduler,
        crossTab,
        putPart,
        userId: currentUserKey,
        sessionsEnabled: uploadSessionsEnabled,
        checkSession: () => ensureValidSession(true),
        onLimits: (limits) => apiPacer.setRate(limits.clientRequestsPerSecond),
    });
    // Pace API calls at the server's rate (secure-config first, the create answer after), shared by the tabs.
    apiPacer.setRate(appCache.getItem("config")?.uploadSessionLimits?.clientRequestsPerSecond);
    apiPacer.setDivisor(() => crossTab.activeTabs());
    crossTab.start();
    wireBrowserEvents(engine, theStore, persistence);
    registerSignOutHook(() => engine!.purgeAfterSignOut());
    return engine;
}

let wired = false;

function wireBrowserEvents(
    theEngine: TransferEngine,
    theStore: TransferStore,
    thePersistence: TransferPersistence
): void {
    if (wired || typeof window === "undefined") return;
    wired = true;
    window.addEventListener("online", () => theEngine.setOnline(true));
    window.addEventListener("offline", () => theEngine.setOnline(false));
    window.addEventListener("focus", () => void theEngine.recheckSignIn());
    window.addEventListener("pagehide", () => void thePersistence.flushNow());
    document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "hidden") void thePersistence.flushNow();
    });
    // addEventListener, so this coexists with the window.onbeforeunload the upload page sets.
    window.addEventListener("beforeunload", (event) => {
        const busy = theStore
            .all()
            .some((item) => !TERMINAL_STATES.includes(item.state) && item.state !== "needsFiles");
        if (busy) {
            event.preventDefault();
            event.returnValue = "";
        }
    });
    if (typeof navigator !== "undefined" && navigator.onLine === false) theEngine.setOnline(false);
}

/** Load the stored transfers of the signed-in user. Safe to call more than once. */
let initialised = false;
let initPromise: Promise<void> | null = null;
export function initTransfers(): Promise<void> {
    if (initPromise) return initPromise;
    if (initialised || !uploadSessionsEnabled() || !currentUserKey()) return Promise.resolve();
    initialised = true;
    setLoadState("loading");
    initPromise = (async () => {
        try {
            await getTransferEngine().init();
            setLoadState("ready");
        } catch {
            setLoadState("error");
            return;
        }
        // The rows for sessions started elsewhere come after the stored ones, so none shows twice.
        void refreshRemoteSessions(true);
        // Continue what the browser lets this site read without asking; the rest waits for one click.
        const theEngine = getTransferEngine();
        const handles = getHandleStore();
        void continueAfterReload({
            items: () => getTransferStore().all(),
            getRecord: (id) => handles.get(id),
            removeRecord: (id) => handles.remove(id),
            reselect: (id, sources) => theEngine.reselect(id, sources),
        });
    })();
    return initPromise;
}

let lastRemoteRefresh = 0;
let installedForTests = false;
/**
 * List the user's open sessions this browser does not hold (started in the CLI or another browser).
 * At most once every REMOTE_SESSIONS_MIN_REFRESH_MS unless `force` is set. Failures show nothing.
 */
export async function refreshRemoteSessions(force = false): Promise<void> {
    if (!installedForTests && (!uploadSessionsEnabled() || !currentUserKey())) return;
    const now = Date.now();
    if (!force && now - lastRemoteRefresh < REMOTE_SESSIONS_MIN_REFRESH_MS) return;
    lastRemoteRefresh = now;
    try {
        await getTransferEngine().discoverRemote();
    } catch {
        // The list is a convenience: the queue works without it.
    }
}

export type TransfersLoadState = "loading" | "ready" | "error";
let loadState: TransfersLoadState = "ready";
const loadListeners = new Set<() => void>();
function setLoadState(next: TransfersLoadState): void {
    loadState = next;
    loadListeners.forEach((listener) => listener());
}

/** @internal Test-only: the Playwright harness shows the panel's loading and error states. */
export function __setLoadStateForTests(next: TransfersLoadState): void {
    setLoadState(next);
}

/** Whether the stored transfers are being read from this browser, were read, or could not be read. */
export function useTransfersLoadState(): TransfersLoadState {
    return useSyncExternalStore(
        (listener) => {
            loadListeners.add(listener);
            return () => loadListeners.delete(listener);
        },
        () => loadState,
        () => loadState
    );
}

/** The queue's items and totals, re-rendered when they change. */
export function useTransferSnapshot() {
    const theStore = getTransferStore();
    return useSyncExternalStore(theStore.subscribe, theStore.getSnapshot, theStore.getSnapshot);
}

/** @internal Test-only: forget the singletons. */
export function __resetTransfersForTests(): void {
    store = null;
    scheduler = null;
    engine = null;
    persistence = null;
    handleBackend = null;
    handleStore = null;
    initialised = false;
    initPromise = null;
    lastRemoteRefresh = 0;
    installedForTests = false;
    loadState = "ready";
}

/**
 * @internal Test-only: install a store and an engine built elsewhere (the Playwright harness, which
 * wires the engine to an in-memory server), so the panel runs the real engine without a sign-in.
 */
export function __installTransfersForTests(
    theStore: TransferStore,
    theEngine: TransferEngine
): void {
    store = theStore;
    engine = theEngine;
    initialised = true;
    initPromise = Promise.resolve();
    installedForTests = true;
}
