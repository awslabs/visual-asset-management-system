/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Resume after a reload (#2932, part of #1528): the "Allow access and continue" action of a transfer
 * that needs its files, its denied and stale answers, and the "Close your other VAMS tabs" notice, in
 * the Transfers panel and on the Transfers page. Chromium and Firefox at 390, 768 and 1440 px, light
 * and dark.
 *
 * It runs on the Vite harness pages with `npx playwright test -c playwright.harness.config.ts`: the
 * saved file handles are fakes in memory (a real handle needs the browser's picker), and the
 * permission answer is what the spec says. No deployment, sign-in or data. The live run is
 * `transfers.handle-resume.spec.ts`. Opt-in variable: `E2E_SHOT_DIR` saves screenshots.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    TYPE,
    expectHeightBetween,
    expectNoHorizontalOverflow,
    expectNoSeriousA11yViolations,
    expectSingleLine,
    expectTargetSize,
    expectTextScale,
} from "./support/lookAndFeel";

const PANEL = "/e2e/harness/transfers.html";
const PAGE = "/e2e/harness/transfers-page.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/2932` : undefined;
const VIEWPORTS = [
    { name: "390", width: 390, height: 844 },
    { name: "768", width: 768, height: 1024 },
    { name: "1440", width: 1440, height: 900 },
] as const;
const THEMES = ["light", "dark"] as const;
const CONFIG = { features: ["UPLOADSESSIONS", "ZIPDOWNLOADS"], apiRoutes: [], webRoutes: [] };

async function open(page: Page, theme: "light" | "dark", url = PANEL) {
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), CONFIG);
    await page.goto(url);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

/** One needs-files transfer, optionally with a saved fake handle. Returns its id. */
async function seedNeedsFiles(page: Page, handle?: { permission?: string; gone?: boolean }) {
    await page.evaluate(() => (window as any).__harness.seed([{ state: "needsFiles" }]));
    const id: string = await page.evaluate(() => (window as any).__harness.states()[0].id);
    if (handle) {
        await page.evaluate(
            ([i, h]) =>
                (window as any).__harness.saveHandle(
                    i,
                    "/scans/cloud.laz",
                    (h as any).permission,
                    (h as any).gone
                ),
            [id, handle] as const
        );
    }
    return id;
}

const openPanel = async (page: Page) => {
    await page.evaluate(() => (window as any).__harness.setOpen(true));
    const panel = page.getByTestId("transfer-panel");
    await expect(panel).toBeVisible();
    return panel;
};
const row = (page: Page) =>
    page.locator('[data-testid="transfer-row"][data-transfer-state="needsFiles"]');
const allow = (page: Page) => page.getByRole("button", { name: "Allow access and continue" });

async function shot(page: Page, name: string, locator?: ReturnType<Page["getByTestId"]>) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    const file = path.join(SHOT_DIR, `${name}.png`);
    if (locator) await locator.screenshot({ path: file });
    else await page.screenshot({ path: file, fullPage: true });
}

test.describe("Resume prompts look and feel", () => {
    for (const viewport of VIEWPORTS) {
        for (const theme of THEMES) {
            test(`saved access, denied and blocked-storage notice at ${viewport.name}px, ${theme}`, async ({
                page,
            }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                await seedNeedsFiles(page, { permission: "denied" });
                await page.evaluate(() => (window as any).__harness.setStorageBlocked(true));
                const panel = await openPanel(page);

                // The notice: a polite status, in the Callout style, on the scale.
                const notice = panel.getByTestId("transfer-storage-blocked");
                await expect(notice).toBeVisible();
                await expect(notice).toHaveAttribute("role", "status");
                await expect(notice).toContainText("Close your other VAMS tabs");
                await expectTextScale(notice.locator("p").first(), TYPE.rowTitle);

                // The row: Allow access is the main action, two icon buttons at most.
                await expect(allow(page)).toBeVisible();
                await expect(row(page).locator("button:not([data-action=more])")).toHaveCount(1);
                await expectTargetSize(allow(page), 32, "Allow access");
                await expectSingleLine(row(page).getByTestId("transfer-state-pill"), "pill");
                await expectHeightBetween(row(page), 80, 130, "needs-files row with saved access");
                await expect(row(page)).toContainText("allow access to continue the upload");

                // Denied: the note names the next step and is announced politely.
                await allow(page).click();
                const note = page.getByTestId("transfer-saved-note");
                await expect(note).toContainText("Access was not allowed");
                await expect(note).toHaveAttribute("aria-live", "polite");
                await expectTextScale(note, TYPE.caption);

                await expectNoHorizontalOverflow(page, panel);
                await expectNoSeriousA11yViolations(page, "[data-testid=transfer-panel]");
                await shot(
                    page,
                    `${info.project.name}-${viewport.name}-${theme}-panel-denied`,
                    panel
                );
            });
        }
    }
});

test.describe("Resume prompts function", () => {
    test.beforeEach(async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
    });

    test("without a saved handle the row asks to choose the files again", async ({ page }) => {
        await open(page, "light");
        await seedNeedsFiles(page);
        await openPanel(page);
        await expect(allow(page)).toHaveCount(0);
        await expect(row(page).getByRole("button", { name: "Choose files" })).toBeVisible();
        await expect(row(page)).toContainText("Choose the same files again to continue");
    });

    test("with a saved handle, choosing the files again moves into the menu", async ({ page }) => {
        await open(page, "light");
        await seedNeedsFiles(page, { permission: "granted" });
        await openPanel(page);
        await expect(allow(page)).toBeVisible();
        await expect(row(page).getByRole("button", { name: "Choose files" })).toHaveCount(0);
        await row(page)
            .getByRole("button", { name: /^More actions for / })
            .click();
        await expect(page.getByRole("menuitem")).toHaveText([
            "Choose files",
            "Choose a folder",
            "Cancel",
        ]);
    });

    test("granted: the click asks the browser for access and reads the saved files", async ({
        page,
    }) => {
        await open(page, "light");
        await seedNeedsFiles(page, { permission: "granted" });
        await openPanel(page);
        await allow(page).click();
        await expect
            .poll(() => page.evaluate(() => (window as any).__harness.handleCalls.getFile))
            .toBeGreaterThan(0);
        const calls = await page.evaluate(() => (window as any).__harness.handleCalls);
        expect(calls.requestPermission).toBeGreaterThan(0);
    });

    test("denied: says so and keeps the other ways in", async ({ page }) => {
        await open(page, "light");
        await seedNeedsFiles(page, { permission: "denied" });
        await openPanel(page);
        await allow(page).click();
        await expect(page.getByTestId("transfer-saved-note")).toContainText(
            "Access was not allowed"
        );
        await expect(allow(page)).toBeVisible();
        await row(page)
            .getByRole("button", { name: /^More actions for / })
            .click();
        await expect(page.getByRole("menuitem", { name: "Choose files" })).toBeVisible();
    });

    test("stale: forgets the handle and falls back to Choose files", async ({ page }) => {
        await open(page, "light");
        await seedNeedsFiles(page, { permission: "granted", gone: true });
        await openPanel(page);
        await allow(page).click();
        await expect(page.getByTestId("transfer-saved-note")).toContainText("could not be opened");
        await expect(allow(page)).toHaveCount(0);
        await expect(row(page).getByRole("button", { name: "Choose files" })).toBeVisible();
        expect(await page.evaluate(() => (window as any).__harness.handleRecords())).toBe(0);
    });

    test("the blocked-storage notice shows while blocked and goes when cleared, panel and page", async ({
        page,
    }) => {
        await open(page, "light");
        await seedNeedsFiles(page);
        await openPanel(page);
        await expect(page.getByTestId("transfer-storage-blocked")).toHaveCount(0);
        await page.evaluate(() => (window as any).__harness.setStorageBlocked(true));
        await expect(page.getByTestId("transfer-storage-blocked")).toBeVisible();
        await page.evaluate(() => (window as any).__harness.setStorageBlocked(false));
        await expect(page.getByTestId("transfer-storage-blocked")).toHaveCount(0);

        const second = await page.context().newPage();
        await second.setViewportSize({ width: 390, height: 844 });
        await open(second, "dark", PAGE);
        await seedNeedsFiles(second, { permission: "granted" });
        // The rows read the saved handle when they mount: show them again after saving it.
        await second.getByRole("tab", { name: "Downloads" }).click();
        await second.getByRole("tab", { name: "Uploads" }).click();
        await second.evaluate(() => (window as any).__harness.setStorageBlocked(true));
        const notice = second.getByTestId("transfer-storage-blocked");
        await expect(notice).toBeVisible();
        await expect(
            second.getByRole("button", { name: "Allow access and continue" })
        ).toBeVisible();
        await expectNoHorizontalOverflow(second);
        await expectNoSeriousA11yViolations(second, "[data-testid=transfers-page]");
        await shot(second, "page-390-dark-blocked");
        await second.close();
    });
});
