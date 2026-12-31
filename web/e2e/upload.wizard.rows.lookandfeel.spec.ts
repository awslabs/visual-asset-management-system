/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * One action row on every step of Create Asset before the review (#1528, owner UAT 2026-12-30, N6-1): Cancel,
 * the skip action where the wizard offers it, Previous (not on the first step) and Next, the same buttons and
 * the same responsive layout on steps 1 to 4, with the wizard's own footer empty there. At 1440 and 390 px,
 * light and dark.
 *
 * Harness only (`npx playwright test -c playwright.harness.config.ts`): `e2e/harness/upload-wizard.html`.
 * Opt-in: `E2E_SHOT_DIR` saves screenshots.
 */
import { expect, Page, test } from "@playwright/test";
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
const CONFIG = { features: ["UPLOADSESSIONS"], apiRoutes: ["POST /uploads"], webRoutes: [] };
const STYLE_PROPS = [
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

const nextButton = (page: Page) => page.getByRole("button", { name: "Next", exact: true });
const style = (page: Page, testId: string) => computed(page.getByTestId(testId), STYLE_PROPS);

/** Fills step 1, then walks to step 4, calling `visit(index)` on each step (0 to 3) once it shows. */
async function walkSteps(page: Page, visit: (index: number) => Promise<void>) {
    await page.getByTestId("assetid-input").locator("input").fill("Survey scan");
    await page.getByTestId("asset-description-textarea").locator("textarea").fill("A survey");
    await expect(page.getByTestId("upload-action-bar")).toBeVisible();
    await visit(0);
    const markers = [
        page.getByRole("button", { name: "Add Row" }).first(),
        page.getByText("Related Assets", { exact: true }),
        page.getByTestId("file-selection"),
    ];
    for (let step = 1; step <= 3; step++) {
        const marker = markers[step - 1];
        await expect(async () => {
            if (!(await marker.isVisible()))
                await page.getByTestId("upload-action-primary").click();
            await expect(marker).toBeVisible({ timeout: 3_000 });
        }).toPass({ timeout: 30_000 });
        await visit(step);
    }
}

test.describe("One action row on every step", () => {
    for (const viewport of [
        { name: "1440", width: 1440, height: 900 },
        { name: "390", width: 390, height: 844 },
    ]) {
        for (const theme of ["light", "dark"] as const) {
            test(`steps 1 to 4 share the row at ${viewport.name}px, ${theme}`, async ({
                page,
            }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                const reference: Record<string, Record<string, string>> = {};
                await walkSteps(page, async (index) => {
                    const bar = page.getByTestId("upload-action-bar");
                    // One row, and the wizard's own footer holds nothing.
                    await expect(bar).toHaveCount(1);
                    await expect(nextButton(page)).toHaveCount(1);
                    await expect(
                        page.getByRole("button", { name: "Cancel", exact: true })
                    ).toHaveCount(1);
                    const labels = await bar
                        .getByRole("button")
                        .evaluateAll((els) => els.map((e) => e.textContent?.trim()));
                    // Cancel, the skip action where offered, Previous (not on step 1), Next.
                    const skipOffered = index === 1 || index === 2;
                    const expected = ["Cancel"];
                    if (skipOffered) expected.push("Skip to Review and Upload");
                    if (index > 0) expected.push("Previous");
                    expected.push("Next");
                    expect(labels).toEqual(expected);
                    await expect(page.getByRole("button", { name: /^Skip to/ })).toHaveCount(
                        skipOffered ? 1 : 0
                    );
                    // The same buttons look the same on every step (the pointer is moved off the
                    // button the click left it on, so no hover colour is measured).
                    await page.mouse.move(2, 2);
                    for (const [name, id] of [
                        ["cancel", "upload-action-cancel"],
                        ["next", "upload-action-primary"],
                    ] as const) {
                        const current = await style(page, id);
                        if (reference[name]) expect(current).toEqual(reference[name]);
                        else reference[name] = current;
                    }
                    // The same geometry rule on every step.
                    const box = async (id: string) => (await page.getByTestId(id).boundingBox())!;
                    const cancel = await box("upload-action-cancel");
                    const primary = await box("upload-action-primary");
                    const barBox = (await bar.boundingBox())!;
                    if (viewport.width >= 640) {
                        expect(Math.abs(cancel.y - primary.y)).toBeLessThan(8);
                    } else {
                        // Next is last, on a line of its own, the width of the row.
                        expect(primary.y).toBeGreaterThan(cancel.y + cancel.height - 1);
                        expect(primary.width).toBeGreaterThan(barBox.width - 48);
                        expect(primary.x + primary.width).toBeLessThanOrEqual(
                            barBox.x + barBox.width
                        );
                    }
                    await expectNoHorizontalOverflow(page);
                    await expectOnSpacingScale(bar, "upload action row");
                    await expectNoSeriousA11yViolations(page, "[data-testid=upload-action-bar]");
                    await shot(
                        page,
                        `${info.project.name}-${viewport.name}-${theme}-step${index + 1}-row`
                    );
                });
            });
        }
    }

    test("Skip, Previous and Cancel in the row do what the wizard's footer did", async ({
        page,
    }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page, "light");
        await walkSteps(page, async () => undefined);
        // Back to the relationships step, then skip to the review.
        await page.getByTestId("upload-action-previous").click();
        await expect(page.getByText("Related Assets", { exact: true })).toBeVisible();
        await expect(page.getByTestId("upload-action-skip")).toHaveText(
            "Skip to Review and Upload"
        );
        await page.getByTestId("upload-action-skip").click();
        await expect(page.getByTestId("upload-review")).toBeVisible();
        // Cancel asks first.
        await page.getByRole("button", { name: "Previous", exact: true }).click();
        await page.getByTestId("upload-action-cancel").click();
        await expect(page.getByText("All unsaved changes will be lost")).toBeVisible();
    });

    test("Previous on step 2 goes back to step 1, and Next returns", async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page, "light");
        await walkSteps(page, async (index) => {
            if (index !== 1) return;
            await page.getByTestId("upload-action-previous").click();
            await expect(page.getByTestId("assetid-input")).toBeVisible();
            await expect(page.getByTestId("upload-action-previous")).toHaveCount(0);
            await expect(page.getByTestId("upload-action-skip")).toHaveCount(0);
            await page.getByTestId("upload-action-primary").click();
            await expect(page.getByRole("button", { name: "Add Row" }).first()).toBeVisible();
        });
    });

    test("an invalid first step does not move on, and shows its errors", async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page, "light");
        await page.getByTestId("upload-action-primary").click();
        await expect(page.getByTestId("assetid-input")).toBeVisible();
        await expect(page.getByText("Minimum 4 characters").first()).toBeVisible();
        await expect(page.getByRole("button", { name: "Add Row" })).toHaveCount(0);
    });
});
