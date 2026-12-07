/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { expect, type Browser, type Page, type Response } from "@playwright/test";
import { apiContext, escapeRegExp, gotoFresh } from "./fixtures";

/**
 * Helpers shared by the compliance specs (`compliance.spec.ts`, `compliance.lifecycle.spec.ts`).
 *
 * Nothing here names a seeded database, asset or schema. The lifecycle spec builds its own scratch
 * database, asset and schema from unique names (`scratchName`) and removes them again
 * (`removeScratch`), so it passes on a clean deployment and on a fork.
 */

export interface ApiResult {
    status: number;
    body: any;
}

export interface ApiCaller {
    get: (path: string) => Promise<ApiResult>;
    post: (path: string, data?: any) => Promise<ApiResult>;
    put: (path: string, data?: any) => Promise<ApiResult>;
    del: (path: string) => Promise<ApiResult>;
    /** A raw PUT to a presigned URL (no Authorization header). */
    putRaw: (url: string, data: Buffer) => Promise<number>;
}

/** Authenticated API calls for the page's signed-in user (Bearer ID token, as the app sends). */
export async function apiCaller(page: Page): Promise<ApiCaller | null> {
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
        del: async (path) => wrap(await page.request.delete(`${ctx.base}${path}`, { headers })),
        putRaw: async (url, data) => (await page.request.put(url, { data })).status(),
    };
}

/** The `message` envelope some routes wrap their answer in. */
export const unwrap = (body: any): any => body?.message ?? body;

/** The list a paged answer holds (`Items`, `items` or the bare array). */
export const itemsOf = (body: any): any[] => {
    const b = unwrap(body) ?? {};
    const items = b?.Items ?? b?.items ?? b;
    return Array.isArray(items) ? items : [];
};

/** A name that is unique to this run and recognisable as the specs' own (letters, digits, hyphens). */
export function scratchName(kind: string): string {
    const stamp = `${Date.now().toString(36)}${Math.floor(Math.random() * 1296).toString(36)}`;
    return `e2e-cmp-${kind}-${stamp}`;
}

/** A browser page signed in as the admin user, from the suite's saved storage state. */
export async function adminPage(browser: Browser): Promise<Page> {
    const context = await browser.newContext({ storageState: "e2e/.auth/admin.json" });
    return context.newPage();
}

/**
 * Collects API answers of 400 or more from the compliance routes while a case runs, so a case can
 * assert the page never made a failed call. `expected` lists the paths a case provokes on purpose.
 */
export function watchComplianceApi(page: Page, expected: RegExp[] = []): string[] {
    const failures: string[] = [];
    page.on("response", (response: Response) => {
        const url = new URL(response.url());
        if (!/\/compliance\//.test(url.pathname) || response.status() < 400) return;
        if (expected.some((re) => re.test(url.pathname))) return;
        failures.push(`${response.request().method()} ${url.pathname} -> ${response.status()}`);
    });
    return failures;
}

export interface Scratch {
    databaseId: string;
    assetId: string;
    assetName: string;
    schemaName: string;
}

export const SCHEMA_REGEX = "^zz-never-matches-[0-9]+$";

/** A vams-rules-v1 body whose single rule quarantines any asset whose name does not match. */
export function quarantineByNameBody(): Record<string, any> {
    return {
        schemaFormat: "vams-rules-v1",
        rules: {
            "asset-name-pattern": {
                ruleType: "assetAttributes",
                enforcement: "quarantine",
                checks: [
                    {
                        name: "name-matches",
                        description: "The asset name must match the e2e pattern",
                        field: "assetName",
                        matches: SCHEMA_REGEX,
                    },
                ],
            },
        },
    };
}

/**
 * Creates a scratch database on the first bucket the caller can see and one zero-byte-file asset
 * in it, through the API. Returns null with the reason when the role cannot (no bucket, no create
 * permission), so the spec can skip rather than fail.
 */
export async function createScratch(
    api: ApiCaller,
    names: { database: string; asset: string; schema: string }
): Promise<{ scratch: Scratch } | { skip: string }> {
    const buckets = itemsOf((await api.get("/buckets")).body);
    const bucket = buckets.find((b) => b?.bucketId);
    if (!bucket) return { skip: "The role sees no bucket to create a scratch database on" };

    const db = await api.post("/database", {
        databaseId: names.database,
        description: "Compliance e2e scratch database",
        defaultBucketId: bucket.bucketId,
    });
    if (db.status === 403) return { skip: "The role may not create databases" };
    expect(db.status, JSON.stringify(db.body)).toBe(200);

    const assetId = names.asset;
    const assetName = `e2e compliance ${names.asset.slice(-8)}`;
    const relativeKey = `${assetId}/e2e.txt`;
    const init = await api.post("/ingest-asset", {
        databaseId: names.database,
        assetId,
        assetName,
        description: "Compliance e2e scratch asset",
        isDistributable: true,
        files: [{ relativeKey, file_size: 0, num_parts: 0 }],
    });
    if (init.status !== 200) {
        await api.del(`/database/${names.database}`);
        if (init.status === 403) return { skip: "The role may not create assets" };
        throw new Error(`ingest initialize: ${init.status} ${JSON.stringify(init.body)}`);
    }
    const initBody = unwrap(init.body);
    const done = await api.post("/ingest-asset", {
        databaseId: names.database,
        assetId,
        assetName,
        description: "Compliance e2e scratch asset",
        isDistributable: true,
        uploadId: initBody.uploadId,
        files: (initBody.files ?? []).map((f: any) => ({
            key: f.relativeKey,
            uploadIdS3: f.uploadIdS3,
            parts: [],
        })),
    });
    expect(done.status, JSON.stringify(done.body)).toBe(200);

    // The completion can run in the background; wait for the asset record.
    await expect
        .poll(async () => (await api.get(`/database/${names.database}/assets/${assetId}`)).status, {
            timeout: 120_000,
            intervals: [1000, 2000, 5000],
        })
        .toBe(200);
    return {
        scratch: {
            databaseId: names.database,
            assetId,
            assetName,
            schemaName: names.schema,
        },
    };
}

/** Removes what `createScratch` and the lifecycle case made, tolerating what is already gone. */
export async function removeScratch(api: ApiCaller, scratch: Scratch): Promise<string[]> {
    const problems: string[] = [];
    const attempt = async (what: string, call: () => Promise<ApiResult>, ok: number[]) => {
        const res = await call();
        if (!ok.includes(res.status)) {
            problems.push(`${what}: ${res.status} ${JSON.stringify(res.body).slice(0, 200)}`);
        }
    };
    await attempt(
        "unbind",
        () => api.del(`/compliance/bind/${scratch.databaseId}`),
        [200, 204, 400, 404]
    );
    await attempt(
        "delete asset",
        () =>
            api.post(`/database/${scratch.databaseId}/assets/${scratch.assetId}/deleteAsset`, {
                confirmPermanentDelete: true,
                reason: "compliance e2e cleanup",
            }),
        [200, 400, 404]
    );
    await attempt(
        "delete database",
        () => api.del(`/database/${scratch.databaseId}`),
        [200, 204, 400, 404]
    );
    await attempt(
        "delete schema",
        () => api.del(`/compliance/schemas/${scratch.schemaName}`),
        [200, 204, 400, 404]
    );
    return problems;
}

/** The compliance state record of an asset (`complianceState` field), or null when none. */
export async function complianceStateOf(
    api: ApiCaller,
    databaseId: string,
    assetId: string
): Promise<string | null> {
    const res = await api.get(`/compliance/state/${databaseId}/${assetId}`);
    if (res.status !== 200) return null;
    return unwrap(res.body)?.complianceState ?? null;
}

/** Opens an asset page on its Compliance tab as a fresh document, as a bookmark does. */
export async function openAssetComplianceTab(
    page: Page,
    databaseId: string,
    assetId: string
): Promise<void> {
    await gotoFresh(page, `/#/databases/${databaseId}/assets/${assetId}?tab=compliance`);
    await expect(page.getByRole("heading", { name: "Compliance Status" })).toBeVisible({
        timeout: 60_000,
    });
}

/** The row of a table that holds `text`. */
export function rowWith(page: Page, text: string | RegExp) {
    return page
        .getByRole("row")
        .filter({ hasText: typeof text === "string" ? new RegExp(escapeRegExp(text)) : text });
}
