/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import Synonyms from "../synonyms";
import { refusalMessage } from "./copy";
import type { CrossTabCoordinator } from "./crossTab";
import { fingerprintOf } from "./fingerprint";
import { matchesStored, TransferPersistence } from "./persistence";
import type { PersistedItem } from "./persistence";
import {
    MAX_PART_RETRIES,
    PART_RETRY_WINDOW_MS,
    PartUploadError,
    fullJitterDelay,
    isRetryable,
    stripQuery,
} from "./retry";
import type { StreamScheduler } from "./scheduler";
import { limitsFrom } from "./sessionApi";
import type { PartUrl, RegisterResult, SessionApi, SessionView } from "./sessionApi";
import type { TransferStore } from "./store";
import {
    DEFAULT_LIMITS,
    EnqueueRequest,
    EnqueueResult,
    FileSource,
    SessionLimits,
    TERMINAL_STATES,
    TransferFile,
    TransferItem,
    TransferState,
} from "./types";

const MAX_TIMER_MS = 2 ** 31 - 1;
/** Waits between asks for files the server could not complete yet. */
const SETTLE_FIRST_WAIT_MS = 2000;
/** Least wait between two complete calls of one item in add-as-finished mode. */
const EAGER_COMPLETE_GAP_MS = 1500;
const SETTLE_MAX_WAIT_MS = 15000;
/** Rounds without any file finishing before the item stops and waits for Resume. */
const SETTLE_MAX_IDLE_ROUNDS = 20;
/** How long the queue waits for the server to assemble large files itself. */
const ASSEMBLY_WAIT_MS = 10 * 60 * 1000;

interface CompletionSets {
    revisit: Set<TransferFile>;
    settle: Set<TransferFile>;
    queued: Set<TransferFile>;
}
/** A file with at most this many parts is asked for together with other files. */
const MULTI_FILE_MAX_PARTS = 8;
/** Files per multi-file URL call (the server accepts 200). */
const MULTI_FILE_CAP = 100;
/** The most files the server takes in one several-files URL call. */
const MULTI_FILE_SERVER_CAP = 200;
const REGISTER_PASSES = 5;
const UPLOAD_PASSES = 3;
/** How long after a session completes its row reads the workflow trigger result once (the triggers run after the completion event). */
export const TRIGGER_CHECK_DELAY_MS = 60_000;
const FINALIZE_RETRIES = 24;
const GENERIC_UNAVAILABLE =
    "This upload is no longer available. Start it again if you still need it.";

export interface EngineDeps {
    api: SessionApi;
    store: TransferStore;
    persistence: TransferPersistence;
    scheduler: StreamScheduler;
    crossTab: CrossTabCoordinator;
    putPart: (
        url: string,
        body: Blob,
        options: { onProgress?: (loaded: number) => void; signal?: AbortSignal }
    ) => Promise<void>;
    userId: () => string;
    sessionsEnabled: () => boolean;
    /** Hash of the first and last MiB of a file; Web Crypto by default. */
    fingerprint?: (blob: Blob) => Promise<string>;
    /** Told the server's limits when a session is created, so the API pace can follow them. */
    onLimits?: (limits: SessionLimits) => void;
    /** True when the user's session is alive (refreshing it if needed). */
    checkSession: () => Promise<boolean>;
    now?: () => number;
    sleep?: (ms: number, signal?: AbortSignal) => Promise<void>;
    random?: () => number;
    isOnline?: () => boolean;
    newId?: () => string;
    /** Delay of the one read of a succeeded session for its trigger result (default TRIGGER_CHECK_DELAY_MS). */
    triggerCheckDelayMs?: number;
}

interface Part {
    file: TransferFile;
    partNumber: number;
    start: number;
    length: number;
    url: string;
}

/** Pages of the session list read in one pass, so a long history never stalls a page. */
const REMOTE_LIST_MAX_PAGES = 5;
const REMOTE_ID_PREFIX = "remote-";
const PANEL_NEW_UPLOAD_REFUSED =
    "The server does not allow a new upload for this location. Ask an administrator.";

class ChangedFileError extends Error {}

/**
 * Apply a file state the server reported to a local file. Returns true when the server has finished with
 * the file (nothing more to send for it). DONE, UPLOADED and MOVING are finished; SKIPPED, CANCELLED and
 * EXPIRED mean it will not be uploaded; FAILED goes back to pending (a part request reopens it); PENDING
 * changes nothing.
 */
export function applyServerFileState(file: TransferFile, state: string | undefined): boolean {
    switch ((state ?? "").toUpperCase()) {
        case "DONE":
            file.state = "done";
            file.bytesDone = file.sizeBytes;
            return true;
        case "UPLOADED":
        case "MOVING":
            file.state = "uploaded";
            file.bytesDone = file.sizeBytes;
            return true;
        case "SKIPPED":
        case "CANCELLED":
        case "EXPIRED":
            file.state = "skipped";
            return true;
        case "FAILED":
            if (file.state !== "failed") file.state = "pending";
            return false;
        default:
            return false;
    }
}

/** The note on a row that still lacks files: how many, and the first few by name. */
function missingNote(missing: TransferFile[], total: number): string {
    const names = missing.slice(0, 3).map((file) => file.relativeKey.replace(/^\/+/, ""));
    const more = missing.length > names.length ? ` and ${missing.length - names.length} more` : "";
    return `${missing.length} of ${total} files still need to be chosen again: ${names.join(
        ", "
    )}${more}.`;
}

function codeOf(error: unknown): string | undefined {
    const code = (error as { body?: { code?: unknown } })?.body?.code;
    return typeof code === "string" ? code : undefined;
}

const REQUEST_ID_CONFLICT_MESSAGE =
    "An upload with these settings is already open for this location. Open Transfers to continue it.";
const CANCEL_WHILE_COMPLETING_MESSAGE = "Finishing up: try again in a minute.";

function assetKey(databaseId: string, assetId: string): string {
    return `${databaseId}/${assetId}`;
}

function statusOf(error: unknown): number {
    return typeof (error as any)?.status === "number" ? (error as any).status : 0;
}

function isSignIn(error: unknown): boolean {
    return (error as any)?.name === "SignInRequiredError";
}

function isAbort(error: unknown): boolean {
    return (
        (error as any)?.name === "AbortError" ||
        (error instanceof PartUploadError && error.kind === "aborted")
    );
}

function safeMessage(error: unknown): string {
    const text = error instanceof Error ? error.message : "";
    return stripQuery(text || "The request failed.").slice(0, 300);
}

function defaultSleep(ms: number, signal?: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
        if (signal?.aborted) {
            reject(Object.assign(new Error("Aborted"), { name: "AbortError" }));
            return;
        }
        const timer = setTimeout(() => {
            signal?.removeEventListener("abort", onAbort);
            resolve();
        }, ms);
        const onAbort = () => {
            clearTimeout(timer);
            reject(Object.assign(new Error("Aborted"), { name: "AbortError" }));
        };
        signal?.addEventListener("abort", onAbort, { once: true });
    });
}

/**
 * The transfer queue's logic: registers a session, sends parts through the global scheduler, retries,
 * pauses for offline and sign-in, resumes, and finalizes. It has no React in it. A surface hands files
 * over with `enqueue`; the panel reads the store.
 */
/** Start of the note a row shows while a part waits to be sent again. */
const RETRY_NOTE = "A part did not go through.";

export class TransferEngine {
    private sources = new Map<string, Map<string, FileSource>>();
    private controllers = new Map<string, AbortController>();
    private limits = new Map<string, SessionLimits>();
    private drives = new Map<string, number>();
    private expiryTimers = new Map<string, ReturnType<typeof setTimeout>>();
    /** One delayed read per succeeded session: the triggers run after the session completes. */
    private triggerTimers = new Map<string, ReturnType<typeof setTimeout>>();
    /** The load-time read of what the server says about a stored item, so a re-select can wait for it. */
    private refreshing = new Map<string, Promise<void>>();
    private fingerprint: (blob: Blob) => Promise<string>;
    /** Files whose fingerprint has been taken or tried in this tab. */
    private fingerprinted = new WeakSet<TransferFile>();
    /** Assets whose session create was refused (403 or 404), as `databaseId/assetId`, for the page lifetime. */
    private refusedAssets = new Set<string>();
    private online = true;
    private onlineWaiters: (() => void)[] = [];
    private now: () => number;
    private sleep: (ms: number, signal?: AbortSignal) => Promise<void>;
    private random: () => number;
    private newId: () => string;

    constructor(private deps: EngineDeps) {
        this.now = deps.now ?? (() => Date.now());
        this.sleep = deps.sleep ?? defaultSleep;
        this.fingerprint = deps.fingerprint ?? ((blob) => fingerprintOf(blob));
        this.random = deps.random ?? Math.random;
        this.newId = deps.newId ?? (() => globalThis.crypto.randomUUID());
        this.online = deps.isOnline ? deps.isOnline() : true;
        deps.scheduler.setCeiling(() => deps.crossTab.share());
    }

    // ---- hand-over -------------------------------------------------------------------------

    /**
     * Take the files of one transfer. Answers `legacy` when the deployment or the API's answer says the
     * session routes are not available to this user, so the surface keeps its own upload path. The
     * decision comes from the API response (a 403 or 404 on create), never from role logic here.
     */
    async enqueue(request: EnqueueRequest): Promise<EnqueueResult> {
        if (!this.deps.sessionsEnabled()) return { kind: "legacy", reason: "disabled" };
        if (this.refusedAssets.has(assetKey(request.databaseId, request.assetId)))
            return { kind: "legacy", reason: "denied" };
        let id = this.newId();
        const files: TransferFile[] = request.files.map((source) => ({
            relativeKey: source.relativeKey,
            sizeBytes: source.sizeBytes,
            lastModified: source.lastModified,
            contentType: source.contentType,
            state: "pending",
            partsDone: 0,
            bytesDone: 0,
        }));
        const item: TransferItem = {
            id,
            userId: this.deps.userId(),
            databaseId: request.databaseId,
            assetId: request.assetId,
            assetLabel: request.assetLabel,
            completionMode: request.completionMode ?? "autoMove",
            state: "preparing",
            createdAt: this.now(),
            files,
            canResume: false,
            canAbort: false,
        };
        this.sources.set(id, new Map(request.files.map((source) => [source.relativeKey, source])));
        let created;
        try {
            for (let attempt = 0; ; attempt++) {
                try {
                    created = await this.deps.api.create({
                        databaseId: item.databaseId,
                        assetId: item.assetId,
                        completionMode: item.completionMode,
                        clientRequestId: id,
                    });
                    break;
                } catch (error) {
                    // The id was used by a session that is no longer open: a new id is safe, once.
                    if (
                        attempt === 0 &&
                        statusOf(error) === 409 &&
                        codeOf(error) === "CLIENT_REQUEST_ID_USED"
                    ) {
                        const sources = this.sources.get(id)!;
                        this.sources.delete(id);
                        id = this.newId();
                        item.id = id;
                        this.sources.set(id, sources);
                        continue;
                    }
                    throw error;
                }
            }
        } catch (error) {
            this.sources.delete(id);
            if (statusOf(error) === 409 && codeOf(error) === "CLIENT_REQUEST_ID_CONFLICT") {
                throw new Error(REQUEST_ID_CONFLICT_MESSAGE);
            }
            const status = statusOf(error);
            if (status === 403 || status === 404) {
                this.refusedAssets.add(assetKey(item.databaseId, item.assetId));
                return { kind: "legacy", reason: "denied" };
            }
            throw error;
        }
        item.sessionId = created.sessionId;
        try {
            item.expiresAt = Date.parse(created.expiresAt) || undefined;
            item.canResume = created.canResume === true;
            item.canAbort = created.canAbort === true;
            this.limits.set(id, limitsFrom(created.limits));
            this.deps.onLimits?.(limitsFrom(created.limits));
            this.deps.store.put(item);
            this.persist(item);
            this.armExpiry(item);
        } catch (error) {
            // The session exists on the server but the queue cannot run it: end it, leave no row in the
            // panel, and let the surface use its direct upload.
            this.drop(id);
            await this.deps.api.cancel(created.sessionId).catch(() => undefined);
            throw error;
        }
        void this.run(id).catch((error) => this.handleRunFailure(item, error));
        return { kind: "queued", id };
    }

    /** Load this user's stored transfers. They wait for their files; the API says what each can do. */
    async init(): Promise<void> {
        const records = await this.deps.persistence.loadForUser(this.deps.userId(), this.now());
        for (const record of records) {
            if (this.deps.store.get(record.id)) continue;
            const item = this.fromPersisted(record);
            this.deps.store.put(item);
            this.armExpiry(item);
            if (item.sessionId) this.refreshing.set(item.id, this.refreshFromApi(item.id));
        }
    }

    private fromPersisted(record: PersistedItem): TransferItem {
        return {
            id: record.id,
            userId: record.userId,
            sessionId: record.sessionId,
            databaseId: record.databaseId,
            assetId: record.assetId,
            assetLabel: record.assetLabel,
            completionMode: record.completionMode,
            state: "needsFiles",
            createdAt: record.createdAt,
            expiresAt: record.expiresAt,
            files: record.files.map((file) => ({
                ...file,
                state: file.state === "uploading" ? "pending" : file.state,
                partsDone: 0,
                bytesDone: 0,
            })),
            canResume: false,
            canAbort: false,
        };
    }

    /**
     * Read the session's file list (paged) and set each local file's state from the server's. Called when
     * a stored item loads and before a resumed run sends anything, so a file the server already has is
     * never asked for parts again.
     */
    private async syncFilesFromServer(sessionId: string, signal?: AbortSignal): Promise<void> {
        const item = this.deps.store.all().find((candidate) => candidate.sessionId === sessionId);
        if (!item) return;
        const byId = new Map(
            item.files.filter((file) => file.fileId).map((file) => [file.fileId!, file])
        );
        const byKey = new Map(item.files.map((file) => [file.relativeKey, file]));
        let token: string | undefined;
        do {
            if (signal?.aborted) return;
            const page = await this.deps.api.listFiles(sessionId, token);
            for (const row of page.files ?? []) {
                const file = byId.get(row.fileId) ?? byKey.get(row.relativeKey);
                if (!file) continue;
                if (!file.fileId) {
                    file.fileId = row.fileId;
                    file.partCount = row.partCount;
                    file.partSizeBytes = row.partSizeBytes;
                }
                applyServerFileState(file, row.state);
                if (row.notices?.length) file.notices = row.notices;
            }
            token = page.nextToken;
        } while (token);
        this.persist(item);
    }

    /**
     * Re-read the server's state of every file of an item, so a count shown to the user (files already in
     * the asset) comes from the server and not from the last answer this tab happened to see. Best
     * effort: a failed read leaves the local states as they were.
     */
    async refreshFileStates(id: string): Promise<void> {
        const item = this.deps.store.get(id);
        if (!item?.sessionId || !item.files.length) return;
        try {
            await this.syncFilesFromServer(item.sessionId);
            this.deps.store.changed();
        } catch {
            // The local states stand.
        }
    }

    /** Ask the API what a stored entry can still do. A 403 or 404 shows the generic state and grants nothing. */
    private async refreshFromApi(id: string): Promise<void> {
        const item = this.deps.store.get(id);
        if (!item?.sessionId) return;
        try {
            const view = await this.deps.api.get(item.sessionId);
            item.canResume = view.canResume === true;
            item.canAbort = view.canAbort === true;
            const mapped = this.mapSessionStatus(view.status);
            if (mapped && mapped !== "finalizing") {
                this.finish(item, mapped);
                return;
            }
            if (mapped === "finalizing") this.setState(item, "finalizing");
            // The server's file states are the truth: files it has finished need no file from the user.
            await this.syncFilesFromServer(item.sessionId);
            this.deps.store.changed();
        } catch (error) {
            if (isSignIn(error)) {
                this.setState(item, "signInRequired");
                return;
            }
            this.denyAll(item, statusOf(error));
        }
    }

    // ---- controls --------------------------------------------------------------------------

    pause(id: string): void {
        const item = this.deps.store.get(id);
        if (!item || TERMINAL_STATES.includes(item.state)) return;
        this.controllers.get(id)?.abort();
        this.setState(item, "paused");
    }

    async resume(id: string): Promise<void> {
        const item = this.deps.store.get(id);
        if (!item || !item.canResume) return;
        if (!["paused", "failed", "signInRequired", "offline"].includes(item.state)) return;
        if (item.state === "signInRequired" && !(await this.deps.checkSession())) {
            item.message = "You are still signed out. Sign in again, then choose Resume.";
            this.deps.store.changed();
            return;
        }
        item.message = undefined;
        await this.run(id);
    }

    /** Cancel the session. Enabled only when the API said `canAbort`. */
    async cancel(id: string): Promise<void> {
        const item = this.deps.store.get(id);
        if (!item) return;
        if (!item.sessionId) {
            this.controllers.get(id)?.abort();
            this.drop(id);
            return;
        }
        if (!item.canAbort) return;
        this.controllers.get(id)?.abort();
        try {
            await this.deps.api.cancel(item.sessionId);
            this.finish(item, "cancelled");
        } catch (error) {
            if (isSignIn(error)) this.setState(item, "signInRequired");
            else if ([403, 404].includes(statusOf(error))) this.denyAll(item, statusOf(error));
            else if (statusOf(error) === 409 && codeOf(error) === "SESSION_COMPLETING") {
                item.message = CANCEL_WHILE_COMPLETING_MESSAGE;
                this.deps.store.changed();
            } else {
                item.message = "The cancel did not go through. Try again.";
                this.deps.store.changed();
            }
        }
    }

    /** Finish without the files that failed. */
    async finishWithoutFailed(id: string): Promise<void> {
        const item = this.deps.store.get(id);
        if (!item || !item.canResume || item.state !== "failed") return;
        item.skipFailed = true;
        item.message = undefined;
        await this.run(id);
    }

    /**
     * Upload again: send the current copy of one changed file in a new session, for the same asset and
     * the same relative path. The original session's other files are left as they are. The call is
     * made only when the API said the item may be resumed (`canResume`); the server decides whether a
     * new session may be created, and a refusal is shown, never worked around.
     */
    async uploadAgain(
        id: string,
        relativeKey: string
    ): Promise<"queued" | "refused" | "unavailable"> {
        const item = this.deps.store.get(id);
        const file = item?.files.find((candidate) => candidate.relativeKey === relativeKey);
        const source = this.sources.get(id)?.get(relativeKey);
        if (!item || !file || !file.changed || !source || !item.canResume) return "unavailable";
        const fresh = await source.getFile();
        const result = await this.enqueue({
            databaseId: item.databaseId,
            assetId: item.assetId,
            assetLabel: item.assetLabel,
            completionMode: item.completionMode,
            files: [
                {
                    relativeKey,
                    sizeBytes: fresh.size,
                    lastModified:
                        (fresh as { lastModified?: number }).lastModified ?? source.lastModified,
                    contentType: file.contentType,
                    getFile: source.getFile,
                },
            ],
        });
        if (result.kind !== "queued") {
            item.message =
                "The server does not allow a new upload of this file. Ask an administrator, or finish without it.";
            this.deps.store.changed();
            return "refused";
        }
        // The old copy is replaced: clean it up on the server (best effort) and leave it out of this session.
        if (item.sessionId && file.fileId) {
            await this.deps.api.skipFile(item.sessionId, file.fileId).catch(() => undefined);
        }
        file.state = "skipped";
        file.changed = false;
        file.error = undefined;
        this.persist(item);
        // Nothing else is waiting on the user: let the original session finish.
        const left = item.files.some((candidate) =>
            ["failed", "pending", "uploading"].includes(candidate.state)
        );
        if (!left) await this.resume(id);
        else this.deps.store.changed();
        return "queued";
    }

    // ---- sessions held elsewhere -----------------------------------------------------------

    /**
     * List this user's open sessions that this browser does not hold (started in the CLI or in another
     * browser) as rows that wait for files. The rows show only what the API's list says, including its
     * `canResume` and `canAbort`; nothing is derived here. A refused or failed list shows nothing.
     * Rows whose session is gone from the list are removed, and none is written to this browser's
     * storage until the user chooses files for it.
     */
    async discoverRemote(): Promise<void> {
        if (!this.deps.sessionsEnabled()) return;
        const found = new Map<string, SessionView>();
        try {
            let token: string | undefined;
            for (let page = 0; page < REMOTE_LIST_MAX_PAGES; page++) {
                const answer = await this.deps.api.list({ status: "OPEN", nextToken: token });
                for (const view of answer.sessions ?? []) {
                    if (view.uploadId && view.status === "OPEN") found.set(view.uploadId, view);
                }
                token = answer.nextToken;
                if (!token) break;
            }
        } catch {
            return;
        }
        const held = new Set<string>();
        for (const item of this.deps.store.all()) {
            if (!item.sessionId) continue;
            if (item.remote) {
                const view = found.get(item.sessionId);
                if (!view) this.drop(item.id);
                else this.applyRemote(item, view);
            } else {
                held.add(item.sessionId);
            }
        }
        const known = new Set(
            this.deps.store
                .all()
                .map((item) => item.sessionId)
                .filter(Boolean)
        );
        for (const [sessionId, view] of found) {
            if (held.has(sessionId) || known.has(sessionId)) continue;
            const item: TransferItem = {
                id: `${REMOTE_ID_PREFIX}${sessionId}`,
                userId: this.deps.userId(),
                sessionId,
                databaseId: view.databaseId ?? "",
                assetId: view.assetId ?? "",
                completionMode: view.completionMode ?? "autoMove",
                state: "needsFiles",
                createdAt: Date.parse(view.createdAt ?? "") || this.now(),
                expiresAt: Date.parse(view.expiresAt) || undefined,
                files: [],
                canResume: false,
                canAbort: false,
            };
            this.applyRemote(item, view);
            this.deps.store.put(item);
            this.armExpiry(item);
        }
        this.deps.store.changed();
    }

    private applyRemote(item: TransferItem, view: SessionView): void {
        item.canResume = view.canResume === true;
        item.canAbort = view.canAbort === true;
        item.expiresAt = Date.parse(view.expiresAt) || item.expiresAt;
        const counters = view.counters ?? {};
        item.remote = {
            fileCount: view.fileCount ?? 0,
            filesDone: (counters.filesDone ?? 0) + (counters.filesUploaded ?? 0),
            totalBytes: view.totalBytesDeclared ?? 0,
        };
    }

    /**
     * Read the files of a session held elsewhere and turn its row into an ordinary Needs files row, so the
     * files the user chooses next can be matched against them. Answers the item, or null when the list
     * could not be read (the row says why and stays as it was).
     */
    async adoptRemote(id: string): Promise<TransferItem | null> {
        const item = this.deps.store.get(id);
        if (!item?.sessionId) return null;
        if (!item.remote) return item;
        const files: TransferFile[] = [];
        try {
            let token: string | undefined;
            do {
                const page = await this.deps.api.listFiles(item.sessionId, token);
                for (const row of page.files ?? []) {
                    const file: TransferFile = {
                        relativeKey: row.relativeKey,
                        sizeBytes: row.sizeBytes,
                        lastModified: 0,
                        state: "pending",
                        partsDone: 0,
                        bytesDone: 0,
                        fileId: row.fileId,
                        partCount: row.partCount,
                        partSizeBytes: row.partSizeBytes,
                    };
                    applyServerFileState(file, row.state);
                    files.push(file);
                }
                token = page.nextToken;
            } while (token);
        } catch (error) {
            item.message = isSignIn(error)
                ? "Your sign-in expired. Sign in again, then choose the files."
                : "The files of this upload could not be read. Try again.";
            this.deps.store.changed();
            return null;
        }
        item.files = files;
        item.remote = undefined;
        item.message = undefined;
        this.persist(item);
        this.deps.store.changed();
        return item;
    }

    /**
     * Start an expired upload again as a new session for the same asset. The files come from this tab
     * when it still holds them, plus any the caller chooses. Answers `needsFiles` when files are missing
     * and none were chosen, `refused` when the server does not allow a new session, else `queued`.
     */
    async startAgain(
        id: string,
        chosen: FileSource[] = []
    ): Promise<"queued" | "needsFiles" | "refused"> {
        const item = this.deps.store.get(id);
        if (!item || item.state !== "expired") return "refused";
        const held = this.sources.get(id);
        const map = new Map(held ?? []);
        for (const source of chosen) map.set(source.relativeKey, source);
        const wanted = item.files.filter((file) => file.state !== "done");
        const files = wanted.flatMap((file) => map.get(file.relativeKey) ?? []);
        if (files.length === 0 || (chosen.length === 0 && files.length < wanted.length)) {
            return "needsFiles";
        }
        const result = await this.enqueue({
            databaseId: item.databaseId,
            assetId: item.assetId,
            assetLabel: item.assetLabel,
            completionMode: item.completionMode,
            files,
        });
        if (result.kind !== "queued") {
            item.message = PANEL_NEW_UPLOAD_REFUSED;
            this.deps.store.changed();
            return "refused";
        }
        this.drop(id);
        return "queued";
    }

    /** Remove a finished item from the panel and the store. */
    dismiss(id: string): void {
        const item = this.deps.store.get(id);
        if (item && TERMINAL_STATES.includes(item.state)) this.drop(id);
    }

    /**
     * Attach re-selected files to an item that lost them. Files match by path, size and modification
     * time; a file whose size or time changed is uploaded again from its first part. The item resumes
     * when every file it still needs has been given back.
     */
    reselect(id: string, files: FileSource[]): void {
        const item = this.deps.store.get(id);
        if (!item || item.state !== "needsFiles") return;
        const map = this.sources.get(id) ?? new Map<string, FileSource>();
        // Same size with a recorded fingerprint: the content is compared once the files are in.
        const checks: Promise<void>[] = [];
        for (const candidate of files) {
            const stored = item.files.find((file) => file.relativeKey === candidate.relativeKey);
            if (!stored) continue;
            const match = matchesStored(stored, candidate);
            if (match === "other") continue;
            map.set(candidate.relativeKey, candidate);
            // A file the server has finished is not sent again, whatever the re-selected copy looks like.
            const finished = ["done", "uploaded", "skipped"].includes(stored.state);
            if (finished) continue;
            if (match === "changed") {
                this.markChanged(stored);
            } else if (stored.fingerprint) {
                checks.push(
                    candidate
                        .getFile()
                        .then((blob) => this.fingerprint(blob))
                        .then((value) => {
                            if (value !== stored.fingerprint) this.markChanged(stored);
                        })
                        // A copy that cannot be read now is found when its parts are sent.
                        .catch(() => undefined)
                );
            }
        }
        this.sources.set(id, map);
        const missing = this.filesMissingSource(item);
        if (missing.length === 0) {
            item.message = undefined;
            // The API has not said yet what the item may do (the load-time read is still running): wait for
            // it, so the row does not read Paused for a pause the user never made.
            void Promise.all([...checks, this.refreshing.get(id) ?? Promise.resolve()]).then(() => {
                const current = this.deps.store.get(id);
                if (!current || current.state !== "needsFiles") return;
                if (current.canResume) {
                    void this.run(id);
                } else {
                    current.message =
                        "The server does not allow resuming this upload. Cancel it or start it again.";
                    this.setState(current, "failed");
                }
            });
        } else {
            item.message = missingNote(missing, item.files.length);
            this.deps.store.changed();
        }
    }

    /**
     * The file's size or content differs from the one the upload started with. It stays Failed with the
     * reason; the row offers Upload again, which starts a new session for this file alone. The copy the
     * user chose is kept as the source for that.
     */
    private markChanged(file: TransferFile): void {
        file.state = "failed";
        file.changed = true;
        file.error = "This file changed since the upload started.";
    }

    /**
     * Record the file's fingerprint right before its first part goes out, from the copy being sent, and
     * store it with the item. Done per file when the file's turn comes, never for the whole queue up front:
     * a run of many large files would otherwise read the ends of every file before sending a byte. A file
     * that cannot be hashed gets none and is compared by size only.
     */
    private async recordFingerprint(
        item: TransferItem,
        file: TransferFile,
        blob: Blob
    ): Promise<void> {
        if (file.fingerprint || this.fingerprinted.has(file)) return;
        this.fingerprinted.add(file);
        try {
            file.fingerprint = await this.fingerprint(blob);
            this.persist(item);
        } catch {
            // Left without one: compared by size only.
        }
    }

    private filesMissingSource(item: TransferItem): TransferFile[] {
        const map = this.sources.get(item.id);
        // Finishing without the failed files sends none of them, so they need no source.
        const unneeded = item.skipFailed
            ? ["done", "uploaded", "skipped", "failed"]
            : ["done", "uploaded", "skipped"];
        return item.files.filter(
            (file) => !unneeded.includes(file.state) && !map?.has(file.relativeKey)
        );
    }

    // ---- connectivity and sign-in ----------------------------------------------------------

    setOnline(online: boolean): void {
        if (this.online === online) return;
        this.online = online;
        this.deps.scheduler.setPaused(!online);
        for (const item of this.deps.store.all()) {
            if (!online && ["active", "retrying"].includes(item.state))
                this.setState(item, "offline");
            if (online && item.state === "offline") this.setState(item, "active");
        }
        if (online) {
            const waiters = this.onlineWaiters;
            this.onlineWaiters = [];
            waiters.forEach((wake) => wake());
        }
    }

    /** After the window regains focus: retry the items that waited for sign-in. */
    async recheckSignIn(): Promise<void> {
        const waiting = this.deps.store.all().filter((item) => item.state === "signInRequired");
        if (!waiting.length) return;
        if (!(await this.deps.checkSession())) return;
        for (const item of waiting) void this.resume(item.id);
    }

    private waitOnline(signal: AbortSignal): Promise<void> {
        if (this.online) return Promise.resolve();
        return new Promise((resolve, reject) => {
            const wake = () => {
                signal.removeEventListener("abort", onAbort);
                resolve();
            };
            const onAbort = () => {
                this.onlineWaiters = this.onlineWaiters.filter((waiter) => waiter !== wake);
                reject(Object.assign(new Error("Aborted"), { name: "AbortError" }));
            };
            signal.addEventListener("abort", onAbort, { once: true });
            this.onlineWaiters.push(wake);
        });
    }

    // ---- the run ---------------------------------------------------------------------------

    private async run(id: string): Promise<void> {
        const item = this.deps.store.get(id);
        if (!item || !item.sessionId) return;
        if (this.controllers.has(id) && !this.controllers.get(id)!.signal.aborted) return;
        if (!item.files.length) {
            // A session that holds no files has nothing to send or to complete: the server would refuse
            // it, and trying again would loop. It can only be cancelled.
            item.message = "This upload session has no files. Cancel it to remove it.";
            item.canResume = false;
            this.setState(item, "failed");
            return;
        }
        const missing = this.filesMissingSource(item);
        if (missing.length) {
            item.message = `${missing.length} of ${item.files.length} files need to be chosen again.`;
            this.setState(item, "needsFiles");
            return;
        }
        if (!(await this.deps.crossTab.claimItem(id))) {
            item.message = "This upload is running in another tab.";
            this.setState(item, "paused");
            return;
        }
        const controller = new AbortController();
        this.controllers.set(id, controller);
        item.message = undefined;
        this.setState(item, "preparing");
        this.wantStreams();
        try {
            await this.drive(item, controller);
        } catch (error) {
            this.handleRunFailure(item, error);
        } finally {
            if (this.controllers.get(id) === controller) this.controllers.delete(id);
            this.deps.crossTab.releaseItem(id);
            this.wantStreams();
            this.deps.store.changed();
        }
    }

    private wantStreams(): void {
        const running = [...this.controllers.values()].some((c) => !c.signal.aborted);
        this.deps.crossTab.setWanted(running ? this.deps.scheduler.limit : 0);
    }

    private handleRunFailure(item: TransferItem, error: unknown): void {
        if (isAbort(error)) return;
        if (isSignIn(error)) {
            this.setState(item, "signInRequired");
            return;
        }
        const status = statusOf(error);
        if (status === 403 || status === 404) {
            this.denyAll(item, status);
            return;
        }
        if (status === 410) {
            this.finish(item, "expired");
            return;
        }
        if (status === 429 || status === 503) {
            // The server kept limiting requests after the paced retries. The session stays open and can be
            // resumed; the files already stored are kept.
            item.message =
                "The server is limiting requests right now. Choose Resume to continue; the files already sent are kept.";
            this.setState(item, "failed");
            return;
        }
        if (status >= 500 || (status === 0 && error instanceof TypeError)) {
            // A transient server or network error that kept coming after the paced retries.
            item.message =
                "The server did not answer properly after several tries. Choose Resume to continue; the files already sent are kept.";
            this.setState(item, "failed");
            return;
        }
        item.message = safeMessage(error);
        this.setState(item, "failed");
    }

    private async drive(item: TransferItem, controller: AbortController): Promise<void> {
        const signal = controller.signal;
        const sessionId = item.sessionId!;
        const limits = this.limits.get(item.id) ?? DEFAULT_LIMITS;
        const driveCount = this.drives.get(item.id) ?? 0;
        this.drives.set(item.id, driveCount + 1);
        const resumed = driveCount > 0 || item.files.some((file) => file.fileId);
        if (!item.skipFailed) {
            item.files.forEach((file) => {
                if (file.state === "failed" && !file.changed) file.state = "pending";
            });
        }

        if (resumed) {
            await this.syncFilesFromServer(sessionId, signal);
            // The session may have moved on while this tab was away (completed, cancelled, expired).
            const view = await this.deps.api.get(sessionId);
            item.canResume = view.canResume === true;
            item.canAbort = view.canAbort === true;
            const mapped = this.mapSessionStatus(view.status);
            if (mapped === "finalizing") {
                await this.finalize(item, sessionId, signal);
                return;
            }
            if (mapped) {
                this.finish(item, mapped);
                return;
            }
        }

        await this.registerAll(item, limits, signal);
        if (signal.aborted) return;

        this.setState(item, this.online ? "active" : "offline");
        const revisit = new Set<TransferFile>();
        for (let pass = 0; pass < UPLOAD_PASSES; pass++) {
            const todo = item.files.filter((file) =>
                ["pending", "uploading", "changed"].includes(file.state)
            );
            if (!todo.length) break;
            revisit.clear();
            await this.uploadFiles(item, todo, limits, resumed || pass > 0, revisit, controller);
            if (signal.aborted) return;
            if (!revisit.size) break;
            revisit.forEach((file) => (file.state = "pending"));
        }
        if (signal.aborted) return;

        const failed = item.files.filter(
            (file) => file.state === "failed" || file.state === "pending"
        );
        if (failed.length && !item.skipFailed) {
            const changedCount = failed.filter((file) => file.changed).length;
            item.message = `${failed.length} ${
                failed.length === 1 ? "file" : "files"
            } did not upload.${
                changedCount
                    ? ` ${changedCount} changed since the upload started: use Upload again on each, or finish without them.`
                    : ""
            }`;
            this.setState(item, "failed");
            return;
        }
        await this.finalize(item, sessionId, signal);
    }

    private async registerAll(
        item: TransferItem,
        limits: SessionLimits,
        signal: AbortSignal
    ): Promise<void> {
        const sessionId = item.sessionId!;
        for (let pass = 0; pass < REGISTER_PASSES; pass++) {
            const todo = item.files.filter((file) => !file.fileId && file.state !== "failed");
            if (!todo.length) return;
            for (let at = 0; at < todo.length; at += limits.maxFilesPerRegisterCall) {
                const batch = todo.slice(at, at + limits.maxFilesPerRegisterCall);
                const response = await this.deps.api.registerFiles(
                    sessionId,
                    batch.map((file) => ({
                        relativeKey: file.relativeKey,
                        sizeBytes: file.sizeBytes,
                        contentType: file.contentType,
                    }))
                );
                if (signal.aborted) return;
                response.files.forEach((result, index) =>
                    this.applyRegistration(batch[index], result)
                );
                this.persist(item);
            }
            if (!item.files.some((file) => !file.fileId && file.state !== "failed")) return;
            await this.sleep(fullJitterDelay(pass + 1, this.random), signal);
        }
        for (const file of item.files) {
            if (!file.fileId && file.state !== "failed") {
                file.state = "failed";
                file.error = "The server could not register this file. Resume to try again.";
            }
        }
    }

    private applyRegistration(file: TransferFile | undefined, result: RegisterResult): void {
        if (!file || !result) return;
        if (result.status === "registered" || result.status === "exists") {
            file.fileId = result.fileId;
            if (result.notices?.length) file.notices = result.notices;
            file.partCount = result.partCount;
            file.partSizeBytes = result.partSizeBytes;
            const state = (result.state ?? "PENDING").toUpperCase();
            if (state === "DONE") file.state = "done";
            else if (["UPLOADED", "MOVING"].includes(state)) file.state = "uploaded";
            else if (["SKIPPED", "CANCELLED", "EXPIRED"].includes(state)) file.state = "skipped";
            else if (state === "FAILED") file.state = "pending";
        } else if (result.status === "rejected" || result.status === "limit") {
            file.state = "failed";
            file.error = refusalMessage(result.reason, result.segment);
        } else if (result.status === "conflict") {
            file.state = "failed";
            file.error =
                "A different file with this path is already in the upload. Add it again as a new upload.";
        }
        // notAttempted and error leave the file unregistered: the next pass sends it again.
    }

    /** Send every part of the files through the global scheduler. */
    private async uploadFiles(
        item: TransferItem,
        files: TransferFile[],
        limits: SessionLimits,
        useMissing: boolean,
        revisit: Set<TransferFile>,
        controller: AbortController
    ): Promise<void> {
        const signal = controller.signal;
        const sessionId = item.sessionId!;
        const sources = this.sources.get(item.id)!;
        const outstanding = new Map<TransferFile, number>();
        const exhausted = new Set<TransferFile>();
        const finishing: TransferFile[] = [];
        let flushing: Promise<void> = Promise.resolve();
        // Files whose complete call must be asked again, and files the server is assembling itself.
        const settle = new Set<TransferFile>();
        const queued = new Set<TransferFile>();

        // In "add each file as it finishes" mode a finished file is completed at once, so the server can
        // move it into the asset while the rest still upload. Files that finish while a call is in
        // flight wait for it and go out together, so a folder of tiny files does not make one call each.
        const eager = item.completionMode === "autoMove";
        let inFlight = 0;
        const flushCompletions = (force: boolean) => {
            const batchSize = limits.maxFilesPerBatchComplete;
            if (!finishing.length) return;
            if (
                !force &&
                !(eager && inFlight === 0) &&
                finishing.length < batchSize &&
                !finishing.some((f) => (f.partCount ?? 0) > 1)
            )
                return;
            const batch = finishing.splice(0, batchSize);
            inFlight += 1;
            flushing = flushing.then(async () => {
                try {
                    await this.completeFiles(
                        item,
                        sessionId,
                        batch,
                        { revisit, settle, queued },
                        signal
                    );
                    if (eager && !signal.aborted) {
                        await this.sleep(EAGER_COMPLETE_GAP_MS, signal).catch(() => undefined);
                    }
                } finally {
                    inFlight -= 1;
                    if (eager && !signal.aborted) flushCompletions(false);
                }
            });
        };
        const maybeDone = (file: TransferFile) => {
            if (file.state === "failed" || !exhausted.has(file) || (outstanding.get(file) ?? 0) > 0)
                return;
            if (finishing.includes(file) || ["uploaded", "done", "skipped"].includes(file.state))
                return;
            finishing.push(file);
            flushCompletions(false);
        };

        const queue: TransferFile[] = [];
        for (const file of files) {
            if (file.sizeBytes === 0 || (file.partCount ?? 0) === 0) {
                exhausted.add(file);
                outstanding.set(file, 0);
                maybeDone(file);
            } else {
                queue.push(file);
            }
        }
        const feed = new PartFeed(
            this.deps.api,
            sessionId,
            queue,
            limits.maxUrlsPerCall,
            useMissing,
            signal,
            (file) => {
                exhausted.add(file);
                maybeDone(file);
            }
        );
        let fatal: unknown;
        const worker = async () => {
            for (;;) {
                if (signal.aborted) return;
                const part = await feed.next();
                if (!part) return;
                const file = part.file;
                if (file.state === "failed") continue;
                outstanding.set(file, (outstanding.get(file) ?? 0) + 1);
                file.state = "uploading";
                try {
                    await this.sendPart(
                        item,
                        part,
                        sources.get(file.relativeKey)!,
                        sessionId,
                        signal
                    );
                    file.partsDone += 1;
                } catch (error) {
                    if (isAbort(error) || isSignIn(error)) {
                        fatal ??= error;
                        controller.abort();
                        return;
                    }
                    if (item.message?.startsWith(RETRY_NOTE)) item.message = undefined;
                    file.state = "failed";
                    if (error instanceof ChangedFileError) file.changed = true;
                    file.error =
                        error instanceof ChangedFileError
                            ? "This file changed since the upload started."
                            : "A part could not be sent after several tries. Resume to try again.";
                    this.persist(item);
                } finally {
                    outstanding.set(file, (outstanding.get(file) ?? 1) - 1);
                    maybeDone(file);
                }
            }
        };
        const workers = Array.from(
            { length: Math.min(8, Math.max(2, this.deps.scheduler.limit)) },
            worker
        );
        const results = await Promise.allSettled(workers);
        const rejected = results.find((r) => r.status === "rejected") as
            | PromiseRejectedResult
            | undefined;
        if (fatal ?? rejected) {
            // A sign-in lapse outranks the aborts it caused in the other workers.
            throw fatal ?? rejected!.reason;
        }
        queue.forEach((file) => {
            exhausted.add(file);
            maybeDone(file);
        });
        while (finishing.length) flushCompletions(true);
        await flushing;
        await flushing;
        await this.settleCompletions(item, sessionId, limits, { revisit, settle, queued }, signal);
        // A file with parts the server still lacks is revisited in the next pass in missing mode.
    }

    /**
     * Ask the server to complete a batch of files and apply each file's own result. The `status` field
     * decides; a missing field never means success (the server leaves out `httpStatus` for a file it
     * could not get to yet, and sends `retry` for it). Statuses of the batch route: completed, queued
     * (the server assembles a large file itself), pending and retry and error (ask again later),
     * incomplete and reupload (parts are missing: send them), partsChanged (another upload rewrote parts
     * while completing: ask again later), mismatch and notCompletable and notFound (the file failed).
     */
    private async completeFiles(
        item: TransferItem,
        sessionId: string,
        batch: TransferFile[],
        sets: CompletionSets,
        signal: AbortSignal
    ): Promise<void> {
        if (signal.aborted) return;
        const ids = batch.map((file) => file.fileId!).filter(Boolean);
        if (!ids.length) return;
        const response = await this.deps.api.completeFiles(sessionId, ids);
        const byId = new Map((response.files ?? []).map((result) => [result.fileId, result]));
        for (const file of batch) {
            // A file the answer leaves out is asked again, as the CLI does.
            const result = byId.get(file.fileId!) ?? { fileId: file.fileId!, status: "retry" };
            this.applyCompletion(file, result.status, sets, result.state);
        }
        this.persist(item);
        this.deps.store.changed();
    }

    private applyCompletion(
        file: TransferFile,
        status: string | undefined,
        sets: CompletionSets,
        serverState?: string
    ): void {
        // A file the server is already finished with is finished, whatever the call answered.
        if (status !== "completed" && applyServerFileState(file, serverState)) return;
        switch (status) {
            case "completed":
                file.state = "uploaded";
                file.bytesDone = file.sizeBytes;
                return;
            case "queued":
                sets.queued.add(file);
                return;
            case "incomplete":
            case "reupload":
                sets.revisit.add(file);
                return;
            // partsChanged: another upload of this file was still sending parts while it was completed
            // (#1528 D2). The parts are all stored, so it is completed again after a wait.
            case "pending":
            case "retry":
            case "error":
            case "partsChanged":
            case undefined:
                sets.settle.add(file);
                return;
            default:
                // mismatch, notCompletable, notFound and anything this client does not know.
                file.state = "failed";
                file.error =
                    status === "mismatch"
                        ? "The stored parts did not match the file. Resume to send it again."
                        : "The server could not complete this file. Resume to try again.";
        }
    }

    /**
     * Ask again for the files the server could not complete yet, with growing waits, and wait for the
     * files the server assembles itself. Files still open after the waits go back to pending, so the
     * item ends Failed and resumable with the finished files kept; the session complete is only called
     * when every file is completed or skipped.
     */
    private async settleCompletions(
        item: TransferItem,
        sessionId: string,
        limits: SessionLimits,
        sets: CompletionSets,
        signal: AbortSignal
    ): Promise<void> {
        let delay = SETTLE_FIRST_WAIT_MS;
        let idleRounds = 0;
        while (sets.settle.size && !signal.aborted) {
            await this.sleep(Math.round(delay * (0.75 + this.random() * 0.5)), signal);
            const files = [...sets.settle];
            sets.settle.clear();
            for (let at = 0; at < files.length; at += limits.maxFilesPerBatchComplete) {
                await this.completeFiles(
                    item,
                    sessionId,
                    files.slice(at, at + limits.maxFilesPerBatchComplete),
                    sets,
                    signal
                );
            }
            const progressed = sets.settle.size < files.length;
            idleRounds = progressed ? 0 : idleRounds + 1;
            delay = progressed ? SETTLE_FIRST_WAIT_MS : Math.min(SETTLE_MAX_WAIT_MS, delay * 1.5);
            if (idleRounds >= SETTLE_MAX_IDLE_ROUNDS) break;
        }
        for (const file of sets.settle) this.leaveOpen(file);
        sets.settle.clear();
        if (sets.queued.size && !signal.aborted)
            await this.waitForServerAssembly(sessionId, sets.queued, signal);
        for (const file of sets.queued) this.leaveOpen(file);
        sets.queued.clear();
        this.persist(item);
        this.deps.store.changed();
    }

    /** Poll the file list until the server has finished the files it assembles itself. */
    private async waitForServerAssembly(
        sessionId: string,
        waiting: Set<TransferFile>,
        signal: AbortSignal
    ): Promise<void> {
        let delay = SETTLE_FIRST_WAIT_MS;
        const deadline = this.now() + ASSEMBLY_WAIT_MS;
        while (waiting.size && !signal.aborted && this.now() < deadline) {
            await this.sleep(delay, signal);
            delay = Math.min(SETTLE_MAX_WAIT_MS, delay * 1.5);
            let token: string | undefined;
            do {
                const page = await this.deps.api.listFiles(sessionId, token);
                for (const row of page.files) {
                    const file = [...waiting].find((candidate) => candidate.fileId === row.fileId);
                    if (!file) continue;
                    if (["UPLOADED", "MOVING", "DONE"].includes(row.state)) {
                        file.state = "uploaded";
                        file.bytesDone = file.sizeBytes;
                        waiting.delete(file);
                    } else if (["FAILED", "SKIPPED", "CANCELLED", "EXPIRED"].includes(row.state)) {
                        file.state = "failed";
                        file.error =
                            "The server could not assemble this file. Resume to try again.";
                        waiting.delete(file);
                    }
                }
                token = page.nextToken;
            } while (token && waiting.size && !signal.aborted);
        }
    }

    private leaveOpen(file: TransferFile): void {
        file.state = "pending";
        file.error = "The server has not finished this file yet. Resume to check it again.";
    }

    private async sendPart(
        item: TransferItem,
        part: Part,
        source: FileSource,
        sessionId: string,
        signal: AbortSignal
    ): Promise<void> {
        let url = part.url;
        let last = 0;
        let firstFailureAt = 0;
        for (let attempt = 0; ; attempt++) {
            // Time spent offline does not use up the retry window.
            const waitStart = this.now();
            await this.waitOnline(signal);
            if (firstFailureAt) firstFailureAt += this.now() - waitStart;
            const release = await this.deps.scheduler.acquire(signal);
            try {
                const blob = await source.getFile();
                if (blob.size !== part.file.sizeBytes) throw new ChangedFileError();
                // Once per file, before its first part goes out; later parts do not wait for it.
                if (!part.file.fingerprint && !this.fingerprinted.has(part.file)) {
                    await this.recordFingerprint(item, part.file, blob);
                }
                await this.deps.putPart(url, blob.slice(part.start, part.start + part.length), {
                    signal,
                    onProgress: (loaded) => {
                        part.file.bytesDone += loaded - last;
                        last = loaded;
                        this.deps.store.touch();
                    },
                });
                this.deps.scheduler.reportSuccess();
                if (item.state === "retrying") {
                    item.message = undefined;
                    this.setState(item, "active");
                }
                return;
            } catch (error) {
                part.file.bytesDone = Math.max(0, part.file.bytesDone - last);
                last = 0;
                if (error instanceof ChangedFileError || isAbort(error)) throw error;
                const kind = error instanceof PartUploadError ? error.kind : "network";
                if (kind === "throttle" || kind === "network") this.deps.scheduler.reportFailure();
                if (!firstFailureAt) firstFailureAt = this.now();
                if (
                    !isRetryable(kind) ||
                    attempt >= MAX_PART_RETRIES ||
                    this.now() - firstFailureAt >= PART_RETRY_WINDOW_MS
                ) {
                    throw error;
                }
                if (kind === "urlRefused") {
                    const fresh = await this.deps.api.partUrls(
                        sessionId,
                        part.file.fileId!,
                        { partNumbers: [part.partNumber] },
                        signal
                    );
                    url = fresh.urls[0]?.url ?? url;
                }
            } finally {
                release();
            }
            const delay = fullJitterDelay(attempt + 1, this.random);
            item.message = `${RETRY_NOTE} Trying again in ${Math.max(
                1,
                Math.round(delay / 1000)
            )} s.`;
            if (item.state === "active") this.setState(item, "retrying");
            else this.deps.store.changed();
            await this.sleep(delay, signal);
        }
    }

    private async finalize(
        item: TransferItem,
        sessionId: string,
        signal: AbortSignal
    ): Promise<void> {
        this.setState(item, "finalizing");
        let accepted = false;
        for (let attempt = 0; attempt < FINALIZE_RETRIES && !accepted; attempt++) {
            try {
                await this.deps.api.completeSession(sessionId, item.skipFailed === true);
                accepted = true;
            } catch (error) {
                const status = statusOf(error);
                const code = (error as any)?.body?.code;
                // Files the server is still assembling answer 409: wait and ask again.
                if (status === 409 && (code === "FILES_NOT_READY" || code === "RETRY")) {
                    await this.sleep(Math.min(5000, 1000 + attempt * 500), signal);
                    continue;
                }
                throw error;
            }
        }
        if (!accepted) {
            item.message = "The server is still assembling files. Choose Resume to check again.";
            this.setState(item, "failed");
            return;
        }
        let wait = 2000;
        for (;;) {
            const view = await this.deps.api.get(sessionId);
            item.canResume = view.canResume === true;
            item.canAbort = view.canAbort === true;
            const mapped = this.mapSessionStatus(view.status);
            if (mapped && mapped !== "finalizing") {
                this.finish(item, mapped);
                return;
            }
            await this.sleep(wait, signal);
            wait = Math.min(15000, Math.round(wait * 1.5));
        }
    }

    private mapSessionStatus(status: string): TransferState | null {
        switch (status) {
            case "COMPLETED":
                return "succeeded";
            case "COMPLETED_WITH_ERRORS":
            case "FAILED":
                return "failed";
            case "CANCELLED":
                return "cancelled";
            case "EXPIRED":
            case "EXPIRING":
                return "expired";
            case "COMPLETING":
                return "finalizing";
            default:
                return null;
        }
    }

    // ---- state helpers ---------------------------------------------------------------------

    private setState(item: TransferItem, state: TransferState): void {
        item.state = state;
        this.persist(item);
        this.deps.store.changed();
    }

    private finish(item: TransferItem, state: TransferState): void {
        if (state === "failed" && !item.message) {
            item.message = `The server finished the upload, but some files were not added to the ${Synonyms.asset}.`;
        }
        item.canResume = false;
        item.canAbort = false;
        item.remote = undefined;
        this.setState(item, state);
        if (state === "succeeded" || state === "cancelled" || state === "expired") {
            this.deps.persistence.markRemoved(item.id);
        }
        this.clearTimer(item.id);
        if (state === "succeeded") this.armTriggerCheck(item);
    }

    /**
     * The workflow triggers of a session run after it completes, so a completed row reads the session once more after
     * TRIGGER_CHECK_DELAY_MS for the files they did not launch (the API's `filesNotLaunchedByTriggers`). Best effort:
     * an error shows nothing.
     */
    private armTriggerCheck(item: TransferItem): void {
        if (!item.sessionId || this.triggerTimers.has(item.id)) return;
        const sessionId = item.sessionId;
        this.triggerTimers.set(
            item.id,
            setTimeout(() => {
                this.triggerTimers.delete(item.id);
                void (async () => {
                    try {
                        const view = await this.deps.api.get(sessionId);
                        const total = view.filesNotLaunchedByTriggers?.totalFiles ?? 0;
                        const current = this.deps.store.get(item.id);
                        if (current && total > 0) {
                            current.filesNotLaunchedByTriggers = total;
                            this.deps.store.changed();
                        }
                    } catch {
                        // Nothing to show.
                    }
                })();
            }, this.deps.triggerCheckDelayMs ?? TRIGGER_CHECK_DELAY_MS)
        );
    }

    /** A 403 or 404 on a stored entry: the generic state, and nothing is granted. */
    private denyAll(item: TransferItem, status: number): void {
        item.canResume = false;
        item.canAbort = false;
        item.message = GENERIC_UNAVAILABLE;
        this.setState(item, status === 410 ? "expired" : "failed");
    }

    private persist(item: TransferItem): void {
        if (item.sessionId && !item.remote) this.deps.persistence.markDirty(item);
    }

    private drop(id: string): void {
        this.controllers.get(id)?.abort();
        this.sources.delete(id);
        this.clearTimer(id);
        const triggerTimer = this.triggerTimers.get(id);
        if (triggerTimer) clearTimeout(triggerTimer);
        this.triggerTimers.delete(id);
        this.deps.persistence.markRemoved(id);
        this.deps.store.remove(id);
    }

    private armExpiry(item: TransferItem): void {
        if (!item.expiresAt) return;
        const wait = Math.min(MAX_TIMER_MS, Math.max(0, item.expiresAt - this.now()));
        this.clearTimer(item.id);
        this.expiryTimers.set(
            item.id,
            setTimeout(() => {
                const current = this.deps.store.get(item.id);
                if (!current || TERMINAL_STATES.includes(current.state)) return;
                if (current.expiresAt && current.expiresAt > this.now()) {
                    this.armExpiry(current);
                    return;
                }
                this.controllers.get(item.id)?.abort();
                this.finish(current, "expired");
            }, wait)
        );
    }

    private clearTimer(id: string): void {
        const timer = this.expiryTimers.get(id);
        if (timer) clearTimeout(timer);
        this.expiryTimers.delete(id);
    }

    /** Empty everything after a sign-out, once revokeSession() has resolved. */
    async purgeAfterSignOut(): Promise<void> {
        for (const controller of this.controllers.values()) controller.abort();
        this.controllers.clear();
        this.sources.clear();
        this.expiryTimers.forEach((timer) => clearTimeout(timer));
        this.expiryTimers.clear();
        this.triggerTimers.forEach((timer) => clearTimeout(timer));
        this.triggerTimers.clear();
        this.deps.store.clear();
        await this.deps.persistence.purgeAll();
    }
}

/**
 * Hands out the parts of a list of files one at a time. URLs come in windows (one API call each) so a
 * file of 10,000 parts never holds more than one window. A fresh file asks for part ranges; a file
 * that may already hold parts asks for the parts the server lacks.
 */
class PartFeed {
    private index = 0;
    private window: PartUrl[] = [];
    private nextPart = 1;
    private token: string | undefined;
    private windowDone = false;
    private chain: Promise<unknown> = Promise.resolve();

    constructor(
        private api: SessionApi,
        private sessionId: string,
        private files: TransferFile[],
        private perCall: number,
        private missingMode: boolean,
        private signal: AbortSignal,
        private onFileExhausted: (file: TransferFile) => void
    ) {}

    /** Set when the server refused the several-files route in missing mode; each file then asks alone. */
    private missingBatchUnsupported = false;

    /** URLs fetched ahead for several small files in one call. */
    private prefetched = new Map<TransferFile, PartUrl[]>();

    /** Serialised, so two workers never fetch the same window. */
    next(): Promise<Part | null> {
        const result = this.chain.then(() => this.take());
        this.chain = result.catch(() => undefined);
        return result;
    }

    private async take(): Promise<Part | null> {
        for (;;) {
            if (this.signal.aborted) return null;
            const file = this.files[this.index];
            if (!file) return null;
            if (file.state === "failed") {
                this.advance();
                continue;
            }
            if (this.window.length === 0) {
                if (this.windowDone) {
                    this.onFileExhausted(file);
                    this.advance();
                    continue;
                }
                try {
                    await this.fetchWindow(file);
                } catch (error) {
                    // The file is not pending any more (the server finished or skipped it): take the
                    // server's state for this one file and go on; it does not fail the item.
                    const answer = error as { status?: number; body?: { state?: string } };
                    if (answer?.status !== 409 || !answer.body?.state) throw error;
                    if (!applyServerFileState(file, answer.body.state)) {
                        file.state = "failed";
                        file.error =
                            "The server could not take this file in its current state. Resume to try again.";
                    }
                    this.window = [];
                    this.windowDone = true;
                }
                continue;
            }
            const row = this.window.shift()!;
            const partSize = file.partSizeBytes ?? row.contentLength;
            return {
                file,
                partNumber: row.partNumber,
                start: (row.partNumber - 1) * partSize,
                length: row.contentLength,
                url: row.url,
            };
        }
    }

    private advance(): void {
        this.index += 1;
        this.window = [];
        this.nextPart = 1;
        this.token = undefined;
        this.windowDone = false;
    }

    /** A file whose URLs can be asked for with other files' in one call. */
    private batchable(file: TransferFile): boolean {
        const count = file.partCount ?? 0;
        if (!file.fileId || file.state === "failed" || count < 1) return false;
        // A resumed file asks the server which parts it lacks, except a one-part file, which is just sent again.
        return this.missingMode && file.state !== "changed"
            ? count === 1
            : count <= MULTI_FILE_MAX_PARTS;
    }

    /**
     * Fetch the URLs of this file and the files after it that are batchable, in one call: many small files
     * cost a few calls, not one each. Files the server did not fully answer fall back to their own call.
     */
    private async prefetchGroup(from: number): Promise<void> {
        const group: TransferFile[] = [];
        let urls = 0;
        for (let i = from; i < this.files.length && group.length < MULTI_FILE_CAP; i++) {
            const candidate = this.files[i];
            if (!this.batchable(candidate)) break;
            const count = candidate.partCount ?? 0;
            if (urls + count > this.perCall) break;
            urls += count;
            group.push(candidate);
        }
        if (group.length < 2) return;
        const response = await this.api.partUrlsForFiles(
            this.sessionId,
            group.map((file) => ({
                fileId: file.fileId!,
                partNumbers: Array.from({ length: file.partCount ?? 0 }, (_v, i) => i + 1),
            })),
            this.signal
        );
        for (const answer of response.files ?? []) {
            const file = group.find((candidate) => candidate.fileId === answer.fileId);
            if (!file || answer.truncated || !answer.urls || answer.urls.length !== file.partCount)
                continue;
            this.prefetched.set(file, answer.urls);
        }
    }

    /** A resumed multi-part file whose missing parts can be asked for together with other files'. */
    private missingBatchable(file: TransferFile): boolean {
        return (
            this.missingMode &&
            !this.missingBatchUnsupported &&
            file.state !== "changed" &&
            !!file.fileId &&
            (file.partCount ?? 0) > 1
        );
    }

    /**
     * Resume of many files: ask for the missing parts of up to `perCall` files (the server caps a call at
     * 200) in one call, `{ fileId, missing: true }` each, instead of one call per file. A file the server
     * answers only in part (a next token, or cut by the response budget) asks alone. A server that does not
     * know the shape answers 400 or 422, and the feed goes back to one call per file.
     */
    private async prefetchMissingGroup(from: number): Promise<void> {
        const group: TransferFile[] = [];
        for (
            let i = from;
            i < this.files.length && group.length < Math.min(this.perCall, MULTI_FILE_SERVER_CAP);
            i++
        ) {
            if (!this.missingBatchable(this.files[i])) break;
            group.push(this.files[i]);
        }
        if (group.length < 2) return;
        let response;
        try {
            response = await this.api.partUrlsForFiles(
                this.sessionId,
                group.map((file) => ({ fileId: file.fileId!, missing: true })),
                this.signal
            );
        } catch (error) {
            const status = (error as { status?: number })?.status;
            if (status === 400 || status === 422) {
                this.missingBatchUnsupported = true;
                return;
            }
            throw error;
        }
        for (const answer of response.files ?? []) {
            const file = group.find((candidate) => candidate.fileId === answer.fileId);
            if (!file || answer.truncated || answer.nextToken || !answer.urls) continue;
            if (answer.partsPresent !== undefined && file.partSizeBytes) {
                file.partsDone = Math.max(file.partsDone, answer.partsPresent);
                file.bytesDone = Math.max(
                    file.bytesDone,
                    Math.min(file.sizeBytes, answer.partsPresent * file.partSizeBytes)
                );
            }
            this.prefetched.set(file, answer.urls);
        }
    }

    private async fetchWindow(file: TransferFile): Promise<void> {
        if (!this.prefetched.has(file)) {
            if (this.batchable(file)) await this.prefetchGroup(this.index);
            else if (this.missingBatchable(file)) await this.prefetchMissingGroup(this.index);
        }
        const ready = this.prefetched.get(file);
        if (ready) {
            this.prefetched.delete(file);
            this.window = ready;
            this.windowDone = true;
            return;
        }
        const count = file.partCount ?? 0;
        // A changed file is sent again from its first part; the parts the server holds are stale.
        const missing = this.missingMode && file.state !== "changed";
        const request = missing
            ? {
                  missing: true,
                  count: this.perCall,
                  ...(this.token ? { nextToken: this.token } : {}),
              }
            : { fromPart: this.nextPart, count: Math.min(this.perCall, count - this.nextPart + 1) };
        const response = await this.api.partUrls(
            this.sessionId,
            file.fileId!,
            request,
            this.signal
        );
        this.window = response.urls;
        if (missing) {
            if (response.partsPresent !== undefined && file.partSizeBytes) {
                file.partsDone = Math.max(file.partsDone, response.partsPresent);
                file.bytesDone = Math.max(
                    file.bytesDone,
                    Math.min(file.sizeBytes, response.partsPresent * file.partSizeBytes)
                );
            }
            this.token = response.nextToken;
            this.windowDone = !response.nextToken;
        } else {
            const last = response.urls.length
                ? response.urls[response.urls.length - 1].partNumber
                : this.nextPart - 1;
            this.nextPart =
                response.truncated && response.remainingPartNumbers?.length
                    ? response.remainingPartNumbers[0]
                    : last + 1;
            this.windowDone = this.nextPart > count || response.urls.length === 0;
        }
        if (this.window.length === 0 && !this.windowDone) this.windowDone = true;
    }
}
