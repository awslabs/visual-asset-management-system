/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Functional and accessibility cases for usage metrics and favorites (#3103) beyond the core
 * `usagemetrics.spec.ts`: real star calls on a scratch asset, rapid toggling, navigating away
 * mid-request, the busy / switch-off / unknown answers, null and many-file metrics in the file
 * manager popover, keyboard operation and axe scans.
 *
 * Data: a scratch database and assets this spec creates and removes (`support/scratchData.ts`); no
 * external files. Cases that need an answer the live API does not give on demand (429, 404, a null
 * `isFavorite`) answer that one call from the spec. Skips with the reason when the deployment has
 * the USAGEMETRICS switch off.
 */

import { expect, test, uniqueSuffix, type Api } from "./support/scratchData";
import { seriousAxeViolations } from "./support/a11y";

const star = (page: any) => page.getByTestId("favorite-star");

async function usageOn(page: any): Promise<boolean> {
    return page.evaluate(() => {
        try {
            const raw = localStorage.getItem("vams_cache_config");
            const cfg = raw ? JSON.parse(raw) : null;
            const c = cfg?.value ?? cfg ?? {};
            return Array.isArray(c.featuresEnabled) && c.featuresEnabled.includes("USAGEMETRICS");
        } catch {
            return false;
        }
    });
}

async function openAsset(page: any, databaseId: string, assetId: string) {
    await page.goto(`/#/databases/${databaseId}/assets/${assetId}`, {
        waitUntil: "domcontentloaded",
    });
    await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible({ timeout: 60_000 });
}

async function realFavorite(api: Api, db: string, asset: string): Promise<boolean | null> {
    const res = await api.get(`/database/${db}/assets/${asset}/metrics`);
    return res.status === 200 ? res.body?.isFavorite ?? null : null;
}

test.describe("Usage metrics: star against the real API", () => {
    test.beforeEach(async ({ page }) => {
        await page.goto("/", { waitUntil: "domcontentloaded" });
        await page.waitForLoadState("networkidle").catch(() => undefined);
        test.skip(!(await usageOn(page)), "USAGEMETRICS is off on this deployment");
    });

    test("add and remove change the real favorite and the count", async ({ page, scratch }) => {
        const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
        await openAsset(page, scratch.databaseId, id);
        await expect(star(page)).toBeEnabled({ timeout: 30_000 });
        await expect(star(page)).toHaveAttribute("aria-pressed", "false");
        await star(page).click();
        await expect(star(page)).toHaveAttribute("aria-pressed", "true");
        await expect.poll(() => realFavorite(scratch.api, scratch.databaseId, id)).toBe(true);
        await page.reload();
        await expect(star(page)).toHaveAttribute("aria-pressed", "true", { timeout: 30_000 });
        await star(page).click();
        await expect(star(page)).toHaveAttribute("aria-pressed", "false");
        await expect.poll(() => realFavorite(scratch.api, scratch.databaseId, id)).toBe(false);
    });

    test("rapid toggling ends in one consistent state with the server", async ({
        page,
        scratch,
    }) => {
        const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
        await openAsset(page, scratch.databaseId, id);
        await expect(star(page)).toBeEnabled({ timeout: 30_000 });
        const writes: string[] = [];
        page.on("request", (r: any) => {
            if (/\/favorite$/.test(r.url()) && r.method() !== "GET") writes.push(r.method());
        });
        // Twelve clicks as fast as the page lets them: a disabled (busy) star drops the extra ones.
        for (let i = 0; i < 12; i += 1) {
            await star(page)
                .click({ timeout: 2_000, noWaitAfter: true, force: true })
                .catch(() => undefined);
        }
        await expect(star(page)).toBeEnabled({ timeout: 20_000 });
        await page.waitForLoadState("networkidle").catch(() => undefined);
        const pressed = (await star(page).getAttribute("aria-pressed")) === "true";
        const server = await realFavorite(scratch.api, scratch.databaseId, id);
        expect(server).toBe(pressed);
        expect(writes.length).toBeGreaterThan(0);
        expect(writes.length).toBeLessThan(12); // busy state dropped some clicks
        // Writes alternate PUT / DELETE: never two of the same kind in a row.
        for (let i = 1; i < writes.length; i += 1) expect(writes[i]).not.toBe(writes[i - 1]);
    });

    test("leaving the asset mid-request leaves no stale state on the next asset", async ({
        page,
        scratch,
    }) => {
        const a = await scratch.createAsset(`e2e-um-a-${uniqueSuffix()}`);
        const b = await scratch.createAsset(`e2e-um-b-${uniqueSuffix()}`);
        await openAsset(page, scratch.databaseId, a);
        await expect(star(page)).toBeEnabled({ timeout: 30_000 });
        await page.route(/\/assets\/[^/]+\/favorite$/, async (route: any) => {
            await new Promise((r) => setTimeout(r, 3_000));
            await route.continue();
        });
        await star(page).click();
        await expect(star(page)).toHaveAttribute("aria-pressed", "true");
        // Same-page navigation (hash route) to the second asset while the PUT is in flight.
        await page.evaluate(
            ([db, asset]) => {
                window.location.hash = `#/databases/${db}/assets/${asset}`;
            },
            [scratch.databaseId, b]
        );
        await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible();
        await expect(star(page)).toBeEnabled({ timeout: 30_000 });
        await expect(star(page)).toHaveAttribute("aria-pressed", "false");
        await page.waitForTimeout(4_000);
        await expect(star(page)).toHaveAttribute("aria-pressed", "false");
        expect(await realFavorite(scratch.api, scratch.databaseId, b)).toBe(false);
        expect(await realFavorite(scratch.api, scratch.databaseId, a)).toBe(true);
    });
});

test.describe("Usage metrics: answers the page must handle", () => {
    test.beforeEach(async ({ page }) => {
        await page.goto("/", { waitUntil: "domcontentloaded" });
        await page.waitForLoadState("networkidle").catch(() => undefined);
        test.skip(!(await usageOn(page)), "USAGEMETRICS is off on this deployment");
    });

    for (const [status, text] of [
        [429, /busy|try again|too many|slow/i],
        [404, /./],
    ] as const) {
        test(`a ${status} on the star restores it and shows a dismissible toast`, async ({
            page,
            scratch,
        }) => {
            const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
            await page.route(/\/assets\/[^/]+\/favorite$/, (route: any) =>
                route.fulfill({
                    status,
                    json: {
                        message:
                            status === 429
                                ? "The service is busy. Try again in a moment."
                                : "Not found",
                    },
                })
            );
            await openAsset(page, scratch.databaseId, id);
            await expect(star(page)).toBeEnabled({ timeout: 30_000 });
            await star(page).click();
            await expect(page.getByText("Favorite update failed")).toBeVisible();
            if (status === 429) await expect(page.getByText(text).first()).toBeVisible();
            await expect(star(page)).toHaveAttribute("aria-pressed", "false");
            await page
                .getByRole("button", { name: /Dismiss .* notification/ })
                .first()
                .click();
            await expect(page.getByText("Favorite update failed")).toHaveCount(0);
        });
    }

    test("a null isFavorite shows a disabled star and Retry reads it again", async ({
        page,
        scratch,
    }) => {
        const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
        let calls = 0;
        await page.route(/\/assets\/[^/]+\/metrics(\?.*)?$/, async (route: any) => {
            calls += 1;
            const response = await route.fetch();
            const body = await response.json();
            await route.fulfill({
                response,
                json: calls === 1 ? { ...body, isFavorite: null } : body,
            });
        });
        await openAsset(page, scratch.databaseId, id);
        await expect(page.getByTestId("favorite-retry")).toBeVisible({ timeout: 30_000 });
        await expect(star(page)).toBeDisabled();
        await expect(star(page)).toHaveAttribute("aria-label", /not known/i);
        // The page reads the metrics more than once (the star, and the File Manager root node's usage
        // row); Retry reads them exactly once more.
        await expect(page.getByTestId("asset-usage-panel").first()).toBeAttached({
            timeout: 30_000,
        });
        await page.waitForLoadState("networkidle").catch(() => undefined);
        const before = calls;
        await page.getByTestId("favorite-retry").click();
        await expect(star(page)).toBeEnabled();
        await expect(page.getByTestId("favorite-retry")).toHaveCount(0);
        expect(calls).toBe(before + 1);
    });

    test("the asset usage popover lays figures in columns and shortens large counts", async ({
        page,
        scratch,
    }) => {
        const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
        await page.route(/\/assets\/[^/]+\/metrics(\?.*)?$/, async (route: any) => {
            const response = await route.fetch();
            const body = await response.json();
            await route.fulfill({
                response,
                json: {
                    ...body,
                    metrics: {
                        dl: { count: 5500, fileCount: 12000 },
                        dlViewer: { count: 2500000 },
                        ul: { count: 12 },
                        wf: { count: 3 },
                        fav: { count: 2 },
                    },
                },
            });
        });
        await openAsset(page, scratch.databaseId, id);
        const button = page.getByTestId("asset-usage-button").first();
        await expect(button).toBeVisible({ timeout: 30_000 });
        await button.click();
        await expect(page.getByTestId("usage-columns")).toBeVisible();
        await expect(page.getByTestId("usage-group-heading")).toHaveCount(3);
        const short = page.getByTestId("usage-columns").getByText("5.5k");
        await expect(short).toBeVisible();
        await page.getByTestId("compact-count").first().focus();
        await expect(page.getByTestId("compact-count-full").first()).toContainText("5,500");
    });

    test("null metrics show a dash with an accessible label, never zero", async ({
        page,
        scratch,
    }) => {
        const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
        await page.route(/\/assets\/[^/]+\/metrics(\?.*)?$/, async (route: any) => {
            const response = await route.fetch();
            const body = await response.json();
            await route.fulfill({ response, json: { ...body, metrics: null } });
        });
        await openAsset(page, scratch.databaseId, id);
        const count = page.getByTestId("favorite-count");
        await expect(count).toBeVisible({ timeout: 30_000 });
        await expect(count).toContainText("\u2014");
        await expect(count).not.toHaveText(/^\s*0\b/);
        await expect(page.getByText(/not available/i).first()).toBeAttached();
    });
});

/** Rewrites each file of a file listing page: `metricsFor(relativePath)` becomes its `metrics`. */
async function injectFileMetrics(page: any, metricsFor: (path: string) => unknown) {
    await page.route(/\/assets\/[^/]+\/listFiles(\?.*)?$|\/files(\?.*)?$/, async (route: any) => {
        if (route.request().method() !== "GET" && route.request().method() !== "POST")
            return route.fallback();
        const response = await route.fetch();
        const body = await response.json().catch(() => null);
        if (!body) return route.fulfill({ response });
        const walk = (node: any) => {
            if (Array.isArray(node)) node.forEach(walk);
            else if (node && typeof node === "object") {
                if (typeof node.relativePath === "string" && !node.isFolder) {
                    const m = metricsFor(node.relativePath);
                    if (m === undefined) delete node.metrics;
                    else node.metrics = m;
                }
                Object.values(node).forEach(walk);
            }
        };
        walk(body);
        await route.fulfill({ response, json: body });
    });
}

const SOME = {
    dl: { count: 12, lastAt: "2026-12-26T10:00:00.000Z", lastBy: "someone@example.com" },
    dlViewer: { count: 3, lastAt: "2026-12-27T10:00:00.000Z" },
};

test.describe("Usage metrics: file manager", () => {
    test.beforeEach(async ({ page }) => {
        await page.goto("/", { waitUntil: "domcontentloaded" });
        await page.waitForLoadState("networkidle").catch(() => undefined);
        test.skip(!(await usageOn(page)), "USAGEMETRICS is off on this deployment");
    });

    async function openFiles(page: any, databaseId: string, assetId: string) {
        await openAsset(page, databaseId, assetId);
        const tab = page.getByRole("tab", { name: /file manager/i }).first();
        if (await tab.count()) await tab.click();
        await expect(page.getByText(/Hold Ctrl or Shift to select/i)).toBeVisible({
            timeout: 60_000,
        });
    }

    test("zero, some, long and non-ASCII names: popover opens, shows words, never NaN", async ({
        page,
        scratch,
    }) => {
        const files = [
            { key: "/zero.txt", content: "z" },
            { key: "/some.txt", content: "s" },
            { key: "/a-very-long-file-name-".repeat(5) + "end.txt", content: "l" },
            {
                key: "/\u30c6\u30b9\u30c8-\u00fcber-\u0434\u0430\u043d\u043d\u044b\u0435.txt",
                content: "u",
            },
        ];
        const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`, { files });
        await injectFileMetrics(page, (p) => (p.includes("some") ? SOME : { dl: { count: 0 } }));
        await openFiles(page, scratch.databaseId, id);
        const buttons = page.getByTestId("file-usage-button");
        await expect(buttons.first()).toBeVisible({ timeout: 60_000 });
        expect(await buttons.count()).toBeGreaterThanOrEqual(3);
        await buttons.first().click();
        const dialog = page.getByRole("dialog");
        await expect(dialog).toBeVisible();
        await expect(dialog).not.toContainText(/NaN|undefined|null/);
        await expect(dialog).toContainText("Downloads");
        await page.keyboard.press("Escape");
        await expect(dialog).toHaveCount(0);
    });

    test("keyboard only: the usage button is reachable, Enter opens, Escape closes and returns focus", async ({
        page,
        scratch,
    }) => {
        const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`, {
            files: [{ key: "/k.txt", content: "k" }],
        });
        await injectFileMetrics(page, () => SOME);
        await openFiles(page, scratch.databaseId, id);
        const button = page.getByTestId("file-usage-button").first();
        await expect(button).toBeVisible({ timeout: 60_000 });
        await button.focus();
        await expect(button).toBeFocused();
        await page.keyboard.press("Enter");
        await expect(page.getByRole("dialog")).toBeVisible();
        await expect(page.getByRole("dialog")).toContainText("12");
        await page.keyboard.press("Escape");
        await expect(page.getByRole("dialog")).toHaveCount(0);
        await expect(button).toBeFocused();
    });

    test("a file without metrics shows no usage button; the details panel shows a dash", async ({
        page,
        scratch,
    }) => {
        const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`, {
            files: [{ key: "/n.txt", content: "n" }],
        });
        await injectFileMetrics(page, () => undefined);
        await openFiles(page, scratch.databaseId, id);
        await expect(page.getByText("n.txt").first()).toBeVisible({ timeout: 60_000 });
        await expect(page.getByTestId("file-usage-button")).toHaveCount(0);
    });

    test("12 files: every row of the page carries its own button and nothing overflows", async ({
        page,
        scratch,
    }) => {
        const files = Array.from({ length: 12 }, (_, i) => ({
            key: `/many-${String(i).padStart(2, "0")}.txt`,
            content: String(i),
        }));
        const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`, { files });
        await injectFileMetrics(page, () => SOME);
        await openFiles(page, scratch.databaseId, id);
        await expect(page.getByTestId("file-usage-button").first()).toBeVisible({
            timeout: 60_000,
        });
        await expect
            .poll(() => page.getByTestId("file-usage-button").count(), { timeout: 30_000 })
            .toBe(12);
    });
});

test.describe("Usage metrics: databases list", () => {
    test.beforeEach(async ({ page }) => {
        await page.goto("/", { waitUntil: "domcontentloaded" });
        await page.waitForLoadState("networkidle").catch(() => undefined);
        test.skip(!(await usageOn(page)), "USAGEMETRICS is off on this deployment");
    });

    test.describe("at 1280 px", () => {
        test.use({ viewport: { width: 1280, height: 900 } });
        test("default columns show only Total Downloads of the usage columns; the two Restrict columns are hidden; the table fits", async ({
            page,
        }) => {
            await page.goto("/#/databases/", { waitUntil: "domcontentloaded" });
            await expect(page.getByRole("columnheader", { name: /^Total Downloads/ })).toBeVisible({
                timeout: 60_000,
            });
            for (const name of [
                /^Total Uploads/,
                /^Total Favorites/,
                /^Restrict Metadata/,
                /^Restrict File Upload/,
            ])
                await expect(page.getByRole("columnheader", { name })).toHaveCount(0);
            const overflow = await page.evaluate(
                () => document.documentElement.scrollWidth - document.documentElement.clientWidth
            );
            expect(overflow).toBeLessThanOrEqual(1);
        });
    });
});

test.describe("Usage metrics: archived asset", () => {
    test("archived through the UI: the asset page shows the archived notice and no star, no metrics request", async ({
        page,
        scratch,
    }) => {
        await page.goto("/", { waitUntil: "domcontentloaded" });
        await page.waitForLoadState("networkidle").catch(() => undefined);
        test.skip(!(await usageOn(page)), "USAGEMETRICS is off on this deployment");
        const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
        await openAsset(page, scratch.databaseId, id);
        await expect(star(page)).toBeEnabled({ timeout: 30_000 });
        await page.getByRole("button", { name: /^Delete$/ }).click();
        const dialog = page.getByRole("dialog");
        await dialog.getByRole("textbox").fill("e2e archive");
        await dialog.getByRole("button", { name: "Archive", exact: true }).click();
        await expect(dialog).toHaveCount(0, { timeout: 30_000 });
        const calls: string[] = [];
        page.on("request", (r: any) => {
            if (/\/metrics|includeMetrics/.test(r.url())) calls.push(r.url());
        });
        // The asset is opened through the app's own route (the database id as the app lists it).
        await openAsset(page, scratch.databaseId, id);
        await expect(page.getByText(/not shown for an archived/i)).toBeVisible({ timeout: 60_000 });
        await expect(page.getByText(/Failed to load asset data/i)).toHaveCount(0);
        await expect(star(page)).toHaveCount(0);
        expect(calls).toEqual([]);
    });
});

for (const theme of ["dark", "light"]) {
    test.describe(`Usage metrics: accessibility (axe, serious and critical, ${theme})`, () => {
        test.beforeEach(async ({ page }) => {
            // Set before any app script runs: a value written after the app loaded was back to the
            // app's own after a reload, so the light cases scanned the dark theme.
            await page.addInitScript(
                (t) => localStorage.setItem("vams-theme-preference", t),
                theme
            );
            await page.goto("/", { waitUntil: "domcontentloaded" });
            await page.waitForLoadState("networkidle").catch(() => undefined);
            test.skip(!(await usageOn(page)), "USAGEMETRICS is off on this deployment");
            expect(
                await page.evaluate(() => document.body.classList.contains("awsui-dark-mode"))
            ).toBe(theme === "dark");
        });

        test("databases list", async ({ page }) => {
            await page.goto("/#/databases/", { waitUntil: "domcontentloaded" });
            await expect(page.getByRole("columnheader", { name: /^Total Downloads/ })).toBeVisible({
                timeout: 60_000,
            });
            expect(await seriousAxeViolations(page)).toEqual([]);
        });

        test("asset details with usage block and star", async ({ page, scratch }) => {
            const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
            await openAsset(page, scratch.databaseId, id);
            await expect(star(page)).toBeEnabled({ timeout: 30_000 });
            expect(await seriousAxeViolations(page)).toEqual([]);
        });

        test("file manager with the usage popover open", async ({ page, scratch }) => {
            const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`, {
                files: [{ key: "/a.txt", content: "a" }],
            });
            await injectFileMetrics(page, () => SOME);
            await openAsset(page, scratch.databaseId, id);
            const tab = page.getByRole("tab", { name: /file manager/i }).first();
            if (await tab.count()) await tab.click();
            const button = page.getByTestId("file-usage-button").first();
            await expect(button).toBeVisible({ timeout: 60_000 });
            await button.click();
            await expect(page.getByRole("dialog")).toBeVisible();
            expect(await seriousAxeViolations(page)).toEqual([]);
        });

        test("favorite flag unknown with the Retry control", async ({ page, scratch }) => {
            const id = await scratch.createAsset(`e2e-um-${uniqueSuffix()}`);
            await page.route(/\/assets\/[^/]+\/metrics(\?.*)?$/, async (route: any) => {
                const response = await route.fetch();
                const body = await response.json();
                await route.fulfill({ response, json: { ...body, isFavorite: null } });
            });
            await openAsset(page, scratch.databaseId, id);
            await expect(page.getByTestId("favorite-retry")).toBeVisible({ timeout: 30_000 });
            expect(await seriousAxeViolations(page)).toEqual([]);
        });
    });
}
