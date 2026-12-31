/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Continue after a reload (#1528, owner UAT): what runs right after the stored uploads load. An upload whose
 * saved files the browser still lets the site read continues on its own; uploads that need permission wait
 * for ONE "Allow access and continue" in the prompt at the top of the Transfers panel and page; uploads with
 * no saved files are told to choose them. Chromium and Firefox at 390 and 1440 px, light and dark.
 *
 * Harness only (`npx playwright test -c playwright.harness.config.ts`): the saved handles are in-memory fakes
 * whose answers the spec sets (`queryPermission` without a prompt, `requestPermission` from the click). The
 * live run with real handles is `transfers.handle-resume.spec.ts`. Opt-in: `E2E_SHOT_DIR` saves screenshots.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    expectNoHorizontalOverflow,
    expectNoSeriousA11yViolations,
    expectOnSpacingScale,
    expectTargetSize,
} from "./support/lookAndFeel";

const PANEL = "/e2e/harness/transfers.html";
const PAGE = "/e2e/harness/transfers-page.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/reload` : undefined;
const CONFIG = { features: ["UPLOADSESSIONS", "ZIPDOWNLOADS"], apiRoutes: [], webRoutes: [] };

async function open(page: Page, theme: "light" | "dark" = "light", url = PANEL) {
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), CONFIG);
    await page.goto(url);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

/**
 * Three uploads stopped by a reload: two with saved files that need permission (`prompt` without a click,
 * `granted` from it), one without saved files. Then the load-time step runs.
 */
async function seedAfterReload(page: Page, clickAnswer = "granted") {
    await page.evaluate(() =>
        (window as any).__harness.seed([
            { state: "needsFiles" },
            { state: "needsFiles" },
            { state: "needsFiles" },
        ])
    );
    const ids: string[] = await page.evaluate(() =>
        (window as any).__harness.states().map((s: any) => s.id)
    );
    for (const id of ids.slice(0, 2)) {
        await page.evaluate(
            ([i, answer]) =>
                (window as any).__harness.saveHandle(
                    i,
                    "/scans/cloud.laz",
                    answer,
                    false,
                    "prompt"
                ),
            [id, clickAnswer] as const
        );
    }
    await page.evaluate(() => (window as any).__harness.reloadResume());
    return ids;
}

const openPanel = async (page: Page) => {
    await page.evaluate(() => (window as any).__harness.setOpen(true));
    const panel = page.getByTestId("transfer-panel");
    await expect(panel).toBeVisible();
    return panel;
};

async function shot(page: Page, name: string, locator?: ReturnType<Page["getByTestId"]>) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    const file = path.join(SHOT_DIR, `${name}.png`);
    if (locator) await locator.screenshot({ path: file });
    else await page.screenshot({ path: file, fullPage: true });
}

test.describe("Reload prompt look and feel", () => {
    for (const viewport of [
        { name: "390", width: 390, height: 844 },
        { name: "1440", width: 1440, height: 900 },
    ]) {
        for (const theme of ["light", "dark"] as const) {
            test(`panel prompt at ${viewport.name}px, ${theme}`, async ({ page }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                await seedAfterReload(page);
                const panel = await openPanel(page);
                const banner = panel.getByTestId("reload-resume-banner");
                await expect(banner).toBeVisible();
                await expect(panel).toContainText("3 uploads stopped when the page reloaded");
                await expect(banner).toContainText("Allow access once");
                await expect(banner).toContainText("Choose files to continue");
                const button = page.getByTestId("reload-allow-access");
                await expectTargetSize(button, 32, "Allow access in the prompt");
                await expectOnSpacingScale(banner, "reload prompt");
                await expectNoHorizontalOverflow(page, panel);
                await expectNoSeriousA11yViolations(page, "[data-testid=transfer-panel]");
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-panel`, panel);
            });
        }
    }

    test("page prompt at 1440px", async ({ page }, info) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page, "light", PAGE);
        await seedAfterReload(page);
        const banner = page.getByTestId("reload-resume-banner");
        await expect(banner).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `${info.project.name}-1440-page`);
    });
});

test.describe("Reload prompt function", () => {
    test.beforeEach(async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
    });

    test("one click allows access for every saved upload; the rest still ask for files", async ({
        page,
    }) => {
        await seedAfterReload(page);
        await openPanel(page);
        expect(
            await page.evaluate(() => (window as any).__harness.handleCalls.requestPermission)
        ).toBe(0);
        await page.getByTestId("reload-allow-access").click();
        await expect
            .poll(() =>
                page.evaluate(() => (window as any).__harness.handleCalls.requestPermission)
            )
            .toBe(2);
        // The two saved uploads left Needs files; the third still waits, and the prompt says only that.
        await expect(
            page.locator('[data-testid="transfer-row"][data-transfer-state="needsFiles"]')
        ).toHaveCount(1);
        await expect(page.getByTestId("transfer-panel")).toContainText(
            "1 upload stopped when the page reloaded"
        );
        await expect(page.getByTestId("reload-allow-access")).toHaveCount(0);
        await expect(
            page.getByRole("button", { name: "Choose files to continue" }).first()
        ).toBeVisible();
    });

    test("a refused permission keeps the prompt and says why", async ({ page }) => {
        await seedAfterReload(page, "denied");
        await openPanel(page);
        await page.getByTestId("reload-allow-access").click();
        await expect(page.getByTestId("reload-resume-banner")).toContainText(
            "Access was not allowed"
        );
        await expect(page.getByTestId("reload-allow-access")).toBeVisible();
    });

    test("a saved upload the browser still lets the site read continues with no prompt", async ({
        page,
    }) => {
        await page.evaluate(() => (window as any).__harness.seed([{ state: "needsFiles" }]));
        const id: string = await page.evaluate(() => (window as any).__harness.states()[0].id);
        await page.evaluate(
            (i) => (window as any).__harness.saveHandle(i, "/scans/cloud.laz", "granted"),
            id
        );
        await page.evaluate(() => (window as any).__harness.reloadResume());
        await openPanel(page);
        await expect(page.getByTestId("reload-resume-banner")).toHaveCount(0);
        await expect(
            page.locator('[data-testid="transfer-row"][data-transfer-state="needsFiles"]')
        ).toHaveCount(0);
        expect(
            await page.evaluate(() => (window as any).__harness.handleCalls.requestPermission)
        ).toBe(0);
    });

    test("closing the prompt leaves each row's own action", async ({ page }) => {
        await seedAfterReload(page);
        await openPanel(page);
        await page.getByRole("button", { name: "Close this message" }).click();
        await expect(page.getByTestId("reload-resume-banner")).toHaveCount(0);
        await expect(page.getByRole("button", { name: "Allow access and continue" })).toHaveCount(
            2
        );
    });
});
