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
    del: (path: string, data?: any) => Promise<ApiResult>;
    /** A raw PUT to a presigned URL (no Authorization header). */
    putRaw: (url: string, data: Buffer) => Promise<{ status: number; etag: string }>;
}

/** Authenticated API calls for the page's signed-in user (Bearer ID token, as the app sends). */
export async function apiCaller(page: Page): Promise<ApiCaller | null> {
    if (!(await apiContext(page))) return null;
    // The token and base are read again on every call: the app refreshes the ID token in place and
    // a long case outlives the first one.
    const current = async () => {
        const ctx = await apiContext(page);
        if (!ctx) throw new Error("API context lost");
        return { base: ctx.base, headers: { Authorization: `Bearer ${ctx.token}` } };
    };
    const wrap = async (r: any): Promise<ApiResult> => ({
        status: r.status(),
        body: await r.json().catch(() => null),
    });
    return {
        get: async (path) => {
            const c = await current();
            return wrap(await page.request.get(`${c.base}${path}`, { headers: c.headers }));
        },
        post: async (path, data) => {
            const c = await current();
            return wrap(
                await page.request.post(`${c.base}${path}`, {
                    headers: c.headers,
                    data: data ?? {},
                })
            );
        },
        put: async (path, data) => {
            const c = await current();
            return wrap(
                await page.request.put(`${c.base}${path}`, {
                    headers: c.headers,
                    data: data ?? {},
                })
            );
        },
        del: async (path, data) => {
            const c = await current();
            return wrap(
                await page.request.delete(`${c.base}${path}`, {
                    headers: c.headers,
                    ...(data === undefined ? {} : { data }),
                })
            );
        },
        putRaw: async (url, data) => {
            const res = await page.request.put(url, { data });
            return { status: res.status(), etag: res.headers()["etag"] ?? "" };
        },
    };
}

/** The `message` envelope some routes wrap their answer in. */
export const unwrap = (body: any): any =>
    body?.message && typeof body.message === "object" ? body.message : body;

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
    /** Further assets a case made in the scratch database (`createScratchAsset`), each bound to
     * the schema on its own; `removeScratch` unbinds and deletes them. */
    extraAssetIds?: string[];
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
 * Creates a scratch database on the first bucket the caller can see and one one-byte-file asset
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
    const made: Scratch = {
        databaseId: names.database,
        assetId,
        assetName,
        schemaName: names.schema,
    };
    try {
        if (!(await createScratchAsset(api, names.database, assetId, assetName))) {
            await removeScratch(api, made);
            return { skip: "The role may not create assets" };
        }
    } catch (error) {
        // Nothing is left behind when the scratch data could not be completed.
        await removeScratch(api, made);
        throw error;
    }
    return { scratch: made };
}

/**
 * Creates one one-byte-file asset in a database through the API and waits for its record. Returns
 * false when the role may not create assets.
 */
export async function createScratchAsset(
    api: ApiCaller,
    databaseId: string,
    assetId: string,
    assetName: string
): Promise<boolean> {
    const relativeKey = `${assetId}/e2e.txt`;
    const init = await api.post("/ingest-asset", {
        databaseId,
        assetId,
        assetName,
        description: "Compliance e2e scratch asset",
        isDistributable: true,
        files: [{ relativeKey, file_size: 1, num_parts: 1 }],
    });
    if (init.status === 403) return false;
    expect(init.status, JSON.stringify(init.body)).toBe(200);
    const initBody = unwrap(init.body);
    // One byte, one part: the ingest completion refuses a file with no part.
    const completed: any[] = [];
    for (const f of initBody.files ?? []) {
        const part = (f.partUploadUrls ?? [])[0];
        expect(part?.UploadUrl, "a presigned part URL").toBeTruthy();
        const put = await api.putRaw(part.UploadUrl, Buffer.from("e"));
        expect(put.status).toBe(200);
        completed.push({
            relativeKey: f.relativeKey,
            uploadIdS3: f.uploadIdS3,
            parts: [{ PartNumber: part.PartNumber, ETag: put.etag }],
        });
    }
    const done = await api.post("/ingest-asset", {
        databaseId,
        assetId,
        assetName,
        description: "Compliance e2e scratch asset",
        isDistributable: true,
        uploadId: initBody.uploadId,
        files: completed,
    });
    expect(done.status, JSON.stringify(done.body)).toBe(200);

    // The completion can run in the background; wait for the asset record.
    await expect
        .poll(async () => (await api.get(`/database/${databaseId}/assets/${assetId}`)).status, {
            timeout: 120_000,
            intervals: [1000, 2000, 5000],
        })
        .toBe(200);
    return true;
}

/** Removes what `createScratch` and the lifecycle case made, tolerating what is already gone. */
export async function removeScratch(api: ApiCaller, scratch: Scratch): Promise<string[]> {
    const problems: string[] = [];
    // Each delete is retried while the API answers 409 or 400 (a binding change is still applied in
    // the background), then the record is read back: what is left is reported, never hidden.
    const until = async (
        what: string,
        call: () => Promise<ApiResult>,
        done: number[],
        gone?: RegExp
    ) => {
        let last: ApiResult = { status: 0, body: null };
        for (let i = 0; i < 20; i++) {
            try {
                last = await call();
            } catch (error) {
                // A call that throws is a leftover to report; the next steps still run.
                problems.push(`${what}: ${String(error).slice(0, 200)}`);
                return;
            }
            if (done.includes(last.status)) return;
            // An answer saying the record does not exist means there is nothing left to delete.
            if (gone && last.status === 400 && gone.test(JSON.stringify(last.body ?? ""))) return;
            if (![400, 409, 429].includes(last.status)) break;
            await new Promise((r) => setTimeout(r, 3000));
        }
        problems.push(`${what}: ${last.status} ${JSON.stringify(last.body).slice(0, 200)}`);
    };
    // Unbinding a database that has no binding answers 404 or 400; both mean nothing is bound.
    const unbind = await api
        .del(`/compliance/bind/${scratch.databaseId}`)
        .catch((error) => ({ status: 0, body: String(error) }));
    if (![200, 202, 204, 400, 404].includes(unbind.status)) {
        problems.push(`unbind: ${unbind.status} ${JSON.stringify(unbind.body).slice(0, 200)}`);
    }
    for (const assetId of scratch.extraAssetIds ?? []) {
        const unbindAsset = await api
            .del(`/compliance/bind/${scratch.databaseId}/${assetId}`)
            .catch((error) => ({ status: 0, body: String(error) }));
        if (![200, 202, 204, 400, 404].includes(unbindAsset.status)) {
            const detail = JSON.stringify(unbindAsset.body).slice(0, 200);
            problems.push(`unbind ${assetId}: ${unbindAsset.status} ${detail}`);
        }
        await until(
            `delete asset ${assetId}`,
            () =>
                api.del(`/database/${scratch.databaseId}/assets/${assetId}/deleteAsset`, {
                    confirmPermanentDelete: true,
                    reason: "compliance e2e cleanup",
                }),
            [200, 404]
        );
    }
    await until(
        "delete asset",
        () =>
            api.del(`/database/${scratch.databaseId}/assets/${scratch.assetId}/deleteAsset`, {
                confirmPermanentDelete: true,
                reason: "compliance e2e cleanup",
            }),
        [200, 404]
    );
    await until(
        "delete database",
        () => api.del(`/database/${scratch.databaseId}`),
        [200, 204, 404]
    );
    await until(
        "delete schema",
        () => api.del(`/compliance/schemas/${scratch.schemaName}`),
        [200, 204, 404],
        // A schema the first case never created, or one already deleted, answers 400 "Schema not
        // found"; the read-back below still reports a schema that is left.
        /Schema not found/i
    );
    for (const [what, path] of [
        ["database", `/database/${scratch.databaseId}`],
        ["schema", `/compliance/schemas/${scratch.schemaName}`],
    ]) {
        const left = await api.get(path).catch(() => ({ status: 200, body: null }));
        if (left.status === 200) problems.push(`${what} still readable after cleanup`);
    }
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
