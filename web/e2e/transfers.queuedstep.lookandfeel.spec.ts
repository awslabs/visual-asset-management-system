/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The upload step of the Create Asset and Add Files pages while the transfer queue holds the upload
 * (S3-10, #1528): it reads "Handed to the Transfers queue" with a live count, shows no "0/0 parts" and
 * no Completed mark, and reads Completed only when the queue's upload has succeeded. Chromium and
 * Firefox at 1440 and 390 px in the light theme.
 *
 * It runs on the Vite harness page `e2e/harness/upload-step.html` with
 * `npx playwright test -c playwright.harness.config.ts`: the real step and transfer engine over an
 * in-memory session server. No deployment, sign-in or data. Opt-in variable: `E2E_SHOT_DIR`.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import { expectNoHorizontalOverflow } from "./support/lookAndFeel";

const URL = "/e2e/harness/upload-step.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/s3-10` : undefined;
const VIEWPORTS = [
    { name: "1440", width: 1440, height: 900 },
    { name: "390", width: 390, height: 844 },
] as const;
const CONFIG = { features: ["UPLOADSESSIONS"], apiRoutes: [], webRoutes: ["/transfers"] };

async function open(page: Page) {
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), CONFIG);
    await page.goto(URL);
    await page.waitForFunction(() => (window as any).__harness?.showStep);
}

/** Starts an upload of two files whose parts the spec holds, and shows the step for it. */
async function startHeld(page: Page) {
    await page.evaluate(async () => {
        const h = (window as any).__harness;
        h.setMode("hold");
        const result = await h.enqueue("Boom Box", [
            { name: "a.bin", sizeMb: 6 },
            { name: "b.bin", sizeMb: 6 },
        ]);
        h.showStep(result.id, 2);
    });
}

const step = (page: Page) => page.getByTestId("queued-transfer-step");

test.describe("Queued upload step", () => {
    for (const viewport of VIEWPORTS) {
        test(`reads handed to the queue, then Completed, at ${viewport.name}px`, async ({
            page,
        }, info) => {
            await page.setViewportSize({ width: viewport.width, height: viewport.height });
            await open(page);
            await startHeld(page);
            await expect(step(page)).toBeVisible();
            await expect(step(page)).toContainText("Handed to the Transfers queue");
            await expect(step(page)).toContainText("0 of 2 files complete");
            await expect(step(page)).toContainText("Transfers in the top bar");
            await expect(
                step(page).getByRole("link", { name: "Open Transfers page" })
            ).toHaveAttribute("href", "#/transfers/");
            await expect(page.getByText(/parts completed/)).toHaveCount(0);
            await expect(page.getByText("Completed", { exact: true })).toHaveCount(0);
            await expectNoHorizontalOverflow(page);
            if (SHOT_DIR) {
                fs.mkdirSync(SHOT_DIR, { recursive: true });
                await page.screenshot({
                    path: path.join(SHOT_DIR, `${info.project.name}-${viewport.name}-queued.png`),
                });
            }

            await page.evaluate(() => (window as any).__harness.release());
            await expect(step(page)).toContainText("Completed", { timeout: 20_000 });
            await expect(step(page)).toContainText("2 of 2 files complete");
            await expect(page.getByText(/parts completed/)).toHaveCount(0);
            if (SHOT_DIR) {
                await page.screenshot({
                    path: path.join(SHOT_DIR, `${info.project.name}-${viewport.name}-done.png`),
                });
            }
        });
    }
});
