/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The reserved-folder notice of an upload row (#1528): files stored in folders named like VAMS system data
 * (pipeline, preview, workspace ...) are listed as stored but not indexed or auto-processed, with the full
 * list in the shared dialog. The notice is information, not an error, and stays after a reload because the
 * server keeps it on the file row. Light and dark at 1440 and 390 px; Chromium, Firefox and WebKit.
 *
 * Harness only (`npx playwright test -c playwright.harness.config.ts`), on `e2e/harness/transfers.html`: the
 * in-memory session server answers registration with the notices the real API returns. No deployment.
 * Opt-in: `E2E_SHOT_DIR` saves screenshots.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    expectNoHorizontalOverflow,
    expectNoSeriousA11yViolations,
    expectOnSpacingScale,
} from "./support/lookAndFeel";

const URL = "/e2e/harness/transfers.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/reserved` : undefined;

async function open(page: Page, theme: "light" | "dark" = "light") {
    await page.goto(URL);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
    await page.evaluate(() => (window as any).__harness.setOpen(true));
    await expect(page.getByTestId("transfer-panel")).toBeVisible();
}

async function uploadTree(page: Page) {
    await page.evaluate(() =>
        (window as any).__harness.enqueue("Source tree", [
            { name: "src/pipeline/pipeline.py", sizeMb: 1 },
            { name: "src/pipeline/steps.py", sizeMb: 1 },
            { name: "docs/preview/cover.png", sizeMb: 1 },
            { name: "src/main.py", sizeMb: 1 },
        ])
    );
    const row = page.getByTestId("transfer-row");
    await expect(row).toHaveAttribute("data-transfer-state", "succeeded", { timeout: 30_000 });
    return row;
}

test.describe("Reserved-folder notice", () => {
    for (const viewport of [
        { name: "1440", width: 1440, height: 900 },
        { name: "390", width: 390, height: 844 },
    ]) {
        for (const theme of ["light", "dark"] as const) {
            test(`row and list at ${viewport.name}px, ${theme}`, async ({ page }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                const row = await uploadTree(page);
                const notice = row.getByTestId("transfer-reserved-notice");
                await expect(notice).toContainText(
                    "3 files are in folders named pipeline / preview (reserved for system data)"
                );
                // Information, not an error: the upload succeeded and the row has no failed files.
                await expect(row.getByTestId("transfer-failed-file")).toHaveCount(0);
                await expectOnSpacingScale(notice, "reserved-folder notice");
                await expectNoHorizontalOverflow(page, page.getByTestId("transfer-panel"));
                await row.getByTestId("reserved-files-show-all").click();
                const dialog = page.getByTestId("failed-files-dialog");
                await expect(page.getByRole("dialog")).toContainText(
                    "Files in folders reserved for system data"
                );
                await expect(page.getByTestId("failed-files-count")).toHaveText("3 files");
                await expect(dialog).toContainText("src/pipeline/pipeline.py");
                await expect(dialog).not.toContainText("src/main.py");
                await expectNoSeriousA11yViolations(page, '[role="dialog"]');
                if (SHOT_DIR) {
                    fs.mkdirSync(SHOT_DIR, { recursive: true });
                    await page.screenshot({
                        path: path.join(
                            SHOT_DIR,
                            `${info.project.name}-${viewport.name}-${theme}.png`
                        ),
                    });
                }
            });
        }
    }

    test("an upload without such folders shows no notice", async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
        await page.evaluate(() =>
            (window as any).__harness.enqueue("Plain", [{ name: "a.bin", sizeMb: 1 }])
        );
        const row = page.getByTestId("transfer-row");
        await expect(row).toHaveAttribute("data-transfer-state", "succeeded", { timeout: 30_000 });
        await expect(row.getByTestId("transfer-reserved-notice")).toHaveCount(0);
    });
});
