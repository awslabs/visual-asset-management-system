/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Scratch data for specs that must create what they test (Rule 2 allows an ad-hoc or opt-in spec to
 * mutate, never a core spec that touches shared data). Each test that asks for the `scratch` fixture
 * gets its own database with a unique name, creates assets, files, schemas and workflows inside it
 * through the API, and the fixture removes all of it afterwards, so no test depends on, or leaves
 * behind, anything in the environment.
 *
 * Every call goes through the signed-in user's own token (`apiContext`), so the API makes every
 * allow-or-deny decision. A role that may not create a database makes `scratch` skip the test with
 * that reason; a spec never grants itself access.
 *
 * No hostname, account id or credential is read or written here.
 */

import { test as base, expect, type Page } from "@playwright/test";
import { apiContext } from "./fixtures";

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

async function removeScratchDatabase(api: Api, databaseId: string): Promise<string[]> {
    const left: string[] = [];
    const assets = itemsOf((await api.get(`/database/${databaseId}/assets`)).body);
    for (const asset of assets) {
        const res = await api.del(`/database/${databaseId}/assets/${asset.assetId}/deleteAsset`, {
            confirmPermanentDelete: true,
            reason: "e2e cleanup",
        });
        if (res.status >= 400) left.push(`asset ${asset.assetId}: ${res.status}`);
    }
    const res = await api.del(`/database/${databaseId}`);
    if (res.status >= 400) left.push(`database ${databaseId}: ${res.status}`);
    return left;
}

/** A test with the `scratch` fixture: a private database that exists only for the test. */
export const test = base.extend<{ scratch: Scratch }>({
    scratch: async ({ page }, use, testInfo) => {
        const api = await apiOf(page);
        test.skip(!api, "No API context for the signed-in user");
        const buckets = await api!.get("/buckets");
        test.skip(
            buckets.status >= 400,
            "This role may not list buckets, so it cannot create data"
        );
        const bucket = itemsOf(buckets.body).find(
            (b) => b?.bucketId && b?.bucketStatus !== "disconnected"
        );
        test.skip(!bucket, "No connected bucket to create a scratch database on");

        const databaseId = `e2e-${uniqueSuffix()}`;
        const created = await api!.post("/database", {
            databaseId,
            description: "Playwright scratch database, removed after the test",
            defaultBucketId: bucket.bucketId,
        });
        test.skip(
            created.status === 403,
            "This role may not create databases, so it cannot create scratch data"
        );
        expectOk("create scratch database", created);

        const cleanups: { label: string; run: () => Promise<unknown> }[] = [];
        const scratch: Scratch = {
            api: api!,
            databaseId,
            onCleanup: (label, run) => cleanups.push({ label, run }),
            uploadFile: (assetId, file) => uploadSmallFile(api!, page, databaseId, assetId, file),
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
                console.warn(`scratch cleanup left: ${left.join("; ")}`);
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
