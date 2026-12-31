/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Create Asset, owner UAT round 2 (#1528, 2026-12-31): the step name "Select Files to Upload", "How files are
 * added" as a side panel from 1024 px (under the picker below it), and the Review step's own action row at the
 * top with the final Create and Upload button (no second set in the wizard footer). 1440 and 390 px, light and
 * dark. Harness only: `npx playwright test -c playwright.harness.config.ts`. Opt-in: `E2E_SHOT_DIR`.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import { expectNoHorizontalOverflow, expectNoSeriousA11yViolations } from "./support/lookAndFeel";

const URL = "/e2e/harness/upload-wizard.html#/upload/db-1";
const SHOT_DIR = process.env.E2E_SHOT_DIR
    ? `${process.env.E2E_SHOT_DIR}/upload-wizard-r2`
    : undefined;
const CONFIG = { features: ["UPLOADSESSIONS"], apiRoutes: ["POST /uploads"], webRoutes: [] };

async function open(page: Page, theme: "light" | "dark") {
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), CONFIG);
    await page.goto(URL);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

async function shot(page: Page, name: string) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`), fullPage: true });
}

async function toFileStep(page: Page) {
    await page.getByTestId("assetid-input").locator("input").fill("Survey scan");
    await page.getByTestId("asset-description-textarea").locator("textarea").fill("A survey");
    const next = page.getByTestId("upload-action-primary");
    for (const marker of [
        page.getByRole("button", { name: "Add Row" }).first(),
        page.getByText("Related Assets", { exact: true }),
        page.getByTestId("file-selection"),
    ]) {
        await expect(async () => {
            if (!(await marker.isVisible())) await next.click();
            await expect(marker).toBeVisible({ timeout: 3_000 });
        }).toPass({ timeout: 30_000 });
    }
}

for (const viewport of [
    { name: "1440", width: 1440, height: 900 },
    { name: "390", width: 390, height: 844 },
]) {
    for (const theme of ["light", "dark"] as const) {
        test.describe(`round 2 at ${viewport.name}px, ${theme}`, () => {
            test("step name, side panel and review action row", async ({ page }) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                await toFileStep(page);
                if (viewport.width >= 1024) {
                    await expect(
                        page.getByText("Select Files to Upload", { exact: true }).first()
                    ).toBeVisible();
                }
                await expect(page.getByText("Select Files to upload", { exact: true })).toHaveCount(
                    0
                );
                // "How files are added": beside the picker from 1024 px, under it below.
                const picker = (await page.getByTestId("file-picker-panel").boundingBox())!;
                const panel = (await page.getByTestId("how-added-panel").boundingBox())!;
                if (viewport.width >= 1024) {
                    expect(panel.x).toBeGreaterThan(picker.x + picker.width - 1);
                    expect(Math.abs(panel.y - picker.y)).toBeLessThan(2);
                } else {
                    expect(panel.y).toBeGreaterThan(picker.y + picker.height - 1);
                    expect(Math.abs(panel.x - picker.x)).toBeLessThan(2);
                }
                await expectNoHorizontalOverflow(page);
                await shot(page, `${viewport.name}-${theme}-file-step`);

                await page.getByTestId("upload-action-primary").click();
                await expect(page.getByTestId("upload-review")).toBeVisible();
                // One row at the top: Cancel, Previous, Create and Upload Asset; nothing in the footer.
                const bar = page.getByTestId("upload-action-bar");
                await expect(bar).toHaveCount(1);
                const labels = await bar
                    .getByRole("button")
                    .evaluateAll((els) => els.map((e) => e.textContent?.trim()));
                expect(labels).toEqual(["Cancel", "Previous", "Create and Upload Asset"]);
                await expect(
                    page.getByRole("button", { name: "Create and Upload Asset", exact: true })
                ).toHaveCount(1);
                const barBox = (await bar.boundingBox())!;
                const sections = (await page.getByTestId("review-details").boundingBox())!;
                expect(barBox.y).toBeLessThan(sections.y);
                await expectNoHorizontalOverflow(page);
                await expectNoSeriousA11yViolations(page);
                await shot(page, `${viewport.name}-${theme}-review`);

                await page.getByTestId("upload-action-previous").click();
                await expect(page.getByTestId("file-selection")).toBeVisible();
            });
        });
    }
}

test("Create and Upload Asset in the review row submits the wizard", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await open(page, "light");
    await toFileStep(page);
    await page.getByTestId("upload-action-primary").click();
    await expect(page.getByTestId("upload-review")).toBeVisible();
    await page.getByTestId("upload-action-primary").click();
    // The wizard is replaced by the upload progress, as when the footer button was used.
    await expect(page.getByTestId("upload-review")).toHaveCount(0, { timeout: 15_000 });
});
