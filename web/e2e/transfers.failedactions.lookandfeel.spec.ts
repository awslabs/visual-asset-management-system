/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The failed upload's actions and the full failed-files list (#1528, owner UAT), on the Transfers panel
 * harness (`e2e/harness/transfers.html`): Retry failed files, Submit with the failed files left out, the
 * menu's Abort upload session and Dismiss, each confirmation's wording, and the all-files dialog with its
 * filter, Copy list and downloads. Light and dark at 1440 and 390 px. No deployment, sign-in or data.
 *
 * Opt-in variable: `E2E_SHOT_DIR` saves a screenshot of each dialog when set.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    expectNoHorizontalOverflow,
    expectNoSeriousA11yViolations,
    expectOnSpacingScale,
    expectVisibleFocus,
} from "./support/lookAndFeel";

const URL = "/e2e/harness/transfers.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR;
const MB = 1024 * 1024;

async function open(page: Page, theme: "light" | "dark" = "light") {
    await page.goto(URL);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

function failedFiles(count: number) {
    return Array.from({ length: count }, (_, index) => ({
        relativeKey: `/3dRecon/src/pipeline/module-${String(index).padStart(4, "0")}.py`,
        sizeBytes: 1 * MB,
        lastModified: 1,
        state: "failed",
        partsDone: 0,
        bytesDone: 0,
        error:
            index % 2
                ? "The folder name 'pipeline' is reserved for system data. Rename the folder or upload without it."
                : "A part failed after several tries.",
    }));
}

async function seedFailed(page: Page, extra: Record<string, unknown> = {}, count = 40) {
    await page.evaluate(
        ([files, more]) =>
            (window as any).__harness.seed([
                {
                    state: "failed",
                    extra: {
                        files: [
                            {
                                relativeKey: "/scans/readme.txt",
                                sizeBytes: 2 * 1024 * 1024,
                                lastModified: 1,
                                state: "done",
                                partsDone: 1,
                                bytesDone: 2 * 1024 * 1024,
                            },
                            ...files,
                        ],
                        message: `${files.length} files did not upload.`,
                        ...more,
                    },
                },
            ]),
        [failedFiles(count), extra] as const
    );
    await page.evaluate(() => (window as any).__harness.setOpen(true));
    const panel = page.getByTestId("transfer-panel");
    await expect(panel).toBeVisible();
    return panel;
}

async function shot(page: Page, name: string) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`) });
}

const row = (page: Page) =>
    page.locator('[data-testid="transfer-row"][data-transfer-state="failed"]');

test.describe("Failed upload actions", () => {
    for (const viewport of [
        { name: "1440", width: 1440, height: 900 },
        { name: "390", width: 390, height: 844 },
    ]) {
        for (const theme of ["light", "dark"] as const) {
            test(`row, confirmation and full list at ${viewport.name}px, ${theme}`, async ({
                page,
            }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                const panel = await seedFailed(page);
                const failed = row(page);
                // Two icon buttons: Retry and Submit; Abort and Dismiss in the menu.
                await expect(
                    failed.getByRole("button", { name: "Retry failed files" })
                ).toBeVisible();
                await expect(
                    failed.getByRole("button", { name: "Submit with the failed files left out" })
                ).toBeVisible();
                await expectNoHorizontalOverflow(page, panel);
                await expect(failed.getByTestId("transfer-failed-file")).toHaveCount(3);
                await expect(failed.getByText("and 37 more")).toBeVisible();

                // The full list.
                await failed.getByTestId("failed-files-show-all").click();
                const dialog = page.getByTestId("failed-files-dialog");
                await expect(dialog).toBeVisible();
                await expect(page.getByTestId("failed-files-count")).toHaveText("40 files");
                await expectOnSpacingScale(dialog, "failed files dialog");
                await expectNoHorizontalOverflow(page, dialog);
                await expectNoSeriousA11yViolations(page, '[role="dialog"]');
                await shot(page, `failed-list-${viewport.name}-${theme}-${info.project.name}`);
                await page.getByRole("textbox", { name: "Search failed files" }).fill("reserved");
                await expect(page.getByTestId("failed-files-count")).toHaveText("20 of 40 files");
                // Windowed: far fewer rows mounted than files.
                expect(await page.getByTestId("failed-files-row").count()).toBeLessThan(20);
                await page.getByRole("button", { name: "Close", exact: true }).click();
                await expect(dialog).toHaveCount(0);

                // The confirmation of Submit.
                await failed
                    .getByRole("button", { name: "Submit with the failed files left out" })
                    .click();
                const confirm = page.getByTestId("end-upload-dialog");
                await expect(confirm).toContainText("adds each file");
                await expect(confirm).toContainText("1 of 41 files are already in the");
                await expect(confirm).toContainText("This cannot be undone.");
                await expectNoSeriousA11yViolations(page, '[role="dialog"]');
                await shot(page, `submit-confirm-${viewport.name}-${theme}-${info.project.name}`);
                await expectVisibleFocus(
                    page,
                    page.getByRole("button", { name: "Keep the upload" })
                );
                await page.getByRole("button", { name: "Keep the upload" }).click();
                await expect(confirm).toHaveCount(0);
            });
        }
    }

    test("Submit completes the session without the failed files", async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
        await seedFailed(page, {}, 4);
        await row(page)
            .getByRole("button", { name: "Submit with the failed files left out" })
            .click();
        await page.getByRole("button", { name: "Submit", exact: true }).click();
        await expect
            .poll(() =>
                page.evaluate(() =>
                    (window as any).__harness.server.calls.includes("completeSession")
                )
            )
            .toBe(true);
    });

    test("Abort in hold mode says nothing was added, then cancels the session", async ({
        page,
    }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
        await seedFailed(page, { completionMode: "holdUntilComplete" }, 4);
        await row(page)
            .getByRole("button", { name: /^More actions for / })
            .click();
        await page.getByRole("menuitem", { name: "Abort upload session" }).click();
        const confirm = page.getByTestId("end-upload-dialog");
        await expect(confirm).toContainText("when the whole session completes");
        await expect(confirm).toContainText("Nothing has been added to the");
        await page.getByRole("button", { name: "Abort upload" }).click();
        await expect(page.locator('[data-transfer-state="cancelled"]')).toHaveCount(1);
    });

    test("Dismiss says it only hides the row, then hides it", async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
        await seedFailed(page, {}, 2);
        await row(page)
            .getByRole("button", { name: /^More actions for / })
            .click();
        await page.getByRole("menuitem", { name: "Dismiss" }).click();
        await expect(page.getByTestId("end-upload-dialog")).toContainText("only hides the row");
        await page.getByRole("button", { name: "Dismiss", exact: true }).click();
        await expect(page.getByTestId("transfer-empty")).toBeVisible();
        const calls: string[] = await page.evaluate(() => (window as any).__harness.server.calls);
        expect(calls).not.toContain("cancel");
    });

    test("Submit is hidden and Abort is off when the API does not allow them", async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
        await seedFailed(page, { canResume: false, canAbort: false }, 2);
        await expect(
            row(page).getByRole("button", { name: "Submit with the failed files left out" })
        ).toHaveCount(0);
        await row(page)
            .getByRole("button", { name: /^More actions for / })
            .click();
        await expect(page.getByRole("menuitem", { name: "Abort upload session" })).toHaveAttribute(
            "aria-disabled",
            "true"
        );
    });
});
