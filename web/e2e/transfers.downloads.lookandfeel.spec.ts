/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Downloads in the transfer queue (#2938, part of #1528): the download rows in the top-bar panel and
 * on the Transfers page's Downloads segment. Chromium and Firefox at 390, 768 and 1440 px, light and
 * dark.
 *
 * It runs on the Vite harness pages with `npx playwright test -c playwright.harness.config.ts`: the
 * real download queue with downloads the spec moves through their states (`window.__harness`), no
 * deployment, sign-in or data. The live run is `download.range-resume.spec.ts`. Opt-in variable:
 * `E2E_SHOT_DIR` saves screenshots.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    TYPE,
    contrastRatio,
    expectHeightBetween,
    expectNoHorizontalOverflow,
    expectNoSeriousA11yViolations,
    expectSingleLine,
    expectTargetSize,
    expectTextScale,
} from "./support/lookAndFeel";

const PANEL = "/e2e/harness/transfers.html";
const PAGE = "/e2e/harness/transfers-page.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/2938` : undefined;
const VIEWPORTS = [
    { name: "390", width: 390, height: 844 },
    { name: "768", width: 768, height: 1024 },
    { name: "1440", width: 1440, height: 900 },
] as const;
const THEMES = ["light", "dark"] as const;
const CONFIG = { features: ["UPLOADSESSIONS", "ZIPDOWNLOADS"], apiRoutes: [], webRoutes: [] };

async function open(page: Page, theme: "light" | "dark", url = PANEL) {
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), CONFIG);
    await page.goto(url);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

type Step = "start" | "progress" | "retrying" | "succeed" | "fail" | "notResumable";
const STATES: { state: string; steps: Step[]; interrupted?: boolean }[] = [
    { state: "queued", steps: [] },
    { state: "active", steps: ["start", "progress"] },
    { state: "retrying", steps: ["start", "progress", "retrying"] },
    { state: "succeeded", steps: ["start", "succeed"] },
    { state: "failed", steps: ["start", "fail"] },
    { state: "interrupted", steps: [], interrupted: true },
];

/** One download per state, plus a whole-file fallback download. */
async function seedDownloads(page: Page) {
    await page.evaluate(async (list) => {
        const h = (window as any).__harness;
        h.clearDownloads();
        for (const entry of list) {
            if (entry.interrupted) {
                await h.interruptDownload("scene/interrupted-capture.laz");
                continue;
            }
            const key = await h.beginDownload(`scene/${entry.state}-capture.laz`);
            for (const step of entry.steps) {
                await h.downloadStep(key, step);
                await new Promise((resolve) => setTimeout(resolve, 60));
            }
        }
        const plain = await h.beginDownload("scene/plain-capture.laz");
        await h.downloadStep(plain, "start");
        await new Promise((resolve) => setTimeout(resolve, 60));
        await h.downloadStep(plain, "notResumable");
    }, STATES);
}

/** The first row in a state (the whole-file fallback download is a second one in "active"). */
const downloadRow = (page: Page, state: string) =>
    page.locator(`[data-testid="download-row"][data-download-state="${state}"]`).first();

async function shot(page: Page, name: string, element?: ReturnType<Page["getByTestId"]>) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    const file = path.join(SHOT_DIR, `${name}.png`);
    if (element) await element.screenshot({ path: file });
    else await page.screenshot({ path: file, fullPage: true });
}

test.describe("Download rows look and feel", () => {
    for (const viewport of VIEWPORTS) {
        for (const theme of THEMES) {
            test(`panel with every download state at ${viewport.name}px, ${theme}`, async ({
                page,
            }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                await seedDownloads(page);
                await page.evaluate(() => (window as any).__harness.setOpen(true));
                const panel = page.getByTestId("transfer-panel");
                await expect(panel).toBeVisible();
                await expect(page.getByTestId("download-row")).toHaveCount(STATES.length + 1);

                for (const entry of STATES) {
                    const row = downloadRow(page, entry.state);
                    await expect(row).toBeVisible();
                    const needsUser = ["retrying", "failed", "interrupted"].includes(entry.state);
                    await expectHeightBetween(
                        row,
                        56,
                        needsUser ? 130 : 84,
                        `${entry.state} download row at ${viewport.name}px`
                    );
                    await expectSingleLine(
                        row.getByTestId("transfer-state-pill"),
                        `${entry.state} pill`
                    );
                    await expectTextScale(row.getByTestId("transfer-state-pill"), TYPE.pillSm);
                    // A download has no Pause; at most two icon buttons; every button is 32 px.
                    await expect(row.getByRole("button", { name: "Pause" })).toHaveCount(0);
                    expect(
                        await row.locator("button:not([data-action=more])").count(),
                        `${entry.state} icon buttons`
                    ).toBeLessThanOrEqual(2);
                    const buttons = row.getByRole("button");
                    for (let b = 0; b < (await buttons.count()); b++) {
                        await expectTargetSize(buttons.nth(b), 32, `${entry.state} button ${b}`);
                    }
                    const ratio = await contrastRatio(
                        row.getByTestId("transfer-state-pill"),
                        panel
                    );
                    expect(
                        ratio,
                        `${entry.state} pill contrast ${ratio.toFixed(2)}`
                    ).toBeGreaterThan(4.5);
                }

                // The sentence is a line for the states that need the user, a tooltip for the others.
                await expect(downloadRow(page, "interrupted")).toContainText(
                    "Download the file again"
                );
                await expect(downloadRow(page, "active")).not.toContainText("Writing the file");
                await expect(
                    downloadRow(page, "active").getByTestId("transfer-state-pill")
                ).toHaveAttribute("title", /Writing the file to your computer/);
                await expect(page.getByTestId("download-no-resume")).toBeVisible();

                await expectNoHorizontalOverflow(page, panel);
                await expectNoSeriousA11yViolations(page, "[data-testid=transfer-panel]");
                await shot(
                    page,
                    `${info.project.name}-${viewport.name}-${theme}-panel-downloads`,
                    panel
                );
            });

            test(`Downloads segment at ${viewport.name}px, ${theme}`, async ({ page }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme, PAGE);
                await page.getByRole("tab", { name: "Downloads" }).click();
                await expect(page.getByTestId("transfers-downloads-empty")).toBeVisible();
                await expectNoSeriousA11yViolations(page, "[data-testid=transfers-page]");
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-downloads-empty`);

                await seedDownloads(page);
                await expect(page.getByTestId("download-row")).toHaveCount(STATES.length + 1);
                const wide = viewport.width >= 1024;
                if (wide) await expect(page.getByTestId("transfer-columns")).toBeVisible();
                else await expect(page.getByTestId("transfer-columns")).toBeHidden();
                for (const entry of STATES) {
                    const row = downloadRow(page, entry.state);
                    const needsUser = ["retrying", "failed", "interrupted"].includes(entry.state);
                    await expectHeightBetween(
                        row,
                        wide ? 40 : 56,
                        wide ? (needsUser ? 96 : 64) : needsUser ? 130 : 84,
                        `${entry.state} row`
                    );
                    await expectSingleLine(row.getByTestId("transfer-state-pill"), "pill");
                }
                await expectNoHorizontalOverflow(page);
                await expectNoSeriousA11yViolations(page, "[data-testid=transfers-page]");
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-downloads`);
            });
        }
    }
});

test.describe("Download rows function", () => {
    test.beforeEach(async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
    });

    test("the Transfers button shows for downloads alone and counts them", async ({ page }) => {
        await open(page, "light");
        await expect(page.getByRole("button", { name: /^Transfers/ })).toHaveCount(0);
        await page.evaluate(async () => {
            const h = (window as any).__harness;
            const key = await h.beginDownload("scene/one.laz");
            await h.downloadStep(key, "start");
        });
        await expect(page.getByRole("button", { name: /^Transfers, 1 in progress/ })).toBeVisible();
    });

    test("Cancel is in the menu, Retry runs the surface's retry, Dismiss removes the row", async ({
        page,
    }) => {
        await open(page, "light");
        await page.evaluate(async () => {
            const h = (window as any).__harness;
            h.clearDownloads();
            const a = await h.beginDownload("scene/a.laz");
            await h.downloadStep(a, "start");
            const b = await h.beginDownload("scene/b.laz");
            await h.downloadStep(b, "start");
            await new Promise((resolve) => setTimeout(resolve, 80));
            await h.downloadStep(b, "fail");
            h.setOpen(true);
        });
        await expect(downloadRow(page, "failed")).toBeVisible();
        await downloadRow(page, "failed").getByRole("button", { name: "Retry" }).click();
        expect(await page.evaluate(() => (window as any).__harness.downloadRetries)).toHaveLength(
            1
        );

        const active = downloadRow(page, "active");
        await active.getByRole("button", { name: /^More actions for / }).click();
        await expect(page.getByRole("menuitem")).toHaveText(["Cancel"]);
        await page.getByRole("menuitem", { name: "Cancel" }).click();
        await expect(downloadRow(page, "cancelled")).toBeVisible();
        await downloadRow(page, "cancelled").getByRole("button", { name: "Dismiss" }).click();
        await expect(page.locator('[data-download-state="cancelled"]')).toHaveCount(0);
    });

    test("a finished download raises a toast; an interrupted one after a reload raises none", async ({
        page,
    }) => {
        await open(page, "light");
        await page.evaluate(async () => {
            const h = (window as any).__harness;
            h.clearDownloads();
            const key = await h.beginDownload("scene/done.laz");
            await h.downloadStep(key, "start");
            await new Promise((resolve) => setTimeout(resolve, 80));
            await h.downloadStep(key, "succeed");
        });
        await expect(page.getByText("Download complete")).toBeVisible();
        await page.evaluate(() => (window as any).__harness.setOpen(true));
        await page.evaluate(() => (window as any).__harness.interruptDownload("scene/gone.laz"));
        await expect(downloadRow(page, "interrupted")).toBeVisible();
        await expect(page.getByText("Download interrupted")).toHaveCount(0);
    });

    test("a download that was running when the page reloads comes back Interrupted (W6-D6)", async ({
        page,
    }) => {
        await open(page, "light");
        await page.evaluate(async () => {
            const h = (window as any).__harness;
            h.clearDownloads();
            const key = await h.beginDownload("scene/running-capture.laz");
            await h.downloadStep(key, "start");
            await new Promise((resolve) => setTimeout(resolve, 80));
            await h.downloadStep(key, "progress");
        });
        // A real reload: the in-memory queue is gone, the stored row (text and numbers) is not.
        await page.reload();
        await page.waitForFunction(() => (window as any).__harness?.setDark);
        await page.evaluate(() => (window as any).__harness.setOpen(true));
        const row = downloadRow(page, "interrupted");
        await expect(row).toBeVisible();
        await expect(row).toContainText("scene/running-capture.laz");
        await expect(row).toContainText("Download the file again");
        // Nothing but text and numbers is stored: no URL, token or file bytes.
        const stored = await page.evaluate(() =>
            Object.entries(sessionStorage)
                .filter(([key]) => key.startsWith("vams.transfers.downloads"))
                .map(([, value]) => value)
                .join("")
        );
        expect(stored).not.toMatch(/https?:|X-Amz|token|Bearer/i);
    });

    test("uploads and downloads share one cap of at most 6 running transfers", async ({ page }) => {
        await open(page, "light");
        await page.evaluate(async () => {
            const h = (window as any).__harness;
            h.clearDownloads();
            for (let i = 0; i < 10; i++) {
                const key = await h.beginDownload(`scene/many-${i}.laz`);
                await h.downloadStep(key, "start");
            }
            h.setOpen(true);
        });
        await expect(page.getByTestId("download-row")).toHaveCount(10);
        await expect
            .poll(() => page.locator('[data-download-state="active"]').count())
            .toBeGreaterThan(0);
        expect(await page.locator('[data-download-state="active"]').count()).toBeLessThanOrEqual(6);
        expect(await page.locator('[data-download-state="queued"]').count()).toBeGreaterThan(0);
    });

    test("long file names and many downloads stay inside the page", async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        await open(page, "light", PAGE);
        await page.getByRole("tab", { name: "Downloads" }).click();
        await page.evaluate(async () => {
            const h = (window as any).__harness;
            h.clearDownloads();
            for (let i = 0; i < 30; i++) {
                const key = await h.beginDownload(
                    `${"nested-folder/".repeat(6)}very-long-capture-name-${i}.laz`
                );
                if (i % 3 === 0) await h.downloadStep(key, "start");
            }
        });
        await expect(page.getByTestId("download-row")).toHaveCount(30);
        await expectNoHorizontalOverflow(page);
    });

    test("a plain browser download (Safari, Firefox, no-Range bucket) is listed and says it cannot resume", async ({
        page,
    }) => {
        await open(page, "light");
        await page.evaluate(() => {
            const h = (window as any).__harness;
            h.clearDownloads();
            h.startPlainDownload("scene/plain-capture.laz");
            h.setOpen(true);
        });
        const row = downloadRow(page, "handedOff");
        await expect(row).toBeVisible();
        await expect(row).toContainText("scene/plain-capture.laz");
        await expect(row.getByTestId("transfer-state-pill")).toHaveText("Handed to browser");
        await expect(row.getByTestId("download-handoff")).toContainText(
            /browser.*download list.*cannot pick up/s
        );
        // The browser owns the file: no progress bar, no Pause, no Cancel.
        await expect(row.getByRole("progressbar")).toHaveCount(0);
        await expect(row.getByRole("button", { name: "Pause" })).toHaveCount(0);
        await expect(row.getByRole("button", { name: /Cancel/ })).toHaveCount(0);
        // The Transfers button shows for this download alone.
        await expect(page.getByRole("button", { name: /^Transfers/ })).toBeVisible();

        // Retry starts the plain download again: a new link is requested and the row is replaced.
        await row.getByRole("button", { name: "Retry" }).click();
        await expect
            .poll(() => page.evaluate(() => (window as any).__harness.downloadRetries.length))
            .toBe(1);
        await expect(page.getByTestId("download-row")).toHaveCount(1);

        await downloadRow(page, "handedOff").getByRole("button", { name: "Dismiss" }).click();
        await expect(page.getByTestId("download-row")).toHaveCount(0);
    });

    test("Retry of a plain download that the API refuses shows the reason on the row", async ({
        page,
    }) => {
        await open(page, "light");
        await page.evaluate(() => {
            const h = (window as any).__harness;
            h.clearDownloads();
            h.startPlainDownload("scene/quarantined.laz", true);
            h.setOpen(true);
        });
        const row = downloadRow(page, "handedOff");
        await row.getByRole("button", { name: "Retry" }).click();
        await expect(row).toContainText("Download refused (403): File is quarantined");
        await expect(page.getByTestId("download-row")).toHaveCount(1);
        await expect(row.getByRole("button", { name: "Retry" })).toBeVisible();
    });

    test("a streaming download, a plain download and a Download Folder fallback each get a row", async ({
        page,
    }) => {
        await open(page, "light");
        await page.evaluate(async () => {
            const h = (window as any).__harness;
            h.clearDownloads();
            // Streaming (Chrome, Edge)
            const streamed = await h.beginDownload("scene/streamed.laz");
            await h.downloadStep(streamed, "start");
            // Download Folder file on a bucket without Range: a whole-file item that cannot resume
            const folderFile = await h.beginDownload("scene/folder-file.laz");
            await h.downloadStep(folderFile, "start");
            await h.downloadStep(folderFile, "notResumable");
            // Download File without the File System Access API
            h.startPlainDownload("scene/plain.laz");
            h.setOpen(true);
        });
        await expect(page.getByTestId("download-row")).toHaveCount(3);
        await expect(page.getByTestId("download-no-resume")).toHaveCount(1);
        await expect(page.getByTestId("download-handoff")).toHaveCount(1);
    });
});
