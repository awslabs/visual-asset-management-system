/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The notices of the Create Asset hand-off (#2998, part of #1528): the "Upload incomplete" alert on the
 * asset page and the "created without its file" notice with its delete. Both are Cloudscape Alerts on
 * Cloudscape pages, so this spec checks that they fit and read well (no overflow, axe, button size,
 * both themes at 390, 768 and 1440 px) and that every option behaves: each session status, dismissal,
 * the landed-files rule, sessions off, roles with and without the delete route, and a refused delete.
 *
 * It runs on the Vite harness page `e2e/harness/asset-notices.html` with
 * `npx playwright test -c playwright.harness.config.ts`: stubbed API answers, no deployment, sign-in or
 * data. The live run is `transfers.ingestion.spec.ts`. Opt-in variable: `E2E_SHOT_DIR`.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    expectNoHorizontalOverflow,
    expectNoSeriousA11yViolations,
    expectTargetSize,
} from "./support/lookAndFeel";

const URL = "/e2e/harness/asset-notices.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/2998` : undefined;
const VIEWPORTS = [
    { name: "390", width: 390, height: 844 },
    { name: "768", width: 768, height: 1024 },
    { name: "1440", width: 1440, height: 900 },
] as const;
const THEMES = ["light", "dark"] as const;
const DELETE_ROUTE = "DELETE /database/{databaseId}/assets/{assetId}/deleteAsset";

interface Config {
    features?: string[];
    apiRoutes?: string[];
    sessions?: Record<string, unknown>[];
    deleteFails?: string;
    currentVersionAt?: string;
    showIncomplete?: boolean;
    showOrphan?: boolean;
}

async function open(page: Page, config: Config = {}, theme: "light" | "dark" = "light") {
    const full = { features: ["UPLOADSESSIONS"], apiRoutes: [DELETE_ROUTE], ...config };
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), full);
    await page.goto(URL);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

const session = (status: string, extra: Record<string, unknown> = {}) => ({
    uploadId: "u-1",
    status,
    cancelledAt: "2026-12-01T10:00:00Z",
    ...extra,
});
const incomplete = (page: Page) => page.getByTestId("upload-incomplete-alert");
const orphan = (page: Page) => page.getByTestId("orphan-asset-alert");

async function shot(page: Page, name: string) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`), fullPage: true });
}

test.describe("Create Asset notices look and feel", () => {
    for (const viewport of VIEWPORTS) {
        for (const theme of THEMES) {
            test(`both notices at ${viewport.name}px, ${theme}`, async ({ page }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, { sessions: [session("CANCELLED")] }, theme);
                await expect(incomplete(page)).toBeVisible();
                await expect(orphan(page)).toBeVisible();
                await expect(incomplete(page)).toContainText("Upload incomplete");
                await expect(orphan(page)).toContainText("created without its file");

                // Buttons and the dismiss control are at least 32 px; nothing overflows.
                await expectTargetSize(
                    orphan(page).getByRole("link", { name: "Upload files now" }),
                    32,
                    "Upload files now"
                );
                await expectTargetSize(
                    orphan(page).getByRole("button", { name: /^Delete empty/ }),
                    32,
                    "Delete empty"
                );
                // The dismiss control belongs to the Cloudscape Alert: it is 28 px wide, above the 24 px WCAG 2.2 minimum.
                await expectTargetSize(
                    incomplete(page).getByRole("button", { name: "Dismiss" }),
                    24,
                    "Dismiss"
                );
                await expectNoHorizontalOverflow(page);
                await expectNoSeriousA11yViolations(page, "[data-testid=notices]");
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-notices`);
            });
        }
    }
});

test.describe("Upload incomplete alert", () => {
    test.beforeEach(async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
    });

    const TEXT: Record<string, RegExp> = {
        CANCELLED: /was cancelled before it finished/,
        EXPIRED: /expired before it finished/,
        EXPIRING: /expired before it finished/,
        FAILED: /failed, so files may be missing/,
        COMPLETED_WITH_ERRORS: /finished with errors/,
    };
    for (const [status, text] of Object.entries(TEXT)) {
        test(`names a ${status} session`, async ({ page }) => {
            await open(page, { sessions: [session(status)], showOrphan: false });
            await expect(incomplete(page)).toContainText(text);
            await expect(incomplete(page)).toContainText("from the File Manager");
        });
    }

    for (const status of ["OPEN", "COMPLETING", "COMPLETED"]) {
        test(`shows nothing for a ${status} session`, async ({ page }) => {
            await open(page, { sessions: [session(status)], showOrphan: false });
            await expect(page.getByTestId("notices")).toBeVisible();
            await expect(incomplete(page)).toHaveCount(0);
        });
    }

    test("shows nothing without sessions, or with upload sessions off", async ({ page }) => {
        await open(page, { sessions: [], showOrphan: false });
        await expect(incomplete(page)).toHaveCount(0);
        const second = await page.context().newPage();
        await open(second, { features: [], sessions: [session("FAILED")], showOrphan: false });
        await expect(second.getByTestId("notices")).toBeVisible();
        await expect(incomplete(second)).toHaveCount(0);
        await second.close();
    });

    test("is dismissed once and stays dismissed after a reload", async ({ page }) => {
        await open(page, { sessions: [session("FAILED")], showOrphan: false });
        await incomplete(page).getByRole("button", { name: "Dismiss" }).click();
        await expect(incomplete(page)).toHaveCount(0);
        await page.reload();
        await expect(page.getByTestId("notices")).toBeVisible();
        await expect(incomplete(page)).toHaveCount(0);
        // Only the session id is stored, under the signed-in user (per-user key).
        const stored = await page.evaluate(() =>
            localStorage.getItem("vams.uploadIncomplete.dismissed.user-1")
        );
        expect(JSON.parse(stored!)).toEqual(["u-1"]);
    });

    test("goes away when files landed after the session ended", async ({ page }) => {
        await open(page, {
            sessions: [session("CANCELLED")],
            currentVersionAt: "2026-12-01T10:00:01Z",
            showOrphan: false,
        });
        await expect(page.getByTestId("notices")).toBeVisible();
        await expect(incomplete(page)).toHaveCount(0);
        const second = await page.context().newPage();
        await open(second, {
            sessions: [session("CANCELLED")],
            currentVersionAt: "2026-12-01T09:59:00Z",
            showOrphan: false,
        });
        await expect(incomplete(second)).toBeVisible();
        await second.close();
    });
});

test.describe("Asset created without its file", () => {
    test.beforeEach(async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
    });

    test("names the asset, the reason and the way on", async ({ page }) => {
        await open(page, { showIncomplete: false });
        await expect(orphan(page)).toContainText("Survey scan");
        await expect(orphan(page)).toContainText("the upload session could not be created.");
        await expect(orphan(page).getByRole("link", { name: "Upload files now" })).toHaveAttribute(
            "href",
            "#/databases/db-1/assets/asset-1/uploads"
        );
    });

    test("a role with the delete route can delete the empty asset after confirming", async ({
        page,
    }) => {
        await open(page, { showIncomplete: false });
        await orphan(page)
            .getByRole("button", { name: /^Delete empty/ })
            .click();
        await expect(orphan(page).getByRole("button", { name: "Confirm delete" })).toBeVisible();
        await orphan(page)
            .getByRole("button", { name: /^Keep / })
            .click();
        await expect(orphan(page).getByRole("button", { name: /^Delete empty/ })).toBeVisible();
        await orphan(page)
            .getByRole("button", { name: /^Delete empty/ })
            .click();
        await orphan(page).getByRole("button", { name: "Confirm delete" }).click();
        await expect(page.getByText(/was deleted\. Nothing was uploaded\./)).toBeVisible();
    });

    test("a role without the delete route is not offered the delete", async ({ page }) => {
        await open(page, { showIncomplete: false, apiRoutes: [] });
        await expect(orphan(page).getByRole("link", { name: "Upload files now" })).toBeVisible();
        await expect(orphan(page).getByRole("button", { name: /^Delete empty/ })).toHaveCount(0);
    });

    test("a refused delete says so and keeps the notice", async ({ page }) => {
        await open(page, {
            showIncomplete: false,
            deleteFails: "Not allowed to delete this asset",
        });
        await orphan(page)
            .getByRole("button", { name: /^Delete empty/ })
            .click();
        await orphan(page).getByRole("button", { name: "Confirm delete" }).click();
        await expect(orphan(page)).toContainText("Not allowed to delete this asset");
        await expect(orphan(page)).toBeVisible();
    });
});
