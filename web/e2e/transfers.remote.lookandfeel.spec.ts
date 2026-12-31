/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * An upload session started elsewhere, and an expired upload (#1528): the Transfers page and panel list
 * the user's open sessions that this browser does not hold (started in the CLI or in another browser)
 * as "Started on another device", with a Choose files to continue action; an expired row offers Start
 * again. Chromium and Firefox at 390, 768 and 1440 px, light and dark.
 *
 * It runs on the Vite harness pages with `npx playwright test -c playwright.harness.config.ts`: the real
 * page, panel and engine over an in-memory session server whose list answers with a session this
 * browser never created. No deployment, sign-in or data. The live run is `transfers.remote.spec.ts`.
 * Opt-in variable: `E2E_SHOT_DIR` saves screenshots.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    expectNoHorizontalOverflow,
    expectNoSeriousA11yViolations,
    expectTargetSize,
    expectSingleLine,
} from "./support/lookAndFeel";

const PAGE = "/e2e/harness/transfers-page.html";
const PANEL = "/e2e/harness/transfers.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/s2m2` : undefined;
const VIEWPORTS = [
    { name: "390", width: 390, height: 844 },
    { name: "768", width: 768, height: 1024 },
    { name: "1440", width: 1440, height: 900 },
] as const;
const THEMES = ["light", "dark"] as const;
const CONFIG = { features: ["UPLOADSESSIONS", "ZIPDOWNLOADS"], apiRoutes: [], webRoutes: [] };

const FOREIGN = {
    uploadId: "cli-session-1",
    status: "OPEN",
    databaseId: "db-1",
    assetId: "asset-cli",
    createdAt: "2026-12-27T10:00:00Z",
    expiresAt: "2099-01-02T10:00:00Z",
    fileCount: 2,
    totalBytesDeclared: 4096,
    counters: { filesDone: 1 },
    canResume: true,
    canAbort: true,
};

async function open(page: Page, theme: "light" | "dark", url = PAGE) {
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), CONFIG);
    await page.goto(url);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

/** The server holds one open session this browser never created, with a file it has and a file it lacks. */
async function seedForeign(page: Page, over: Record<string, unknown> = {}) {
    await page.evaluate(
        async ([view]) => {
            const h = (window as any).__harness;
            const reg = await h.server.api.registerFiles("cli-session-1", [
                { relativeKey: "scan/a.bin", sizeBytes: 5 },
                { relativeKey: "scan/b.bin", sizeBytes: 5 },
            ]);
            h.server.fileStates[reg.files[0].fileId] = "DONE";
            h.setRemote(
                [view],
                [
                    {
                        fileId: reg.files[0].fileId,
                        relativeKey: "scan/a.bin",
                        sizeBytes: 5,
                        partCount: 1,
                        state: "DONE",
                    },
                    {
                        fileId: reg.files[1].fileId,
                        relativeKey: "scan/b.bin",
                        sizeBytes: 5,
                        partCount: 1,
                        state: "PENDING",
                    },
                ]
            );
            await h.refreshRemote();
        },
        [{ ...FOREIGN, ...over }] as const
    );
}

const remoteRow = (page: Page) =>
    page.locator('[data-testid="transfer-row"][data-transfer-state="needsFiles"]').first();

async function shot(page: Page, name: string) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`), fullPage: true });
}

test.describe("Session started elsewhere looks right", () => {
    for (const viewport of VIEWPORTS) {
        for (const theme of THEMES) {
            test(`page row at ${viewport.name}px, ${theme}`, async ({ page }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                await seedForeign(page);
                const row = remoteRow(page);
                await expect(row).toBeVisible();
                await expect(row).toContainText("Started on another device");
                await expect(row).toContainText("2 files");
                await expect(row).toContainText("1 of 2 files on the server");
                await expect(row).toContainText("Expires");
                const choose = row.getByRole("button", { name: "Choose files to continue" });
                await expectTargetSize(choose, 32, "Choose files to continue");
                await expectSingleLine(row.getByTestId("transfer-state-pill"), "pill");
                await expectNoHorizontalOverflow(page);
                await expectNoSeriousA11yViolations(page, "main, body");
                await shot(
                    page,
                    `${info.project.name}-${viewport.name}-${theme}-started-elsewhere`
                );
            });
        }
    }
});

test.describe("Session started elsewhere works", () => {
    test.beforeEach(async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
    });

    test("is not counted as work this browser is doing", async ({ page }) => {
        await open(page, "light", PANEL);
        await seedForeign(page);
        await page.evaluate(() => (window as any).__harness.setOpen(true));
        await expect(page.getByTestId("transfer-panel")).toContainText("Started on another device");
        const states = await page.evaluate(() => (window as any).__harness.states());
        expect(states).toHaveLength(1);
        // No progress bar and no badge on the top bar for a session held elsewhere.
        await expect(page.getByTestId("transfer-aggregate")).toHaveCount(0);
    });

    test("sends only the file the server lacks, matched by its path, and ends complete", async ({
        page,
    }) => {
        await open(page, "light");
        await seedForeign(page);
        const chooser = page.waitForEvent("filechooser");
        await remoteRow(page).getByRole("button", { name: "Choose files to continue" }).click();
        const picked = await chooser;
        // Both files are chosen; the one the server has is not sent again.
        await picked.setFiles([
            { name: "a.bin", mimeType: "application/octet-stream", buffer: Buffer.from("12345") },
            { name: "b.bin", mimeType: "application/octet-stream", buffer: Buffer.from("12345") },
        ]);
        await expect
            .poll(() => page.evaluate(() => (window as any).__harness.states()[0]?.state))
            .toBe("succeeded");
        const sent = await page.evaluate(
            () => (window as any).__harness.server.multiRequests.flat().length
        );
        expect(sent).toBeLessThanOrEqual(1);
    });

    test("a file that is not chosen stays pending and is named", async ({ page }) => {
        await open(page, "light");
        await seedForeign(page, { fileCount: 3 });
        await page.evaluate(async () => {
            const h = (window as any).__harness;
            const files = h.server.listedFiles;
            const reg = await h.server.api.registerFiles("cli-session-1", [
                { relativeKey: "scan/c.bin", sizeBytes: 5 },
            ]);
            h.setRemote(h.server.listed, [
                ...files.map((f: any) => ({ ...f, state: "PENDING" })),
                {
                    fileId: reg.files[0].fileId,
                    relativeKey: "scan/c.bin",
                    sizeBytes: 5,
                    partCount: 1,
                    state: "PENDING",
                },
            ]);
        });
        const chooser = page.waitForEvent("filechooser");
        await remoteRow(page).getByRole("button", { name: "Choose files to continue" }).click();
        await (
            await chooser
        ).setFiles([
            { name: "a.bin", mimeType: "application/octet-stream", buffer: Buffer.from("12345") },
        ]);
        const row = remoteRow(page);
        await expect(row).toContainText("still need to be chosen again");
        await expect(row).toContainText("scan/b.bin");
        await expect(row).not.toContainText("Started on another device");
    });

    test("turns the choice off when the API does not allow resuming, and cancels from the row", async ({
        page,
    }) => {
        await open(page, "light");
        await seedForeign(page, { canResume: false });
        const row = remoteRow(page);
        await expect(row.getByRole("button", { name: "Choose files to continue" })).toBeDisabled();
        await row.getByRole("button", { name: /^More actions for / }).click();
        await page.getByRole("menuitem", { name: "Cancel" }).click();
        // Ending a session asks first (#1528, owner UAT).
        await page.getByRole("button", { name: "Abort upload" }).click();
        await expect(page.getByTestId("transfer-row").first()).toContainText("Cancelled");
    });

    test("an expired row offers Start again and asks for the files when this tab lost them", async ({
        page,
    }) => {
        await open(page, "light");
        await page.evaluate(() => (window as any).__harness.seed([{ state: "expired" }]));
        const row = page.locator('[data-testid="transfer-row"][data-transfer-state="expired"]');
        await expect(row.getByRole("button", { name: "Dismiss" })).toBeVisible();
        const chooser = page.waitForEvent("filechooser");
        await row.getByRole("button", { name: "Start again" }).click();
        await (
            await chooser
        ).setFiles([
            {
                name: "cloud.laz",
                mimeType: "application/octet-stream",
                buffer: Buffer.from("12345"),
            },
        ]);
        await expect(
            page.locator('[data-testid="transfer-row"][data-transfer-state="expired"]')
        ).toHaveCount(0);
        await expect
            .poll(() => page.evaluate(() => (window as any).__harness.states().length))
            .toBe(1);
    });
});
