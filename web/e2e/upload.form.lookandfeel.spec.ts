/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Add Files form and the File Manager's drop to upload (#1528, owner UAT): the "How files are added"
 * choice (session by default, kept per user), the action row above the file list (it keeps its place as
 * files are added, with the count and size), and dropping files on a folder row, a file row or the empty tree to
 * open the form prefilled, plus the folder row's "Upload to this folder" menu. Light and dark at 1440 and
 * 390 px.
 *
 * Harness only (`npx playwright test -c playwright.harness.config.ts`): `e2e/harness/upload-form.html`
 * mounts the real form and the real File Manager tree; the API answers come from the harness stub and the
 * spec's `__harnessConfig`. Files are made in the page from small in-memory buffers (no file from outside
 * the repo). A folder drop cannot be synthesized by Playwright (a page cannot build a directory entry); the
 * recursive read is covered by the jest tests of uploadPaths.ts and uploadDrop.test.tsx. The live run on a
 * deployment is asset.upload.spec.ts. Opt-in: `E2E_SHOT_DIR` saves screenshots.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    expectNoHorizontalOverflow,
    expectNoSeriousA11yViolations,
    expectOnSpacingScale,
} from "./support/lookAndFeel";

const URL = "/e2e/harness/upload-form.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/upload-form` : undefined;
const FORM = "#/databases/db-1/assets/asset-1/uploads?folder=%2F";
const ALLOWED = { features: ["UPLOADSESSIONS"], apiRoutes: ["POST /uploads"], webRoutes: [] };

async function open(page: Page, hash: string, theme: "light" | "dark" = "light", config = ALLOWED) {
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), config);
    await page.goto(`${URL}${hash}`);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

async function addFiles(page: Page, count: number, from = 0) {
    const files = Array.from({ length: count }, (_, i) => ({
        name: `part-${String(i + from).padStart(3, "0")}.bin`,
        mimeType: "application/octet-stream",
        buffer: Buffer.from(`content ${i}`),
    }));
    await page.getByTestId("upload-files-input").setInputFiles(files);
}

async function shot(page: Page, name: string) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`) });
}

/** Drops in-memory files on `selector` the way the browser delivers a drop from the computer. */
async function dropFiles(page: Page, selector: string, names: string[]) {
    await page.evaluate(
        ([sel, list]) => {
            const target = document.querySelector(sel as string)!;
            const data = new DataTransfer();
            for (const name of list as string[]) data.items.add(new File([`x ${name}`], name));
            for (const type of ["dragenter", "dragover", "drop"]) {
                target.dispatchEvent(
                    new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: data })
                );
            }
        },
        [selector, names] as const
    );
}

test.describe("Add Files form look and feel", () => {
    for (const viewport of [
        { name: "1440", width: 1440, height: 900 },
        { name: "390", width: 390, height: 844 },
    ]) {
        for (const theme of ["light", "dark"] as const) {
            test(`choice and action row at ${viewport.name}px, ${theme}`, async ({
                page,
            }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, FORM, theme);
                const choice = page.getByTestId("completion-mode-choice");
                await expect(choice).toBeVisible();
                await expect(
                    page.getByRole("radio", { name: /Use an upload session/ })
                ).toBeChecked();
                await addFiles(page, 60);
                const bar = page.getByTestId("upload-action-bar");
                await expect(page.getByTestId("upload-action-summary")).toContainText("60 files");
                // A long selection starts collapsed (the summary stays); open the list to measure.
                await expect(page.getByTestId("selected-files-toggle")).toHaveAttribute(
                    "aria-expanded",
                    "false"
                );
                await page.getByTestId("selected-files-toggle").click();
                // The row sits above the list.
                const barBox = await bar.boundingBox();
                const listBox = await page.getByText("part-000.bin").first().boundingBox();
                expect(barBox!.y).toBeLessThan(listBox!.y);
                await expectOnSpacingScale(bar, "upload action row");
                await expectNoHorizontalOverflow(page);
                await expectNoSeriousA11yViolations(page, "[data-testid=upload-action-bar]");
                await expectNoSeriousA11yViolations(page, "[data-testid=completion-mode-choice]");
                // Adding more files grows the list below the row; the row does not move.
                await addFiles(page, 40, 60);
                await expect(page.getByTestId("upload-action-summary")).toContainText("100 files");
                const after = await bar.boundingBox();
                expect(Math.abs(after!.y - barBox!.y)).toBeLessThan(2);
                await shot(page, `${info.project.name}-${viewport.name}-${theme}`);
            });
        }
    }
});

test.describe("Add Files form function", () => {
    test.beforeEach(async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
    });

    test("asset details are a box of their own; the destination folder is in the files box, above the drop area", async ({
        page,
    }) => {
        await open(page, FORM);
        const details = page.getByTestId("add-files-asset-details");
        const destination = page.getByTestId("add-files-destination");
        const filesBox = page.getByTestId("file-picker-panel");
        await expect(details).toBeVisible();
        // Round 3 (owner UAT 2026-12-31): the destination sits in the files box, above the drop area.
        await expect(filesBox.getByTestId("add-files-destination")).toHaveCount(1);
        const [d, f, z] = [
            (await details.boundingBox())!,
            (await destination.boundingBox())!,
            (await page.getByTestId("upload-drop-zone").boundingBox())!,
        ];
        expect(d.y + d.height).toBeLessThanOrEqual(f.y + 1);
        expect(f.y + f.height).toBeLessThanOrEqual(z.y + 1);
        // The destination shows once, in its own box (owner UAT round 8): not in the asset details.
        await expect(details.getByText("Destination", { exact: true })).toHaveCount(0);
        await expect(page.getByText("Destination folder", { exact: true })).toHaveCount(1);
        await expect(page.getByRole("textbox", { name: "Destination folder" })).toHaveCount(1);
        await expect(page.getByText("Destination", { exact: true })).toHaveCount(0);
        // The box has a visible border, like the wizard's sections.
        const border = await details
            .locator("section")
            .evaluate((el) => getComputedStyle(el).borderTopWidth);
        expect(border).toBe("1px");
        // "How files are added" sits beside the picker at this width.
        const picker = (await page.getByTestId("file-picker-panel").boundingBox())!;
        const how = (await page.getByTestId("how-added-panel").boundingBox())!;
        expect(how.x).toBeGreaterThan(picker.x + picker.width - 1);
        await shot(page, "add-files-1440-light-round2");
        // At 390 px the boxes stack the same way and the destination still shows once.
        await page.setViewportSize({ width: 390, height: 844 });
        await expect(page.getByText("Destination folder", { exact: true })).toHaveCount(1);
        await expect(page.getByText("Destination", { exact: true })).toHaveCount(0);
        const narrowDetails = (await details.boundingBox())!;
        const narrowDestination = (await destination.boundingBox())!;
        expect(narrowDetails.y + narrowDetails.height).toBeLessThanOrEqual(narrowDestination.y + 1);
        await expectNoHorizontalOverflow(page);
        await shot(page, "add-files-390-light-round2");
    });

    test("the choice is kept for the user", async ({ page }) => {
        await open(page, FORM);
        await page.getByRole("radio", { name: /as it finishes/ }).check();
        await page.reload();
        await expect(page.getByRole("radio", { name: /as it finishes/ })).toBeChecked();
    });

    test("Finalize and Upload is off with the reason until files are added", async ({ page }) => {
        await open(page, FORM);
        const upload = page
            .getByTestId("upload-action-bar")
            .getByRole("button", { name: "Finalize and Upload" });
        await expect(upload).toBeDisabled();
        await expect(page.getByTestId("upload-action-bar")).toContainText("Please select");
        await addFiles(page, 2);
        await expect(upload).toBeEnabled();
    });
});

test.describe("Drop on the File Manager", () => {
    test.beforeEach(async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
    });

    test("a drop on a folder row opens Add Files with the folder and the files, and uploads nothing", async ({
        page,
    }) => {
        await open(page, "#/files");
        const row = page.locator('[data-drop-folder="/scans/"]').first();
        await expect(row).toBeVisible();
        await dropFiles(page, '[data-drop-folder="/scans/"]', ["a.laz", "b.laz"]);
        await expect(page).toHaveURL(/uploads\?folder=%2Fscans%2F/);
        await expect(page.getByTestId("upload-action-summary")).toContainText("2 files");
        const calls: any[] = await page.evaluate(() => (window as any).__harness.apiCalls ?? []);
        expect(calls.some((c) => c.method === "POST" && /uploads/.test(c.path))).toBe(false);
    });

    test("a drop on a file row goes to its folder; the empty area goes to the root", async ({
        page,
    }) => {
        await open(page, "#/files");
        // The cloud.laz row is a file in /scans/: its drop lands in /scans/.
        await page.evaluate(() => {
            const row = Array.from(document.querySelectorAll(".tree-item-content")).find((el) =>
                el.textContent?.includes("cloud.laz")
            )!;
            row.setAttribute("data-test-row", "cloud");
        });
        await dropFiles(page, '[data-test-row="cloud"]', ["c.laz"]);
        await expect(page).toHaveURL(/uploads\?folder=%2Fscans%2F/);
        await page.goBack();
        await expect(page.getByTestId("file-tree-drop-area")).toBeVisible();
        await dropFiles(page, '[data-testid="file-tree-drop-area"]', ["root.txt"]);
        await expect(page).toHaveURL(/uploads\?folder=%2F$/);
        await expect(page.getByTestId("upload-action-summary")).toContainText("1 file");
    });

    test("the folder row menu opens the form for that folder", async ({ page }) => {
        await open(page, "#/files");
        await page
            .locator('.tree-item-content[data-drop-folder="/docs/"]')
            .click({ button: "right" });
        await page.getByRole("menuitem", { name: "Upload to this folder" }).click();
        await expect(page).toHaveURL(/uploads\?folder=%2Fdocs%2F/);
    });

    test("nothing is offered when the API does not allow uploads", async ({ page }) => {
        await open(page, "#/files", "light", { ...ALLOWED, apiRoutes: [] });
        await expect(page.getByText("readme.txt")).toBeVisible();
        await expect(page.locator("[data-drop-folder]")).toHaveCount(0);
    });
});
