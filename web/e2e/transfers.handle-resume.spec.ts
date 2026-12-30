/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Resuming uploads after a reload from saved file-system handles (#2932, part of #1528), and the transfer
 * database's upgrade (S8-D1).
 *
 * A headless run cannot drive the browser's folder picker, so each case stands in for it from the page: an
 * init script replaces `window.showDirectoryPicker` with a function that returns a directory handle from the
 * browser's origin private file system (`navigator.storage.getDirectory()`). That handle is a real
 * FileSystemDirectoryHandle, so the app stores it in IndexedDB and reopens it after a reload exactly as it
 * does a picked folder; origin private handles are always readable, so no permission prompt appears and the
 * "Allow access and continue" click is what resumes the upload. The app itself carries no test hook: the
 * stub lives only in this spec, and the production bundle has nothing to guard.
 *
 * Needs Chromium (the File System Access API) and a deployment with upload sessions (`UPLOADSESSIONS`); every
 * case skips with that reason otherwise. Each case creates its own scratch database and asset through the
 * wizard from files it writes into the origin private file system itself (no file from outside the repo) and
 * removes them afterwards. Opt-in variables: none.
 *
 * What it proves: the page, the stored handle and the queue. It does not prove the browser's own permission
 * prompt for a folder on disk, which an origin private handle never shows.
 */

import type { Browser, BrowserContext, Page, Route } from "@playwright/test";
import { gotoFresh, readFeaturesEnabled } from "./support/fixtures";
import { expect, itemsOf, test, uniqueSuffix } from "./support/scratchData";

const PART_PUT = /[?&]partNumber=\d+/;
const ADMIN_STATE = "e2e/.auth/admin.json";

test.beforeEach(async ({ page, browserName }) => {
    test.skip(browserName !== "chromium", "The File System Access API is Chromium only");
    await gotoFresh(page, "/#/");
    const features = (await readFeaturesEnabled(page)) ?? [];
    test.skip(!features.includes("UPLOADSESSIONS"), "This deployment has no upload sessions");
});

/** Makes the page's folder picker return the origin private folder `name`, in every document it loads. */
async function standInForFolderPicker(page: Page, name: string): Promise<void> {
    await page.addInitScript((folder: string) => {
        (window as any).showDirectoryPicker = async () => {
            const root = await navigator.storage.getDirectory();
            return root.getDirectoryHandle(folder);
        };
    }, name);
}

/** Writes `count` small files into the origin private folder `name`, replacing it. */
async function seedFolder(page: Page, name: string, count: number): Promise<void> {
    await page.evaluate(
        async ({ folder, total }) => {
            const root = await navigator.storage.getDirectory();
            await root.removeEntry(folder, { recursive: true }).catch(() => undefined);
            const dir = await root.getDirectoryHandle(folder, { create: true });
            for (let i = 0; i < total; i++) {
                const file = await dir.getFileHandle(`part-${String(i).padStart(4, "0")}.bin`, {
                    create: true,
                });
                const writable = await (file as any).createWritable();
                await writable.write(`content of part ${i}`);
                await writable.close();
            }
        },
        { folder: name, total: count }
    );
}

async function removeFolder(page: Page, name: string): Promise<void> {
    await page
        .evaluate(async (folder) => {
            const root = await navigator.storage.getDirectory();
            await root.removeEntry(folder, { recursive: true }).catch(() => undefined);
        }, name)
        .catch(() => undefined);
}

/** Walks the Create Asset wizard, adds the folder with Add folder and submits. */
async function submitWizardWithFolder(
    page: Page,
    databaseId: string,
    assetName: string,
    count: number
): Promise<void> {
    await gotoFresh(page, `/#/upload/${databaseId}`);
    await expect(page.getByRole("heading", { level: 1, name: /Create and Upload/ })).toBeVisible({
        timeout: 60_000,
    });
    await page.getByTestId("assetid-input").locator("input").fill(assetName);
    await page
        .getByTestId("asset-description-textarea")
        .locator("textarea")
        .fill("Playwright handle resume asset");
    const next = page.getByRole("button", { name: "Next", exact: true });
    for (const marker of [
        page.getByRole("button", { name: "Add Row" }),
        page.getByText("Related Assets", { exact: true }),
    ]) {
        await expect(async () => {
            if (!(await marker.isVisible())) await next.click();
            await expect(marker).toBeVisible({ timeout: 5_000 });
        }).toPass({ timeout: 45_000 });
    }
    await expect(next).toBeEnabled({ timeout: 30_000 });
    await next.click();
    await page.getByRole("button", { name: "Add folder" }).click();
    await expect(page.getByText(new RegExp(`Total Files to Upload: ${count}`))).toBeVisible({
        timeout: 60_000,
    });
    await next.click();
    await page.getByRole("button", { name: "Create and Upload Asset" }).click();
}

const transfersButton = (page: Page) => page.getByRole("button", { name: /^Transfers/ });
const panel = (page: Page) => page.getByTestId("transfer-panel");
const row = (page: Page, state?: string) =>
    panel(page).locator(
        `[data-testid="transfer-row"]${state ? `[data-transfer-state="${state}"]` : ""}`
    );

async function openPanel(page: Page): Promise<void> {
    if (!(await panel(page).isVisible())) await transfersButton(page).click();
    await expect(panel(page)).toBeVisible();
}

/**
 * The asset's file keys, following NextToken. Folder markers (the asset's root `/` is written when the
 * asset is created) are not files and are left out.
 */
async function assetKeys(api: any, databaseId: string, assetName: string): Promise<string[]> {
    const assets = itemsOf((await api.get(`/database/${databaseId}/assets`)).body);
    const asset = assets.find((a: any) => a.assetName === assetName);
    if (!asset) return [];
    const keys: string[] = [];
    let token: string | undefined;
    do {
        const query = `basic=true${token ? `&startingToken=${encodeURIComponent(token)}` : ""}`;
        const res = await api.get(
            `/database/${databaseId}/assets/${asset.assetId}/listFiles?${query}`
        );
        for (const file of itemsOf(res.body)) {
            const key = String(file.relativePath ?? "");
            if (file.isFolder || key === "" || key.endsWith("/")) continue;
            keys.push(key);
        }
        const body = res.body?.message ?? res.body ?? {};
        token = body?.NextToken ?? undefined;
    } while (token);
    return keys;
}

/** Starts the folder upload, lets `allowed` part PUTs through, hangs the rest and reloads mid-upload. */
async function uploadThenReload(
    page: Page,
    databaseId: string,
    assetName: string,
    folder: string,
    count: number,
    allowed: number,
    beforeReload?: () => Promise<void>
): Promise<void> {
    await standInForFolderPicker(page, folder);
    let budget = allowed;
    let sent = 0;
    await page.route(PART_PUT, async (route: Route) => {
        if (route.request().method() !== "PUT") return route.fallback();
        if (budget-- > 0) {
            sent += 1;
            return route.continue();
        }
        await new Promise(() => undefined);
    });
    await submitWizardWithFolder(page, databaseId, assetName, count);
    await expect
        .poll(() => sent, { timeout: 120_000 })
        .toBeGreaterThanOrEqual(Math.min(allowed, 5));
    // The queue stores its transitions every 1.5 s; the handle record is written at hand-over.
    await page.waitForTimeout(3_000);
    await page.unroute(PART_PUT);
    if (beforeReload) await beforeReload();
    await page.reload();
}

test.describe("Resume from saved folder handles", () => {
    test("a reload in the middle of a 200-file folder continues on its own and finishes", async ({
        page,
        scratch,
    }) => {
        // Origin private handles stay readable after a reload, so the queue continues without a click
        // (the same path as a folder the user let this site keep access to). The prompt path, where the
        // browser asks first, is covered by transfers.reload.lookandfeel.spec.ts on the harness.
        test.setTimeout(600_000);
        const folder = `e2e-hr-${uniqueSuffix()}`;
        const name = `e2e-hr-${uniqueSuffix()}`;
        await seedFolder(page, folder, 200);
        try {
            await uploadThenReload(page, scratch.databaseId, name, folder, 200, 40);
            await openPanel(page);
            // No click and no file input: the upload leaves Needs files by itself.
            await expect(row(page)).toHaveCount(1, { timeout: 60_000 });
            await expect(row(page, "needsFiles")).toHaveCount(0, { timeout: 60_000 });
            await expect(row(page, "paused")).toHaveCount(0);
            await expect(row(page, "succeeded")).toHaveCount(1, { timeout: 300_000 });
            await expect(row(page, "failed")).toHaveCount(0);
            await expect
                .poll(async () => (await assetKeys(scratch.api, scratch.databaseId, name)).length, {
                    timeout: 120_000,
                })
                .toBe(200);
        } finally {
            await removeFolder(page, folder);
        }
    });

    test("a folder moved before the reload says so, opens the panel and asks for the files", async ({
        page,
        scratch,
    }) => {
        test.setTimeout(300_000);
        const folder = `e2e-hr-${uniqueSuffix()}`;
        const name = `e2e-hr-${uniqueSuffix()}`;
        await seedFolder(page, folder, 5);
        try {
            await uploadThenReload(page, scratch.databaseId, name, folder, 5, 0, () =>
                removeFolder(page, folder)
            );
            // The panel opens by itself with the prompt.
            await expect(panel(page)).toBeVisible({ timeout: 60_000 });
            const banner = page.getByTestId("reload-resume-banner");
            await expect(banner).toContainText(/could not be opened/);
            await expect(banner).toContainText("Choose files to continue");
            await expect(
                row(page, "needsFiles").getByRole("button", { name: "Allow access and continue" })
            ).toHaveCount(0);
            await expect(
                row(page, "needsFiles").getByRole("button", { name: "Choose files to continue" })
            ).toBeVisible();
            await expect(row(page, "needsFiles")).toHaveCount(1);
        } finally {
            await removeFolder(page, folder);
        }
    });
});

/** An "old tab": a document of the same origin that keeps the transfer database open at version 1. */
async function holdVersionOneConnection(context: BrowserContext): Promise<Page> {
    const old = await context.newPage();
    await old.route("**/e2e-old-tab.html", (route: Route) =>
        route.fulfill({ contentType: "text/html", body: "<!doctype html><title>old tab</title>" })
    );
    const base = new URL(test.info().project.use.baseURL as string).origin;
    await old.goto(`${base}/e2e-old-tab.html`);
    await old.evaluate(
        () =>
            new Promise<void>((resolve, reject) => {
                const del = indexedDB.deleteDatabase("vams-transfers");
                del.onsuccess = del.onerror = () => {
                    const open = indexedDB.open("vams-transfers", 1);
                    open.onupgradeneeded = () =>
                        open.result.createObjectStore("items", { keyPath: "id" });
                    // Like the previous build: no versionchange handler, so the connection stays open.
                    open.onsuccess = () => {
                        (window as any).__oldConnection = open.result;
                        resolve();
                    };
                    open.onerror = () => reject(open.error);
                };
            })
    );
    return old;
}

test.describe("Transfer database upgrade", () => {
    test("an older tab holding version 1 open shows the message and does not hang the page", async ({
        browser,
    }: {
        browser: Browser;
    }) => {
        const context = await browser.newContext({ storageState: ADMIN_STATE });
        try {
            await holdVersionOneConnection(context);
            const app = await context.newPage();
            await gotoFresh(app, "/#/transfers/");
            await expect(app.getByRole("heading", { level: 1, name: "Transfers" })).toBeVisible({
                timeout: 60_000,
            });
            await expect(app.getByTestId("transfer-storage-blocked")).toContainText(
                /Close the other VAMS tabs/,
                { timeout: 60_000 }
            );
            // The page is alive: the segments still render and respond.
            await expect(app.getByRole("tab", { name: "Uploads" })).toBeVisible();
        } finally {
            await context.close();
        }
    });
});

test.describe("Handle storage cost", () => {
    test("a record for a 10,000-file folder is one handle plus its paths; prints the stored size", async ({
        page,
    }, testInfo) => {
        const folder = `e2e-hr-${uniqueSuffix()}`;
        await seedFolder(page, folder, 1);
        try {
            const result = await page.evaluate(async (name) => {
                const root = await navigator.storage.getDirectory();
                const handle = await root.getDirectoryHandle(name);
                const paths = Array.from(
                    { length: 10_000 },
                    (_v, i) => `models/part-${String(i).padStart(5, "0")}.usd`
                );
                const dbName = `e2e-handle-cost-${Date.now()}`;
                const db: IDBDatabase = await new Promise((resolve, reject) => {
                    const open = indexedDB.open(dbName, 1);
                    open.onupgradeneeded = () =>
                        open.result.createObjectStore("handles", { keyPath: "id" });
                    open.onsuccess = () => resolve(open.result);
                    open.onerror = () => reject(open.error);
                });
                const put = (record: unknown) =>
                    new Promise<void>((resolve, reject) => {
                        const tx = db.transaction("handles", "readwrite");
                        tx.objectStore("handles").put(record);
                        tx.oncomplete = () => resolve();
                        tx.onerror = () => reject(tx.error);
                    });
                const usage = async () => (await navigator.storage.estimate()).usage ?? 0;
                const before = await usage();
                await put({
                    id: "one",
                    directories: [{ handle, prefix: "/", paths: paths.slice(0, 1) }],
                });
                const afterOne = await usage();
                await put({ id: "many", directories: [{ handle, prefix: "/", paths }] });
                const afterMany = await usage();
                const read: any = await new Promise((resolve, reject) => {
                    const request = db.transaction("handles").objectStore("handles").get("many");
                    request.onsuccess = () => resolve(request.result);
                    request.onerror = () => reject(request.error);
                });
                const stillSame = await read.directories[0].handle.isSameEntry(handle);
                db.close();
                await new Promise((resolve) => {
                    const del = indexedDB.deleteDatabase(dbName);
                    del.onsuccess = del.onerror = () => resolve(undefined);
                });
                return {
                    pathBytes: new TextEncoder().encode(JSON.stringify(paths)).length,
                    usageDeltaOneFile: afterOne - before,
                    usageDeltaTenThousandFiles: afterMany - afterOne,
                    pathsStored: read.directories[0].paths.length,
                    stillSame,
                };
            }, folder);
            const line = `10,000-file folder: ${result.pathBytes} bytes of path text, storage usage delta ${result.usageDeltaTenThousandFiles} bytes (one-file record: ${result.usageDeltaOneFile}); one directory handle`;
            console.log(line);
            testInfo.annotations.push({ type: "handle-record-size", description: line });
            // One handle comes back usable, with every path, and the text cost stays well under a megabyte.
            expect(result.pathsStored).toBe(10_000);
            expect(result.stillSame).toBe(true);
            expect(result.pathBytes).toBeLessThan(1_000_000);
        } finally {
            await removeFolder(page, folder);
        }
    });
});
