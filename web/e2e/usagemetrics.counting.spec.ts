/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Counting cases for usage metrics (#3103) through the UI: the Share dialog (presigned links count
 * as standard downloads, stream URLs as viewer reads), a multi-file download from the download page
 * (standard), and the Cesium 3D Tiles viewer (many reads of one tile, one deduped viewer count).
 *
 * Data: the seeded public viewer samples (`E2E_VIEWER_SAMPLES`, see "Viewer render proof" in
 * web/e2e/CLAUDE.md). The whole file skips with the reason when the seed or the switch is absent.
 * Counts are read through the API (`listFiles?includeMetrics=true`), as deltas around each action,
 * and polled because the aggregator applies events a few seconds after the call.
 */

import { expect, test } from "@playwright/test";
import { apiOf, type Api } from "./support/scratchData";
import {
    apiContext,
    openFileManager,
    openViewerFile,
    pickViewerIfAsked,
    selectTreePath,
    viewerSamples,
} from "./support/fixtures";

type Counts = { dl: number; dlViewer: number };

async function fileCounts(api: Api, databaseId: string, assetId: string) {
    const out: Record<string, Counts> = {};
    let token: string | null = null;
    for (let i = 0; i < 40; i += 1) {
        const q =
            "includeMetrics=true&basic=false&pageSize=500" +
            (token ? `&startingToken=${encodeURIComponent(token)}` : "");
        const res = await api.get(`/database/${databaseId}/assets/${assetId}/listFiles?${q}`);
        expect(res.status).toBe(200);
        for (const it of res.body.items ?? []) {
            if (it.isFolder) continue;
            out[it.relativePath] = {
                dl: it.metrics?.dl?.count ?? 0,
                dlViewer: it.metrics?.dlViewer?.count ?? 0,
            };
        }
        token = res.body.nextToken ?? null;
        if (!token) break;
    }
    return out;
}

/** Polls the counters until `settled(delta)` holds (the aggregator is asynchronous) or the time is up. */
async function deltaOf(
    api: Api,
    seed: { databaseId: string; assetId: string },
    before: Record<string, Counts>,
    key: string,
    settled: (d: Counts) => boolean
): Promise<Counts> {
    let delta: Counts = { dl: 0, dlViewer: 0 };
    for (let i = 0; i < 20; i += 1) {
        const now = await fileCounts(api, seed.databaseId, seed.assetId);
        delta = {
            dl: (now[key]?.dl ?? 0) - (before[key]?.dl ?? 0),
            dlViewer: (now[key]?.dlViewer ?? 0) - (before[key]?.dlViewer ?? 0),
        };
        if (settled(delta)) break;
        await new Promise((r) => setTimeout(r, 3_000));
    }
    return delta;
}

test.describe("Usage metrics: counting through the UI", () => {
    const seed = viewerSamples();
    test.skip(!seed, "E2E_VIEWER_SAMPLES is not set (seed the viewer samples first)");

    test.beforeEach(async ({ page }) => {
        await page.goto("/", { waitUntil: "domcontentloaded" });
        await page.waitForLoadState("networkidle").catch(() => undefined);
        const on = await page.evaluate(() => {
            try {
                const raw = localStorage.getItem("vams_cache_config");
                const cfg = raw ? JSON.parse(raw) : null;
                const c = cfg?.value ?? cfg ?? {};
                return (c.featuresEnabled ?? []).includes("USAGEMETRICS");
            } catch {
                return false;
            }
        });
        test.skip(!on, "USAGEMETRICS is off on this deployment");
    });

    test("Share dialog: presigned links count as standard, stream URLs as viewer", async ({
        page,
    }) => {
        const s = seed!;
        const key = "/raster/hopper.webp";
        const api = (await apiOf(page))!;
        const before = await fileCounts(api, s.databaseId, s.assetId);

        await openFileManager(page, s.databaseId, s.assetId);
        await selectTreePath(page, key);
        await page.getByRole("button", { name: /Export/ }).click();
        await page.getByRole("menuitem", { name: /Share File/i }).click();
        const dialog = page.getByRole("dialog");
        await expect(dialog.getByText("hopper.webp").first()).toBeVisible({ timeout: 30_000 });

        // Presigned mode: issuing the link is one standard download, no viewer read.
        const presigned = await deltaOf(api, s, before, key, (d) => d.dl >= 1);
        expect(presigned.dl).toBe(1);
        expect(presigned.dlViewer).toBe(0);

        // Stream mode: building the URLs asks nothing; fetching one is one viewer read.
        await dialog.getByText("URLs (API Stream)").click();
        const text = (await dialog.innerText()).replace(/\s+/g, " ");
        const url = text.match(/https:\/\/\S+\/download\/stream\/\S+/)?.[0];
        expect(url, "a stream URL is shown").toBeTruthy();
        const ctx = (await apiContext(page))!;
        const mid = await fileCounts(api, s.databaseId, s.assetId);
        expect(mid[key].dl - before[key].dl).toBe(1); // building the stream URL changed nothing
        expect(mid[key].dlViewer - before[key].dlViewer).toBe(0);
        const res = await page.request.get(url!, {
            headers: { Authorization: `Bearer ${ctx.token}` },
        });
        expect(res.status()).toBeLessThan(400);
        const streamed = await deltaOf(api, s, mid, key, (d) => d.dlViewer >= 1);
        expect(streamed.dlViewer).toBe(1);
        expect(streamed.dl).toBe(0);
    });

    test("download page: two selected files count as two standard downloads", async ({ page }) => {
        const s = seed!;
        const keys = ["/raster/hopper.webp", "/raster/hopper.bmp"];
        const api = (await apiOf(page))!;
        const before = await fileCounts(api, s.databaseId, s.assetId);
        await openFileManager(page, s.databaseId, s.assetId);
        await selectTreePath(page, keys[0]);
        await selectTreePath(page, keys[1], { modifiers: ["Control"] });
        await page.getByRole("button", { name: /Export/ }).click();
        await page.getByRole("menuitem", { name: /Download Files/i }).click();
        await expect(page).toHaveURL(/\/download/, { timeout: 30_000 });
        const start = page.getByRole("button", { name: "Start Download" });
        const downloads: string[] = [];
        page.on("download", (d) => downloads.push(d.suggestedFilename()));
        await expect(start).toBeVisible({ timeout: 30_000 });
        // The folder picker is not available in a headless browser: an in-memory directory takes the files.
        await page.evaluate(() => {
            const dir = (name: string): any => ({
                name,
                kind: "directory",
                getDirectoryHandle: async (n: string) => dir(n),
                getFileHandle: async (n: string) => ({
                    name: n,
                    kind: "file",
                    createWritable: async () => ({
                        write: async () => undefined,
                        close: async () => undefined,
                        abort: async () => undefined,
                    }),
                }),
            });
            (window as any).showDirectoryPicker = async () => dir("downloads");
        });
        await start.click();
        await page.waitForTimeout(5_000);
        for (const key of keys) {
            const d = await deltaOf(api, s, before, key, (x) => x.dl >= 1);
            expect(d.dl, key).toBe(1);
            expect(d.dlViewer, key).toBe(0);
        }
    });

    test("Cesium viewer: many tile reads, one viewer count per file", async ({ page }) => {
        const s = seed!;
        const sample = (s.samples as any)["cesium-tileset"];
        test.skip(!sample, "no Cesium tileset sample in the seed");
        const api = (await apiOf(page))!;
        const before = await fileCounts(api, s.databaseId, s.assetId);
        let reads = 0;
        page.on("request", (r) => {
            if (/\/download\/stream\/|\/download(\?|$)|amazonaws\.com\/.*tileset/.test(r.url()))
                reads += 1;
        });
        await openViewerFile(page, {
            databaseId: s.databaseId,
            assetId: s.assetId,
            key: sample.key,
        });
        await pickViewerIfAsked(page, "Cesium 3D Tileset Viewer", /Cesium/i);
        await page.waitForTimeout(15_000);
        const files = Object.keys(before).filter((k) => k.startsWith("/tileset/"));
        let counted = 0;
        for (const key of files) {
            const d = await deltaOf(api, s, before, key, (x) => x.dlViewer >= 1);
            expect(d.dlViewer, key).toBeLessThanOrEqual(1);
            expect(d.dl, key).toBe(0);
            counted += d.dlViewer;
        }
        console.log(
            `CESIUM requests=${reads} filesCounted=${counted} tilesetFiles=${files.length}`
        );
        expect(counted).toBeGreaterThanOrEqual(1);
    });
});
