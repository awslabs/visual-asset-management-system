/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Core spec for usage metrics and favorites in the existing pages (#3103, slice 5a).
 *
 * Data-independent (Rule 1): the asset is a scratch asset the spec creates and removes
 * (`support/scratchData.ts`), no external files. The metrics and favorite calls are answered by the spec, so the
 * cases prove what the page sends and shows for a known answer on any deployment; nothing is
 * changed in the deployment's favorites. `/secure-config` is answered with the USAGEMETRICS switch
 * added or removed, so the on and off paths run on a deployment whatever its own setting.
 *
 * Cases: with the switch off the databases list and the asset page request and show nothing of it; on, the databases
 * list asks for `includeMetrics` and shows the default columns, the asset page shows the counts and a star that is a
 * pressed-state button, the star changes optimistically, rolls back with a dismissible toast on a refusal (the cap),
 * and a failed metrics read says so instead of showing zeros.
 */

import { expect, test, uniqueSuffix } from "./support/scratchData";

const METRICS = {
    dl: { count: 7, fileCount: 31, lastAt: "2026-12-26T10:00:00.000Z" },
    dlViewer: { count: 2, fileCount: 2, lastAt: "2026-12-27T10:00:00.000Z" },
    ul: { count: 1, lastAt: "2026-12-20T08:00:00.000Z" },
    wf: { count: 3, lastAt: "2026-12-21T08:00:00.000Z" },
    fav: { count: 4 },
};

/**
 * Sets the USAGEMETRICS switch the app sees, whatever the deployment's own setting. Two places
 * carry it: the app reads the cached config (`vams_cache_config` in localStorage) before
 * /secure-config answers, so an init script rewrites the cached copy on every document load, and
 * /secure-config itself is answered with the switch added or removed.
 */
async function setSwitch(page: any, on: boolean) {
    await page.addInitScript((enable: boolean) => {
        try {
            const raw = window.localStorage.getItem("vams_cache_config");
            if (!raw) return;
            const config = JSON.parse(raw);
            const rest = (
                Array.isArray(config.featuresEnabled) ? config.featuresEnabled : []
            ).filter((f: string) => f !== "USAGEMETRICS");
            config.featuresEnabled = enable ? [...rest, "USAGEMETRICS"] : rest;
            window.localStorage.setItem("vams_cache_config", JSON.stringify(config));
        } catch {
            // an unreadable cache is left as it is; /secure-config below still answers
        }
    }, on);
    await page.route(/\/secure-config$/, async (route: any) => {
        const response = await route.fetch({ timeout: 45_000 });
        const body = await response.json();
        const features: string[] = Array.isArray(body.featuresEnabled) ? body.featuresEnabled : [];
        const rest = features.filter((f) => f !== "USAGEMETRICS");
        await route.fulfill({
            response,
            json: { ...body, featuresEnabled: on ? [...rest, "USAGEMETRICS"] : rest },
        });
    });
}

interface Calls {
    metrics: number;
    favoritePuts: number;
    favoriteDeletes: number;
}

async function mockUsage(
    page: any,
    options: { metricsStatus?: number; isFavorite?: boolean; putStatus?: number } = {}
): Promise<Calls> {
    const calls: Calls = { metrics: 0, favoritePuts: 0, favoriteDeletes: 0 };
    await page.route(/\/assets\/[^/]+\/metrics(\?.*)?$/, (route: any) => {
        if (route.request().method() !== "GET") return route.fallback();
        calls.metrics += 1;
        if (options.metricsStatus && options.metricsStatus !== 200) {
            return route.fulfill({
                status: options.metricsStatus,
                json: { message: "e2e: failed" },
            });
        }
        return route.fulfill({
            status: 200,
            json: {
                databaseId: "x",
                assetId: "x",
                metrics: METRICS,
                isFavorite: !!options.isFavorite,
            },
        });
    });
    await page.route(/\/assets\/[^/]+\/favorite$/, (route: any) => {
        const method = route.request().method();
        if (method === "PUT") {
            calls.favoritePuts += 1;
            if (options.putStatus && options.putStatus !== 200) {
                return route.fulfill({
                    status: options.putStatus,
                    json: {
                        message:
                            "You have reached the limit of 5000 favorites. Remove a favorite to add another.",
                    },
                });
            }
            return route.fulfill({ status: 200, json: { isFavorite: true, changed: true } });
        }
        if (method === "DELETE") {
            calls.favoriteDeletes += 1;
            return route.fulfill({ status: 200, json: { isFavorite: false, changed: true } });
        }
        return route.fallback();
    });
    return calls;
}

async function openAsset(page: any, databaseId: string, assetId: string) {
    // A fresh document, so the setSwitch init script runs: the scratch fixture has already opened
    // the app (to read its token), and a goto that changes only the hash keeps that document and
    // the switches it had already loaded.
    await page.goto("about:blank");
    await page.goto(`/#/databases/${databaseId}/assets/${assetId}`, {
        waitUntil: "domcontentloaded",
    });
    await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible({ timeout: 60_000 });
}

const star = (page: any) =>
    page.getByRole("button", { name: /(Add|Remove) .* (to|from) your favorites/ });

test.describe("Usage metrics: databases list", () => {
    test("switch off: no includeMetrics request and no usage column", async ({ page }) => {
        const listRequests: string[] = [];
        page.on("request", (r: any) => {
            if (/\/database(\?|$)/.test(new URL(r.url()).pathname + new URL(r.url()).search)) {
                listRequests.push(r.url());
            }
        });
        await setSwitch(page, false);
        await page.goto("/#/databases/", { waitUntil: "domcontentloaded" });
        await expect(page.getByRole("button", { name: /^Create / })).toBeVisible({
            timeout: 60_000,
        });
        await page.waitForLoadState("networkidle").catch(() => undefined);
        expect(listRequests.filter((u) => u.includes("includeMetrics"))).toEqual([]);
        await expect(page.getByRole("columnheader", { name: /^Total Downloads/ })).toHaveCount(0);
    });

    test("switch on: asks for includeMetrics and shows only total downloads by default", async ({
        page,
    }) => {
        const asked: string[] = [];
        await setSwitch(page, true);
        await page.route(/\/database(\?.*)?$/, async (route: any) => {
            if (route.request().method() === "GET") asked.push(route.request().url());
            await route.fallback();
        });
        await page.goto("/#/databases/", { waitUntil: "domcontentloaded" });
        await expect(page.getByRole("button", { name: /^Create / })).toBeVisible({
            timeout: 60_000,
        });
        await expect(page.getByRole("columnheader", { name: /^Total Downloads/ })).toBeVisible();
        // Uploads and Favorites are offered in the column preferences, not shown by default.
        await expect(page.getByRole("columnheader", { name: /^Total Uploads/ })).toHaveCount(0);
        await expect(page.getByRole("columnheader", { name: /^Total Favorites/ })).toHaveCount(0);
        await expect(page.getByRole("columnheader", { name: /^Last viewed/ })).toHaveCount(0);
        expect(asked.some((u) => u.includes("includeMetrics=true"))).toBe(true);
    });
});

test.describe("Usage metrics: asset details", () => {
    test("switch off: nothing is requested and no star or usage block shows", async ({
        page,
        scratch,
    }) => {
        const assetId = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
        const calls = await mockUsage(page);
        const usageRequests: string[] = [];
        page.on("request", (r: any) => {
            if (/\/(metrics|favorite|favorites)(\?|$)|includeMetrics/.test(r.url())) {
                usageRequests.push(`${r.method()} ${r.url()}`);
            }
        });
        await setSwitch(page, false);
        await openAsset(page, scratch.databaseId, assetId);
        await page.waitForLoadState("networkidle").catch(() => undefined);
        expect(calls.metrics).toBe(0);
        expect(usageRequests, "no usage or favorite request with the switch off").toEqual([]);
        await expect(star(page)).toHaveCount(0);
        await expect(page.getByTestId("asset-usage-panel")).toHaveCount(0);
    });

    // Real switch-off run: no interception of the config, for a deployment deployed with
    // `app.usageMetrics.enabled: false`. Run with `E2E_USAGEMETRICS_OFF=1 --grep @real-switch-off`.
    test("@real-switch-off: a deployment with the switch off requests and shows nothing", async ({
        page,
        scratch,
    }) => {
        test.skip(
            process.env.E2E_USAGEMETRICS_OFF !== "1",
            "E2E_USAGEMETRICS_OFF=1 is not set: this case needs a deployment with app.usageMetrics.enabled false"
        );
        const assetId = await scratch.createAsset(`e2e-um-off-${uniqueSuffix()}`);
        const usageRequests: string[] = [];
        page.on("request", (r: any) => {
            if (/\/(metrics|favorite|favorites)(\?|$)|includeMetrics/.test(r.url())) {
                usageRequests.push(`${r.method()} ${r.url()}`);
            }
        });
        await openAsset(page, scratch.databaseId, assetId);
        await page.waitForLoadState("networkidle").catch(() => undefined);
        expect(usageRequests).toEqual([]);
        await expect(star(page)).toHaveCount(0);
        await expect(page.getByTestId("asset-usage-panel")).toHaveCount(0);
    });

    test("switch on: counts, a labeled pressed star, and the toggle sends PUT then DELETE", async ({
        page,
        scratch,
    }) => {
        const assetId = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
        const calls = await mockUsage(page);
        await setSwitch(page, true);
        await openAsset(page, scratch.databaseId, assetId);

        // The asset's usage is one icon in the File Manager details pane (the root node is selected
        // on open); the figures are in its popover.
        const usageButton = page.getByTestId("asset-usage-button");
        await expect(usageButton).toBeVisible({ timeout: 30_000 });
        await usageButton.click();
        const panel = page.getByRole("dialog").filter({ hasText: "Last viewed" });
        await expect(panel).toContainText("7 (31 files)");
        await expect(panel).toContainText("Last viewed");
        await page.keyboard.press("Escape");
        const button = star(page);
        await expect(button).toHaveAttribute("aria-pressed", "false");
        await button.click();
        await expect(star(page)).toHaveAttribute("aria-pressed", "true");
        await expect(page.getByText("5 favorites")).toBeVisible();
        expect(calls.favoritePuts).toBe(1);
        await star(page).click();
        await expect(star(page)).toHaveAttribute("aria-pressed", "false");
        expect(calls.favoriteDeletes).toBe(1);
    });

    test("a refusal (the cap) restores the star and shows a dismissible toast", async ({
        page,
        scratch,
    }) => {
        const assetId = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
        await mockUsage(page, { putStatus: 409 });
        await setSwitch(page, true);
        await openAsset(page, scratch.databaseId, assetId);
        await star(page).click();
        await expect(page.getByText(/reached the limit of 5000 favorites/)).toBeVisible();
        await expect(star(page)).toHaveAttribute("aria-pressed", "false");
        await page
            .getByRole("button", { name: /Dismiss .* notification/ })
            .first()
            .click();
        await expect(page.getByText(/reached the limit of 5000 favorites/)).toHaveCount(0);
    });

    test("a failed metrics read says so and never shows zeros", async ({ page, scratch }) => {
        const assetId = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
        await mockUsage(page, { metricsStatus: 500 });
        await setSwitch(page, true);
        await openAsset(page, scratch.databaseId, assetId);
        await expect(page.getByTestId("usage-unavailable")).toBeVisible({ timeout: 30_000 });
        await page.getByTestId("asset-usage-button").click();
        await expect(page.getByRole("status")).toContainText(/not available/);
        await expect(page.getByTestId("asset-usage-panel")).toHaveCount(0);
    });
});
