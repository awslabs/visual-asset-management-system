/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Create Asset wizard after the owner's UX review of 2026-12-30 (#1528): the file-selection step (one
 * action row with Cancel, Previous and Next that look like the wizard's own buttons, a compact "How files
 * are added" choice, one notice area, a collapsible file list, "More options") and the Review and Upload
 * step (collapsible sections for everything the wizard collected, empty sections hidden, the final button
 * "Create and Upload Asset"). Light and dark, 1440 and 390 px.
 *
 * Harness only (`npx playwright test -c playwright.harness.config.ts`): `e2e/harness/upload-wizard.html`
 * mounts the real wizard; API answers come from the harness stub. Files are made in the page from small
 * in-memory buffers (no file from outside the repo). Opt-in: `E2E_SHOT_DIR` saves screenshots.
 */
import { expect, Locator, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    computed,
    expectNoHorizontalOverflow,
    expectNoSeriousA11yViolations,
    expectOnSpacingScale,
} from "./support/lookAndFeel";

const URL = "/e2e/harness/upload-wizard.html#/upload/db-1";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/upload-wizard` : undefined;
const BASE_CONFIG = {
    features: ["UPLOADSESSIONS"],
    apiRoutes: ["POST /uploads"],
    webRoutes: [],
};
const BUTTON_PROPS = [
    "fontSize",
    "fontWeight",
    "lineHeight",
    "borderRadius",
    "paddingTop",
    "paddingBottom",
    "paddingLeft",
    "paddingRight",
    "color",
    "backgroundColor",
    "borderTopColor",
    "borderTopWidth",
];

async function open(
    page: Page,
    theme: "light" | "dark" = "light",
    config: Record<string, unknown> = BASE_CONFIG
) {
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), config);
    await page.goto(URL);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

async function shot(page: Page, name: string) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`), fullPage: true });
}

const wizardNext = (page: Page) => page.getByRole("button", { name: "Next", exact: true });

/** Fills step 1 and walks to the file step, waiting for each step by something only it shows. */
async function toFileStep(page: Page) {
    await page.getByTestId("assetid-input").locator("input").fill("Survey scan");
    await page.getByTestId("asset-description-textarea").locator("textarea").fill("A survey");
    const next = wizardNext(page).first();
    for (const marker of [
        page.getByRole("button", { name: "Add Row" }).first(),
        page.getByText("Related Assets", { exact: true }),
    ]) {
        await expect(async () => {
            if (!(await marker.isVisible())) await next.click();
            await expect(marker).toBeVisible({ timeout: 3_000 });
        }).toPass({ timeout: 30_000 });
    }
    await expect(next).toBeEnabled();
    await next.click();
    await expect(page.getByTestId("file-selection")).toBeVisible();
}

async function addFiles(page: Page, count: number, from = 0, prefix = "part") {
    const files = Array.from({ length: count }, (_, i) => ({
        name: `${prefix}-${String(i + from).padStart(3, "0")}.bin`,
        mimeType: "application/octet-stream",
        buffer: Buffer.from(`content ${i}`),
    }));
    await page.getByTestId("upload-files-input").setInputFiles(files);
}

async function styleOf(locator: Locator) {
    return computed(locator, BUTTON_PROPS);
}

test.describe("Create Asset file step look and feel", () => {
    for (const viewport of [
        { name: "1440", width: 1440, height: 900 },
        { name: "390", width: 390, height: 844 },
    ]) {
        for (const theme of ["light", "dark"] as const) {
            test(`file step at ${viewport.name}px, ${theme}`, async ({ page }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                // The wizard's own footer buttons on step 1: the reference the action row must match.
                await page.getByTestId("assetid-input").locator("input").fill("Survey scan");
                const footerNext = await styleOf(wizardNext(page).first());
                const footerCancel = await styleOf(
                    page.getByRole("button", { name: "Cancel", exact: true }).first()
                );
                await toFileStep(page);
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-empty`);

                const bar = page.getByTestId("upload-action-bar");
                // One action row: no second Next, Cancel or Previous anywhere on the step.
                await expect(wizardNext(page)).toHaveCount(1);
                await expect(page.getByRole("button", { name: "Cancel", exact: true })).toHaveCount(
                    1
                );
                await expect(
                    page.getByRole("button", { name: "Previous", exact: true })
                ).toHaveCount(1);
                // Order: Cancel, Previous, Next.
                const labels = await bar
                    .getByRole("button")
                    .evaluateAll((els) => els.map((e) => e.textContent?.trim()));
                expect(labels).toEqual(["Cancel", "Previous", "Next"]);
                // The action row's buttons look like the wizard's own.
                expect(await styleOf(bar.getByRole("button", { name: "Next" }))).toEqual(
                    footerNext
                );
                expect(await styleOf(bar.getByRole("button", { name: "Cancel" }))).toEqual(
                    footerCancel
                );

                await addFiles(page, 12);
                await expect(page.getByTestId("upload-action-summary")).toContainText("12 files");
                await expectOnSpacingScale(bar, "upload action row");
                await expectNoHorizontalOverflow(page);
                await expectNoSeriousA11yViolations(page, "[data-testid=file-selection]");
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-12-files`);
            });
        }
    }

    test("Previous in the row goes back one step, and Cancel opens the confirmation", async ({
        page,
    }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
        await toFileStep(page);
        await page.getByTestId("upload-action-previous").click();
        await expect(page.getByText("Related Assets", { exact: true })).toBeVisible();
        await wizardNext(page).first().click();
        await expect(page.getByTestId("file-selection")).toBeVisible();
        await page.getByTestId("upload-action-cancel").click();
        await expect(page.getByText("All unsaved changes will be lost")).toBeVisible();
    });
});

test.describe("Create Asset file step function", () => {
    test.beforeEach(async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
    });

    test("the list is open for a few files and collapsed above the limit, and toggles", async ({
        page,
    }) => {
        await open(page);
        await toFileStep(page);
        // Nothing chosen: no list section, no notices.
        await expect(page.getByTestId("selected-files")).toHaveCount(0);
        await expect(page.getByTestId("upload-callouts")).toHaveCount(0);
        await addFiles(page, 5);
        const toggle = page.getByTestId("selected-files-toggle");
        await expect(toggle).toHaveAttribute("aria-expanded", "true");
        await expect(page.getByText("part-000.bin").first()).toBeVisible();
        await toggle.click();
        await expect(page.getByText("part-000.bin")).toBeHidden();
        await toggle.click();
        await expect(page.getByText("part-000.bin").first()).toBeVisible();
    });

    test("a long selection starts collapsed with its summary visible", async ({ page }) => {
        await open(page);
        await toFileStep(page);
        await addFiles(page, 40);
        const toggle = page.getByTestId("selected-files-toggle");
        await expect(toggle).toHaveAttribute("aria-expanded", "false");
        await expect(toggle).toContainText("40 files");
        await toggle.click();
        await expect(page.getByText("part-000.bin").first()).toBeVisible();
        // Adding files does not collapse an open list.
        await addFiles(page, 5, 40);
        await expect(toggle).toHaveAttribute("aria-expanded", "true");
    });

    test("the choice is compact, kept, and explained under Learn more", async ({ page }) => {
        await open(page);
        await toFileStep(page);
        const choice = page.getByTestId("completion-mode-choice");
        await expect(page.getByRole("radio", { name: /Use an upload session/ })).toBeChecked();
        await expect(choice).toContainText("together when every file has uploaded");
        await page.getByRole("radio", { name: /as it finishes/ }).check();
        await expect(choice).toContainText("as soon as it has uploaded");
        await page.getByTestId("completion-mode-learn-more").click();
        await expect(page.getByTestId("completion-mode-details")).toBeVisible();
        // Compact: both options stay inside the side panel (they wrap there instead of overflowing).
        const panel = (await page.getByTestId("how-added-panel").boundingBox())!;
        const rights = await choice
            .getByRole("radio")
            .evaluateAll((els) =>
                els.map((e) => e.closest("label")!.getBoundingClientRect().right)
            );
        for (const right of rights) expect(right).toBeLessThanOrEqual(panel.x + panel.width);
    });

    test("without upload sessions the choice is not shown", async ({ page }) => {
        await open(page, "light", { features: [], apiRoutes: [], webRoutes: [] });
        await toFileStep(page);
        await expect(page.getByTestId("completion-mode-choice")).toHaveCount(0);
    });

    test("More options holds the preview image and the preview-file rules, collapsed", async ({
        page,
    }) => {
        await open(page);
        await toFileStep(page);
        const toggle = page.getByTestId("more-options-toggle");
        await expect(toggle).toHaveAttribute("aria-expanded", "false");
        await toggle.click();
        await expect(page.getByTestId("preview-file-guidance")).toBeVisible();
        await expect(page.getByText(/Overall Preview File/)).toBeVisible();
    });

    test("a refused extension is stated once in the notice area, with Show errors", async ({
        page,
    }) => {
        await open(page, "light", { ...BASE_CONFIG, restrictExtensions: ".usda,.png" });
        await toFileStep(page);
        const callouts = page.getByTestId("upload-callouts");
        await expect(callouts).toContainText("File upload restrictions");
        await page.getByTestId("upload-files-input").setInputFiles([
            { name: "scene.usda", mimeType: "text/plain", buffer: Buffer.from("a") },
            { name: "model.gltf", mimeType: "text/plain", buffer: Buffer.from("b") },
        ]);
        await expect(callouts.locator('[data-kind="error"]')).toContainText("can't be uploaded");
        // Next is off and says why.
        await expect(page.getByTestId("upload-action-primary")).toBeDisabled();
        // The notice area comes before the picker.
        const calloutsTop = (await callouts.boundingBox())!.y;
        const pickerTop = (await page.getByTestId("upload-drop-zone").boundingBox())!.y;
        expect(calloutsTop).toBeLessThan(pickerTop);
        // Show errors opens the list on the errors only.
        await page.getByRole("button", { name: "Show errors" }).click();
        await expect(page.getByTestId("selected-files-toggle")).toHaveAttribute(
            "aria-expanded",
            "true"
        );
        await expect(page.getByText("/model.gltf")).toBeVisible();
        await expect(page.getByText("/scene.usda")).toHaveCount(0);
        await expectNoHorizontalOverflow(page);
    });

    test("Next carries the selection to the review", async ({ page }) => {
        await open(page);
        await toFileStep(page);
        await addFiles(page, 3);
        await page.getByTestId("upload-action-primary").click();
        await expect(page.getByTestId("upload-review")).toBeVisible();
    });
});

test.describe("Create Asset review step", () => {
    test.beforeEach(async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
    });

    test("shows the details and the files picked, and hides sections with nothing in them", async ({
        page,
    }) => {
        await open(page);
        await toFileStep(page);
        await page.getByRole("radio", { name: /as it finishes/ }).check();
        await addFiles(page, 3);
        await page.getByTestId("upload-action-primary").click();
        const review = page.getByTestId("upload-review");
        await expect(review).toBeVisible();
        const details = page.getByTestId("review-details");
        await expect(details).toContainText("Survey scan");
        await expect(details).toContainText("db-1");
        await expect(details).toContainText("A survey");
        await expect(details).toContainText("Compliance schema");
        const files = page.getByTestId("review-files");
        await expect(files).toContainText("3 files");
        await expect(files).toContainText("Target folder");
        await expect(files).toContainText("Add each file to the asset as it finishes");
        // No metadata and no links were entered: those sections are not there.
        await expect(page.getByTestId("review-metadata")).toHaveCount(0);
        await expect(page.getByTestId("review-links")).toHaveCount(0);
        // The final button.
        await expect(
            page.getByRole("button", { name: "Create and Upload Asset", exact: true })
        ).toBeVisible();
        await expect(page.getByRole("button", { name: "Upload Object" })).toHaveCount(0);
        await expectNoHorizontalOverflow(page);
    });

    test("with no files the Files section is hidden, and Edit on details goes to step 1", async ({
        page,
    }) => {
        await open(page);
        await toFileStep(page);
        await page.getByTestId("upload-action-primary").click();
        await expect(page.getByTestId("upload-review")).toBeVisible();
        await expect(page.getByTestId("review-files")).toHaveCount(0);
        await page.getByTestId("review-details").getByRole("button", { name: /Edit/ }).click();
        await expect(page.getByTestId("assetid-input")).toBeVisible();
    });

    test("a long file list is collapsed in the review", async ({ page }) => {
        await open(page);
        await toFileStep(page);
        await addFiles(page, 30);
        await page.getByTestId("upload-action-primary").click();
        await expect(page.getByTestId("review-files-toggle")).toHaveAttribute(
            "aria-expanded",
            "false"
        );
        await page.getByTestId("review-files-toggle").click();
        await expect(page.getByTestId("review-files")).toContainText("part-000.bin");
    });

    test("the wizard buttons on the review step match the file step's row", async ({ page }) => {
        await open(page);
        await toFileStep(page);
        const rowPrevious = await styleOf(page.getByTestId("upload-action-previous"));
        const rowCancel = await styleOf(page.getByTestId("upload-action-cancel"));
        const rowNext = await styleOf(page.getByTestId("upload-action-primary"));
        await page.getByTestId("upload-action-primary").click();
        await expect(page.getByTestId("upload-review")).toBeVisible();
        const footerPrevious = await styleOf(
            page.getByRole("button", { name: "Previous", exact: true })
        );
        expect(rowPrevious).toEqual(footerPrevious);
        // The footer's Cancel and its submit button look like the row's Cancel and Next.
        expect(await styleOf(page.getByRole("button", { name: "Cancel", exact: true }))).toEqual(
            rowCancel
        );
        expect(
            await styleOf(
                page.getByRole("button", { name: "Create and Upload Asset", exact: true })
            )
        ).toEqual(rowNext);
    });

    for (const viewport of [
        { name: "1440", width: 1440, height: 900 },
        { name: "390", width: 390, height: 844 },
    ]) {
        for (const theme of ["light", "dark"] as const) {
            test(`review at ${viewport.name}px, ${theme}`, async ({ page }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                await toFileStep(page);
                await addFiles(page, 12);
                await page.getByTestId("upload-action-primary").click();
                await expect(page.getByTestId("upload-review")).toBeVisible();
                await expectNoHorizontalOverflow(page);
                await expectNoSeriousA11yViolations(page, "[data-testid=upload-review]");
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-review`);
            });
        }
    }
});

/** Adds a metadata row on the metadata step; `commit` saves the pending rows. */
async function addMetadataRow(page: Page, key: string, value: string) {
    await page.getByRole("button", { name: "Add Row" }).first().click();
    await page.locator('input[aria-label="Metadata key"]').last().fill(key);
    if (value) await page.locator('input[placeholder="Enter value"]').last().fill(value);
}

test.describe("Create Asset UAT round 5 fixes", () => {
    const SCHEMA_CONFIG = {
        ...BASE_CONFIG,
        apiRoutes: ["POST /uploads", "GET /compliance/schemas"],
        database: { complianceSchemaName: "Studio", complianceAutoEval: true },
        schemas: [
            {
                schemaName: "Studio",
                schemaBody: {
                    rules: { "has-preview": { ruleType: "fileStructure", enforcement: "warn" } },
                },
            },
        ],
        schemaDelayMs: 1500,
    };

    for (const viewport of [
        { name: "1440", width: 1440, height: 900 },
        { name: "390", width: 390, height: 844 },
    ]) {
        for (const theme of ["light", "dark"] as const) {
            test(`N5-1 and N5-2: the schema row keeps its place and says 1 rule at ${viewport.name}px, ${theme}`, async ({
                page,
            }) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme, SCHEMA_CONFIG);
                await toFileStep(page);
                await page.getByTestId("upload-action-primary").click();
                const details = page.getByTestId("review-details");
                const rows = page.getByTestId("review-details-rows");
                // While the read runs the row is there as a placeholder.
                await expect(rows).toContainText("Required by the schema");
                await expect(rows.locator("[data-loading]")).toHaveText("Loading...");
                const during = (await details.boundingBox())!.height;
                // Once it answers the block is as tall as before, and the count is singular.
                await expect(rows.locator("[data-loading]")).toHaveCount(0, { timeout: 10_000 });
                await expect(rows).toContainText("1 rule");
                await expect(rows).not.toContainText("1 rules");
                const after = (await details.boundingBox())!.height;
                expect(Math.abs(after - during)).toBeLessThan(2);
                await expectNoHorizontalOverflow(page);
            });
        }
    }

    test("N5-1: without a bound schema no schema row is reserved", async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
        await toFileStep(page);
        await page.getByTestId("upload-action-primary").click();
        await expect(page.getByTestId("review-details")).toBeVisible();
        await expect(page.getByTestId("review-details-rows")).not.toContainText(
            "Required by the schema"
        );
        await expect(page.locator("[data-loading]")).toHaveCount(0);
    });

    test("N5-3: a metadata field with no value is left out of the review summary", async ({
        page,
    }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
        await page.getByTestId("assetid-input").locator("input").fill("Survey scan");
        await page.getByTestId("asset-description-textarea").locator("textarea").fill("A survey");
        const next = wizardNext(page).first();
        await expect(async () => {
            await next.click();
            await expect(page.getByRole("button", { name: "Add Row" }).first()).toBeVisible({
                timeout: 3_000,
            });
        }).toPass({ timeout: 30_000 });
        await addMetadataRow(page, "Owner", "Ana");
        await page.getByRole("button", { name: /Commit Changes/ }).click();
        await addMetadataRow(page, "Location", "");
        await page.getByRole("button", { name: /Commit Changes/ }).click();
        // The editor holds the empty field (it is in the table), so the review has to leave it out.
        await expect(page.getByText("Location", { exact: true }).first()).toBeVisible();
        for (const marker of [page.getByText("Related Assets", { exact: true })]) {
            await expect(async () => {
                if (!(await marker.isVisible())) await next.click();
                await expect(marker).toBeVisible({ timeout: 3_000 });
            }).toPass({ timeout: 30_000 });
        }
        await next.click();
        await expect(page.getByTestId("file-selection")).toBeVisible();
        await page.getByTestId("upload-action-primary").click();
        const metadata = page.getByTestId("review-metadata-rows");
        await expect(metadata).toContainText("Owner");
        await expect(metadata).toContainText("Ana");
        await expect(metadata).not.toContainText("Location");
    });

    for (const viewport of [
        { name: "1440", width: 1440, height: 900 },
        { name: "390", width: 390, height: 844 },
    ]) {
        for (const theme of ["light", "dark"] as const) {
            test(`N5-4: the action row at ${viewport.name}px, ${theme}`, async ({ page }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                await toFileStep(page);
                await addFiles(page, 12);
                const bar = page.getByTestId("upload-action-bar");
                const box = async (id: string) => (await page.getByTestId(id).boundingBox())!;
                const cancel = await box("upload-action-cancel");
                const previous = await box("upload-action-previous");
                const primary = await box("upload-action-primary");
                const barBox = (await bar.boundingBox())!;
                // Cancel, then Previous, then Next, in reading order.
                expect(cancel.x).toBeLessThan(previous.x);
                if (viewport.width >= 640) {
                    // One row.
                    expect(Math.abs(cancel.y - primary.y)).toBeLessThan(8);
                    expect(previous.x).toBeLessThan(primary.x);
                } else {
                    // Cancel and Previous share a line; Next is last, below them, the width of the row.
                    expect(Math.abs(cancel.y - previous.y)).toBeLessThan(8);
                    expect(primary.y).toBeGreaterThan(previous.y + previous.height - 1);
                    expect(primary.width).toBeGreaterThan(barBox.width - 48);
                    expect(primary.x + primary.width).toBeLessThanOrEqual(barBox.x + barBox.width);
                }
                await expectNoHorizontalOverflow(page);
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-actionrow`);
            });
        }
    }
});
