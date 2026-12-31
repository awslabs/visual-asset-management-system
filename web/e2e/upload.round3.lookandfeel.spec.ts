/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Create Asset and Add Files, owner UAT round 3 (#1528, 2026-12-31). The drop area fills its box; "How to
 * add this folder" (the choice shown for a single folder) is a separate box to the right of the drop area
 * when the files box has room (1440 px here), under it at full width otherwise, and absent with no folder; "How files are added" stays the one right-side
 * panel; on Add Files the destination folder sits in the same box as the file selection, above it. At
 * 1440, 1024 and 390 px, light and dark. Harness only: `npx playwright test -c playwright.harness.config.ts`.
 * The folder is made on the fly in the test's output folder, so the spec needs no files outside the repo.
 * Opt-in: `E2E_SHOT_DIR` saves screenshots.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import { expectNoHorizontalOverflow, expectNoSeriousA11yViolations } from "./support/lookAndFeel";

const WIZARD = "/e2e/harness/upload-wizard.html#/upload/db-1";
const FORM = "/e2e/harness/upload-form.html#/databases/db-1/assets/asset-1/uploads?folder=%2F";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/round3` : undefined;
const CONFIG = { features: ["UPLOADSESSIONS"], apiRoutes: ["POST /uploads"], webRoutes: [] };
const VIEWPORTS = [
    { name: "1440", width: 1440, height: 1000 },
    { name: "1024", width: 1024, height: 1000 },
    { name: "390", width: 390, height: 900 },
];

async function open(page: Page, url: string, theme: "light" | "dark") {
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), CONFIG);
    await page.goto(url);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

async function shot(page: Page, name: string) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`), fullPage: true });
}

/** A small folder with two files, made in this test's own output folder. */
function makeFolder(dir: string): string {
    const root = path.join(dir, "scan-pack");
    fs.mkdirSync(path.join(root, "parts"), { recursive: true });
    fs.writeFileSync(path.join(root, "scene.usda"), "#usda 1.0\n");
    fs.writeFileSync(path.join(root, "parts", "pallet.usda"), "#usda 1.0\n");
    return root;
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

async function openPage(page: Page, kind: "wizard" | "form", theme: "light" | "dark") {
    if (kind === "wizard") {
        await open(page, WIZARD, theme);
        await toFileStep(page);
    } else {
        await open(page, FORM, theme);
        await expect(page.getByTestId("file-selection")).toBeVisible();
    }
}

const box = async (page: Page, testId: string) => (await page.getByTestId(testId).boundingBox())!;

/** The drop area fills the width of the place it sits in (no space left to its right). */
async function expectDropFillsItsColumn(page: Page) {
    const zone = await box(page, "upload-drop-zone");
    const column = await box(page, "file-picker-main");
    expect(Math.abs(zone.x + zone.width - (column.x + column.width))).toBeLessThan(2);
    expect(Math.abs(zone.x - column.x)).toBeLessThan(2);
}

async function expectLayout(page: Page, width: number, folderShown: boolean) {
    const panel = await box(page, "file-picker-panel");
    const how = await box(page, "how-added-panel");
    // "How files are added" is the right-side panel from 1024 px and stacks under the files box below.
    if (width >= 1024) expect(how.x).toBeGreaterThan(panel.x + panel.width - 1);
    else expect(how.y).toBeGreaterThan(panel.y + panel.height - 1);
    await expectDropFillsItsColumn(page);
    const folder = page.getByTestId("folder-choice-panel");
    const main = await box(page, "file-picker-main");
    if (!folderShown) {
        await expect(folder).toBeHidden();
        // Without the folder box the drop area's column takes the whole files box (less its padding).
        expect(panel.x + panel.width - (main.x + main.width)).toBeLessThan(20);
        return;
    }
    await expect(folder).toBeVisible();
    await expect(folder.getByText("How to add this folder")).toBeVisible();
    // The folder box is inside the files box, not in the right-side panel.
    await expect(
        page.getByTestId("how-added-panel").getByText("How to add this folder")
    ).toHaveCount(0);
    const f = await box(page, "folder-choice-panel");
    expect(f.x).toBeGreaterThanOrEqual(panel.x);
    expect(f.x + f.width).toBeLessThanOrEqual(panel.x + panel.width + 1);
    if (width >= 1440) {
        // Same row: to the right of the drop area (the files box has room for both).
        expect(f.x).toBeGreaterThan(main.x + main.width - 1);
        expect(Math.abs(f.y - main.y)).toBeLessThan(2);
    } else {
        // Not enough room beside the drop area: the box wraps under it, at the full width.
        expect(f.y).toBeGreaterThan(main.y + main.height - 1);
        expect(Math.abs(f.width - main.width)).toBeLessThan(2);
    }
}

for (const viewport of VIEWPORTS) {
    for (const theme of ["light", "dark"] as const) {
        test.describe(`round 3 at ${viewport.name}px, ${theme}`, () => {
            test.use({ viewport: { width: viewport.width, height: viewport.height } });

            for (const kind of ["wizard", "form"] as const) {
                const label = kind === "wizard" ? "Create Asset" : "Add Files";

                test(`${label}: with no folder the drop area fills the files box`, async ({
                    page,
                }) => {
                    await openPage(page, kind, theme);
                    await shot(page, `${kind}-${viewport.name}-${theme}-empty`);
                    await expectLayout(page, viewport.width, false);
                    await expectNoHorizontalOverflow(page);
                    if (kind === "form") {
                        // The destination folder is in the files box, above the drop area; the asset
                        // details box stays apart, above the files box.
                        const panel = page.getByTestId("file-picker-panel");
                        const destination = panel.getByRole("textbox", {
                            name: "Destination folder",
                        });
                        await expect(destination).toBeVisible();
                        await expect(
                            page.getByRole("textbox", { name: "Destination folder" })
                        ).toHaveCount(1);
                        const dest = (await destination.boundingBox())!;
                        const zone = await box(page, "upload-drop-zone");
                        expect(dest.y + dest.height).toBeLessThanOrEqual(zone.y);
                        const details = await box(page, "add-files-asset-details");
                        expect(details.y + details.height).toBeLessThanOrEqual(
                            (await panel.boundingBox())!.y
                        );
                    }
                });

                test(`${label}: a single folder shows its own box beside the drop area`, async ({
                    page,
                }, info) => {
                    await openPage(page, kind, theme);
                    await page
                        .getByTestId("upload-folder-input")
                        .setInputFiles(makeFolder(info.outputDir));
                    await expect(page.getByText("How to add this folder")).toBeVisible();
                    await shot(page, `${kind}-${viewport.name}-${theme}-folder`);
                    await expectLayout(page, viewport.width, true);
                    await expectNoHorizontalOverflow(page);
                    await expectNoSeriousA11yViolations(page, "[data-testid=file-selection]");
                    // The choice still works where it now sits.
                    const folderBox = page.getByTestId("folder-choice-panel");
                    await folderBox.getByText("Upload folder", { exact: true }).click();
                    await expect(folderBox.locator('input[value="keepName"]')).toBeChecked();
                });
            }
        });
    }
}
