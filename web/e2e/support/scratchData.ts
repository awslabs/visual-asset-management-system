/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Scratch data for specs that must create what they test. Each test that asks for the `scratch` fixture
 * gets its own database with a unique name (`e2e-scr-<token>`, the token starts with the creation time),
 * creates assets, files, schemas and workflows inside it through the API, and the fixture removes all
 * of it afterwards, so no test depends on, or leaves behind, anything in the environment.
 *
 * Two users. The data is always created and removed through the default signed-in user
 * (`E2E_USERNAME` / `E2E_PASSWORD`, the suite's saved admin login): that user must be allowed to list
 * buckets and create databases, and the fixture skips with that reason when it is not. A limited role
 * is a second user, `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` (the `limited` fixture, its own
 * browser context): it only opens pages and makes the calls the role-gating cases expect the API to
 * refuse. Without those variables the role-gating cases skip with `LIMITED_ROLE_SKIP`.
 *
 * Every call carries the user's own token, so the API makes every allow-or-deny decision. Cleanup
 * reads the database back after deleting it, and anything still there fails the test (a step that
 * fails is recorded and the next still runs). A run that is killed cannot clean up: its databases are
 * found by their `e2e-scr-` name and scratch description together and removed by `scratch.sweep.spec.ts`
 * (`E2E_SWEEP_SCRATCH=1`); no other database is ever selected.
 *
 * No hostname, account id or credential is read or written here.
 */

import { test as base, expect, type Page } from "@playwright/test";
import { allowedApiRoutes, apiContext, signInAs, type AllowedApiRoute } from "./fixtures";

export interface ApiResult {
    status: number;
    body: any;
}

export interface Api {
    get: (path: string) => Promise<ApiResult>;
    post: (path: string, data?: unknown) => Promise<ApiResult>;
    put: (path: string, data?: unknown) => Promise<ApiResult>;
    del: (path: string, data?: unknown) => Promise<ApiResult>;
}

/** The API calls of the signed-in user, with the token the app itself holds. Null when none. */
export async function apiOf(page: Page): Promise<Api | null> {
    const ctx = await apiContext(page);
    if (!ctx) return null;
    const headers = { Authorization: `Bearer ${ctx.token}` };
    const wrap = async (r: any): Promise<ApiResult> => ({
        status: r.status(),
        body: await r.json().catch(() => null),
    });
    return {
        get: async (path) => wrap(await page.request.get(`${ctx.base}${path}`, { headers })),
        post: async (path, data) =>
            wrap(await page.request.post(`${ctx.base}${path}`, { headers, data: data ?? {} })),
        put: async (path, data) =>
            wrap(await page.request.put(`${ctx.base}${path}`, { headers, data: data ?? {} })),
        del: async (path, data) =>
            wrap(
                await page.request.delete(`${ctx.base}${path}`, {
                    headers,
                    ...(data === undefined ? {} : { data }),
                })
            ),
    };
}

/** The API origin and path the app calls, for `watchFailedApiCalls`. Null when it is not known. */
export async function apiBaseOf(page: Page): Promise<string | null> {
    return (await apiContext(page))?.base ?? null;
}

/** The list a response carries, whichever of the API's list envelopes it uses. */
export function itemsOf(body: any): any[] {
    const b = body?.message ?? body ?? {};
    const items = b?.Items ?? b?.items ?? b;
    return Array.isArray(items) ? items : [];
}

/** A short lowercase token for names that must be unique per run. */
export function uniqueSuffix(): string {
    return `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
}

export interface ScratchFile {
    key: string;
    content: string;
}

export interface Scratch {
    api: Api;
    databaseId: string;
    /** Creates an asset in the scratch database and returns its id. */
    createAsset: (
        name: string,
        options?: { files?: ScratchFile[]; isDistributable?: boolean }
    ) => Promise<string>;
    /**
     * Creates an asset and puts its files there through an upload session (the path the web queue and
     * the CLI use), so the stored version of each file is the one the session finalised. Needs a
     * deployment with upload sessions; the spec checks `UPLOADSESSIONS` first.
     */
    createAssetViaSession: (name: string, options: { files: ScratchFile[] }) => Promise<string>;
    /** Uploads (or re-uploads, which makes a new file version) one small text file. */
    uploadFile: (assetId: string, file: ScratchFile) => Promise<void>;
    /** Registers a cleanup that runs, in reverse order, before the database is removed. */
    onCleanup: (label: string, run: () => Promise<unknown>) => void;
}

/** Throws with the response when a call did not succeed, so a setup failure names its step. */
export function expectOk(step: string, res: ApiResult): void {
    if (res.status >= 400) {
        throw new Error(`${step} failed: ${res.status} ${JSON.stringify(res.body).slice(0, 300)}`);
    }
}

async function uploadSmallFile(
    api: Api,
    page: Page,
    databaseId: string,
    assetId: string,
    file: ScratchFile
): Promise<void> {
    const bytes = Buffer.from(file.content, "utf8");
    const init = await api.post("/uploads", {
        assetId,
        databaseId,
        uploadType: "assetFile",
        files: [{ relativeKey: file.key, file_size: bytes.length }],
    });
    expectOk("initialize upload", init);
    const initBody = init.body?.message?.uploadId ? init.body.message : init.body;
    const entry = (initBody.files ?? [])[0];
    const parts: { PartNumber: number; ETag: string }[] = [];
    for (const part of entry.partUploadUrls ?? []) {
        const res = await page.request.put(part.UploadUrl, { data: bytes });
        if (!res.ok()) throw new Error(`part upload failed: ${res.status()}`);
        parts.push({
            PartNumber: part.PartNumber,
            ETag: (res.headers()["etag"] ?? "").replace(/"/g, ""),
        });
    }
    const done = await api.post(`/uploads/${initBody.uploadId}/complete`, {
        assetId,
        databaseId,
        uploadType: "assetFile",
        files: [{ relativeKey: file.key, uploadIdS3: entry.uploadIdS3, parts }],
    });
    expectOk("complete upload", done);
}

/**
 * Puts small text files into an existing asset through one upload session: create the session, register
 * the files (keys start with "/"), sign and PUT each file's part, complete the files and the session,
 * then wait until the session has finished moving the files into the asset.
 */
async function uploadViaSession(
    api: Api,
    page: Page,
    databaseId: string,
    assetId: string,
    files: ScratchFile[]
): Promise<void> {
    const created = await api.post("/uploads/sessions", {
        databaseId,
        assetId,
        completionMode: "autoMove",
        clientRequestId: `e2e-${uniqueSuffix()}`,
    });
    expectOk("create upload session", created);
    const session = created.body?.message?.sessionId ? created.body.message : created.body;
    const sessionId: string = session.sessionId;
    const base = `/uploads/sessions/${encodeURIComponent(sessionId)}`;

    const keyed = files.map((file) => ({
        ...file,
        relativeKey: file.key.startsWith("/") ? file.key : `/${file.key}`,
        bytes: Buffer.from(file.content, "utf8"),
    }));
    const registered = await api.post(`${base}/files`, {
        files: keyed.map((file) => ({
            relativeKey: file.relativeKey,
            sizeBytes: file.bytes.length,
        })),
    });
    expectOk("register session files", registered);
    const results = (registered.body?.message ?? registered.body)?.files ?? [];

    const fileIds: string[] = [];
    for (const file of keyed) {
        const entry = results.find((r: any) => r.relativeKey === file.relativeKey);
        if (!entry?.fileId || !["registered", "exists"].includes(entry.status)) {
            throw new Error(`register ${file.relativeKey} failed: ${JSON.stringify(entry)}`);
        }
        fileIds.push(entry.fileId);
        const partCount: number = entry.partCount ?? 1;
        const partSize: number = entry.partSizeBytes ?? file.bytes.length;
        const signed = await api.post(
            `${base}/files/${encodeURIComponent(entry.fileId)}/parts/urls`,
            { partNumbers: Array.from({ length: partCount }, (_v, i) => i + 1) }
        );
        expectOk("sign session parts", signed);
        const urls = (signed.body?.message ?? signed.body)?.urls ?? [];
        for (const part of urls) {
            const start = (part.partNumber - 1) * partSize;
            const res = await page.request.put(part.url, {
                data: file.bytes.subarray(start, start + (part.contentLength ?? partSize)),
            });
            if (!res.ok()) throw new Error(`session part upload failed: ${res.status()}`);
        }
    }
    expectOk("complete session files", await api.post(`${base}/files/complete`, { fileIds }));
    expectOk("complete upload session", await api.post(`${base}/complete`, { skipFailed: false }));

    // The finaliser moves the files into the asset; wait for it to end.
    const deadline = Date.now() + 120_000;
    for (;;) {
        const view = await api.get(base);
        const status = (view.body?.message ?? view.body)?.status;
        if (status === "COMPLETED") return;
        if (["COMPLETED_WITH_ERRORS", "FAILED", "CANCELLED", "EXPIRED"].includes(status)) {
            throw new Error(`upload session ended ${status}`);
        }
        if (Date.now() > deadline) throw new Error(`upload session still ${status} after 120 s`);
        await new Promise((resolve) => setTimeout(resolve, 2000));
    }
}

/**
 * Removes a scratch database and everything in it, archived assets included, then reads it back:
 * whatever is still there is returned, never hidden. A step that throws or is refused is recorded and
 * the next step still runs. Deleting is retried for a while because the API answers 400 or 409 until
 * the assets' deletion has been applied.
 */
export async function removeScratchDatabase(api: Api, databaseId: string): Promise<string[]> {
    const left: string[] = [];
    const record = (what: string, e: unknown) => left.push(`${what}: ${String(e).slice(0, 200)}`);
    try {
        // showArchived lists the archived assets too: a spec that archives its asset would
        // otherwise leave it behind, and the database delete checks only live assets.
        const assets = itemsOf(
            (await api.get(`/database/${databaseId}/assets?showArchived=true`)).body
        );
        const seen = new Set<string>();
        for (const asset of assets) {
            if (!asset?.assetId || seen.has(asset.assetId)) continue;
            seen.add(asset.assetId);
            try {
                const res = await api.del(
                    `/database/${databaseId}/assets/${asset.assetId}/deleteAsset`,
                    { confirmPermanentDelete: true, reason: "e2e cleanup" }
                );
                if (res.status >= 400 && res.status !== 404) {
                    record(`asset ${asset.assetId}`, res.status);
                }
            } catch (e) {
                record(`asset ${asset.assetId}`, e);
            }
        }
    } catch (e) {
        record("list assets", e);
    }
    let last = 0;
    for (let i = 0; i < 15; i++) {
        try {
            last = (await api.del(`/database/${databaseId}`)).status;
        } catch (e) {
            record("delete database", e);
            break;
        }
        if (last < 400 || last === 404) break;
        if (![400, 409, 429].includes(last)) break;
        await new Promise((r) => setTimeout(r, 2000));
    }
    try {
        const after = await api.get(`/database/${databaseId}`);
        if (after.status < 400) {
            record(`database ${databaseId} still exists`, `delete answered ${last}`);
        }
    } catch (e) {
        record("read back database", e);
    }
    return left;
}

/** The name prefix and description only the `scratch` fixture writes; the sweep needs both. */
export const SCRATCH_DB_PREFIX = "e2e-scr-";
export const SCRATCH_DB_DESCRIPTION = "Playwright scratch database, removed after the test";
/** Scratch database names hold their creation time; none can predate this (2025-01-01T00:00:00Z). */
const SCRATCH_EPOCH_MS = Date.UTC(2025, 0, 1);

/** A new scratch database id: the prefix, the creation time in base 36 (8 chars), 4 random chars. */
export function scratchDatabaseId(now = Date.now()): string {
    const random = Math.random().toString(36).slice(2, 6).padEnd(4, "0");
    return `${SCRATCH_DB_PREFIX}${now.toString(36)}${random}`;
}

/**
 * Whether the sweep may remove `db`: only a database the `scratch` fixture made (its exact name shape
 * AND its exact description), whose name says it was created more than `olderThanMs` before `now` and
 * not before 2025 or in the future. Any other database, however its name starts, is never selected.
 */
export function isSweepableScratchDatabase(
    db: { databaseId?: unknown; description?: unknown },
    now: number,
    olderThanMs: number
): boolean {
    const m = /^e2e-scr-([0-9a-z]{8})[0-9a-z]{4}$/.exec(String(db?.databaseId ?? ""));
    if (!m || db?.description !== SCRATCH_DB_DESCRIPTION) return false;
    const created = parseInt(m[1], 36);
    return (
        Number.isFinite(created) &&
        created >= SCRATCH_EPOCH_MS &&
        created <= now &&
        now - created > olderThanMs
    );
}

/**
 * Removes scratch databases an interrupted run left behind (see `isSweepableScratchDatabase`) and
 * returns what could not be removed. With `dryRun` it removes nothing and returns the ids it would
 * remove. Opt-in through `scratch.sweep.spec.ts` (`E2E_SWEEP_SCRATCH=1`).
 */
export async function sweepScratchDatabases(
    api: Api,
    olderThanMs: number,
    options: { dryRun?: boolean } = {}
): Promise<string[]> {
    const now = Date.now();
    const selected = itemsOf((await api.get("/database")).body).filter((db) =>
        isSweepableScratchDatabase(db, now, olderThanMs)
    );
    if (options.dryRun) return selected.map((db) => String(db.databaseId));
    const left: string[] = [];
    for (const db of selected) left.push(...(await removeScratchDatabase(api, db.databaseId)));
    return left;
}

/** The second user of the role-gating cases: a page and API signed in as the limited role. */
export interface LimitedRole {
    page: Page;
    api: Api;
    /** The API routes the role may call, from `GET /auth/routes/api/allowed` (what the app reads). */
    routes: AllowedApiRoute[];
}

/** The limited role's credentials from `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD`, or null. */
export function readonlyCredentials(): { username: string; password: string } | null {
    const username = process.env.E2E_READONLY_USERNAME;
    const password = process.env.E2E_READONLY_PASSWORD;
    return username && password ? { username, password } : null;
}

/** Why a role-gating case skips without the limited role's variables. */
export const LIMITED_ROLE_SKIP =
    "Set E2E_READONLY_USERNAME and E2E_READONLY_PASSWORD (a user of a limited role) to run the role-gating cases";

/** A test with the `scratch` fixture: a private database that exists only for the test. */
export const test = base.extend<{ scratch: Scratch; limited: LimitedRole | null }>({
    /**
     * The limited role's own browser context, signed in from the environment, or null without it.
     * Scratch data is always created through the admin context (`page`, `scratch`); this context only
     * opens pages and makes the calls the role may or may not be allowed to make.
     */
    limited: async ({ browser, baseURL }, use) => {
        const creds = readonlyCredentials();
        if (!creds) {
            await use(null);
            return;
        }
        const context = await browser.newContext({
            baseURL,
            storageState: { cookies: [], origins: [] },
        });
        try {
            const page = await context.newPage();
            await signInAs(page, creds.username, creds.password);
            const api = await apiOf(page);
            const routes = await allowedApiRoutes(page);
            if (!api || !routes)
                throw new Error("the limited role's API context could not be read");
            await use({ page, api, routes });
        } finally {
            await context.close();
        }
    },

    scratch: async ({ page }, use, testInfo) => {
        const api = await apiOf(page);
        test.skip(!api, "No API context for the signed-in user");
        const buckets = await api!.get("/buckets");
        test.skip(
            buckets.status >= 400,
            `The signed-in user may not list buckets, so it cannot create scratch data: set E2E_USERNAME to an admin; a limited role goes in E2E_READONLY_USERNAME`
        );
        const bucket = itemsOf(buckets.body).find(
            (b) => b?.bucketId && b?.bucketStatus !== "disconnected"
        );
        test.skip(!bucket, "No connected bucket to create a scratch database on");

        const databaseId = scratchDatabaseId();
        const created = await api!.post("/database", {
            databaseId,
            description: SCRATCH_DB_DESCRIPTION,
            defaultBucketId: bucket.bucketId,
        });
        test.skip(
            created.status === 403,
            `The signed-in user may not create databases: set E2E_USERNAME to an admin; a limited role goes in E2E_READONLY_USERNAME`
        );
        expectOk("create scratch database", created);

        const cleanups: { label: string; run: () => Promise<unknown> }[] = [];
        const scratch: Scratch = {
            api: api!,
            databaseId,
            onCleanup: (label, run) => cleanups.push({ label, run }),
            uploadFile: (assetId, file) => uploadSmallFile(api!, page, databaseId, assetId, file),
            createAssetViaSession: async (name, options) => {
                const res = await api!.post("/assets", {
                    databaseId,
                    assetId: name,
                    assetName: name,
                    description: "Playwright scratch asset",
                    isDistributable: true,
                });
                expectOk(`create asset ${name}`, res);
                const assetId = res.body?.assetId ?? res.body?.message?.assetId ?? name;
                await uploadViaSession(api!, page, databaseId, assetId, options.files);
                return assetId;
            },
            createAsset: async (name, options = {}) => {
                const res = await api!.post("/assets", {
                    databaseId,
                    assetId: name,
                    assetName: name,
                    description: "Playwright scratch asset",
                    isDistributable: options.isDistributable ?? true,
                });
                expectOk(`create asset ${name}`, res);
                const assetId = res.body?.assetId ?? res.body?.message?.assetId ?? name;
                for (const file of options.files ?? []) {
                    await uploadSmallFile(api!, page, databaseId, assetId, file);
                }
                return assetId;
            },
        };

        try {
            await use(scratch);
        } finally {
            const left: string[] = [];
            for (const c of cleanups.reverse()) {
                try {
                    await c.run();
                } catch (e: any) {
                    left.push(`${c.label}: ${e?.message ?? e}`);
                }
            }
            left.push(...(await removeScratchDatabase(api!, databaseId).catch((e) => [`${e}`])));
            if (left.length) {
                testInfo.annotations.push({
                    type: "cleanup-incomplete",
                    description: left.join("; "),
                });
                // A leftover fails the run: the data sits on a shared deployment and the next run
                // would not know it. `scratch.sweep.spec.ts` removes strays of an interrupted run.
                // eslint-disable-next-line no-unsafe-finally
                throw new Error(`scratch cleanup left data (${databaseId}): ${left.join("; ")}`);
            }
        }
    },
});

export { expect };

/**
 * Collects the app's own API responses with status 400 or above for the test, so a spec can fail on a
 * call the app made that the user never saw. `apiBase` is the API origin and path from `apiContext`;
 * pass `allow` for lines a case provokes on purpose ("403 GET /database/x").
 */
export function watchFailedApiCalls(page: Page, apiBase: string, allow: RegExp[] = []): string[] {
    const failed: string[] = [];
    page.on("response", (res) => {
        if (res.status() < 400 || !res.url().startsWith(apiBase)) return;
        const line = `${res.status()} ${res.request().method()} ${
            res.url().slice(apiBase.length).split("?")[0]
        }`;
        if (!allow.some((re) => re.test(line))) failed.push(line);
    });
    return failed;
}
