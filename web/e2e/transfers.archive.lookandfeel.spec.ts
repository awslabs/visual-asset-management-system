/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Look and feel and function of the Processed Download Queue under Downloads on the Transfers page (#2931 of #1528), and the
 * page background below the content of every segment, in Chromium and Firefox at 390, 768 and 1440 px,
 * light and dark.
 *
 * It runs against the Vite harness page `e2e/harness/transfers-page.html` (the page inside the app's
 * Cloudscape `AppLayout`, as the router renders it) with
 * `npx playwright test -c playwright.harness.config.ts`: the real page and a stubbed API
 * (`window.__harnessConfig`). Opt-in variable: `E2E_SHOT_DIR` saves a screenshot of each case.
 */
import { expect, Locator, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    expectNoBackgroundSeam,
    expectHeightBetween,
    expectNoHorizontalOverflow,
    expectNoSeriousA11yViolations,
    expectTargetSize,
} from "./support/lookAndFeel";

const PAGE = "/e2e/harness/transfers-page.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/2931` : undefined;
const VIEWPORTS = [
    { name: "390", width: 390, height: 844 },
    { name: "768", width: 768, height: 1024 },
    { name: "1440", width: 1440, height: 900 },
] as const;
const THEMES = ["light", "dark"] as const;
const ROUTES = [
    "GET /download/zip",
    "POST /database/{databaseId}/assets/{assetId}/download/zip/{requestId}/url",
    "DELETE /database/{databaseId}/assets/{assetId}/download/zip/{requestId}",
];

const job = (requestId: string, status: string, over: Record<string, unknown> = {}) => ({
    requestId,
    databaseId: "db1",
    assetId: "asset-1",
    assetName: "Boom Box",
    status,
    archiveFormat: "zip",
    compression: "deflate",
    archiveFileName: `archive-${requestId}.zip`,
    selectionSummary: { files: 2, folders: 0, wholeAsset: false },
    selectionPreview: [
        { type: "file", relativePath: "/models/a.glb" },
        { type: "file", relativePath: "/models/b.glb" },
    ],
    progress: { filesDone: 1, filesTotal: 2, bytesDone: 10, bytesTotal: 40 },
    archiveSizeBytes: 2048,
    createdAt: "2026-12-20T10:15:00Z",
    expiresAt: "2099-01-01T00:00:00Z",
    ...over,
});

const ALL_STATUSES = [
    job("1", "QUEUED"),
    job("2", "RUNNING"),
    job("3", "SUCCEEDED"),
    job("4", "FAILED", { errorMessage: "The archive could not be finished: out of space." }),
    job("5", "CANCELLED", { cancelledBy: "execution" }),
    job("6", "SUCCEEDED", {
        archiveFileName:
            "a-very-long-archive-name-with-no-spaces-that-keeps-going-and-going-and-going.zip",
        assetName: "An_extremely_long_asset_name_without_any_spaces_at_all_to_test_wrapping",
        selectionSummary: { wholeAsset: true },
        selectionPreview: [],
    }),
];

interface Config {
    features?: string[];
    apiRoutes?: string[];
    zipJobs?: unknown[];
}
const FULL: Config = {
    features: ["UPLOADSESSIONS", "ZIPDOWNLOADS"],
    apiRoutes: ROUTES,
    zipJobs: ALL_STATUSES,
};

async function open(page: Page, theme: "light" | "dark", config: Config = FULL) {
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), config);
    await page.goto(PAGE);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

/** Opens Downloads, where the Processed Download Queue sits below the active downloads. */
async function openArchive(page: Page, theme: "light" | "dark", config: Config = FULL) {
    await open(page, theme, config);
    await page.getByRole("tab", { name: "Downloads" }).click();
    await expect(page.getByTestId("transfers-processed-queue")).toBeVisible();
}

async function shot(page: Page, name: string) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`), fullPage: true });
}

const expectNoSeam = (page: Page) => expectNoBackgroundSeam(page, "transfers-page");

const rows = (page: Page) => page.getByTestId("archive-row");
const rowFor = (page: Page, name: string): Locator => rows(page).filter({ hasText: name }).first();

test.describe("Processed Download Queue look and feel", () => {
    for (const viewport of VIEWPORTS) {
        for (const theme of THEMES) {
            test(`every status at ${viewport.name}px, ${theme}`, async ({ page }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await openArchive(page, theme);
                await expect(rows(page)).toHaveCount(ALL_STATUSES.length);
                const view = page.getByTestId("archive-view");

                // The wide row and its column header from 1280 px, the compact row below.
                const wide = viewport.width >= 1280;
                if (wide) await expect(page.getByTestId("archive-columns")).toBeVisible();
                else await expect(page.getByTestId("archive-columns")).toBeHidden();

                // Search and refresh sit together on the left, like the orchestration filter bar.
                const search = view.getByRole("textbox", { name: "Search download jobs" });
                const refresh = view.getByRole("button", { name: "Refresh download queue" });
                const s = (await search.boundingBox())!;
                const r = (await refresh.boundingBox())!;
                expect(Math.abs(s.y + s.height / 2 - (r.y + r.height / 2))).toBeLessThan(2);
                expect(r.x).toBeGreaterThan(s.x + s.width);
                await expectTargetSize(refresh, 32, "refresh");

                // Every status has its pill.
                for (const [id, label] of [
                    ["1", "Queued"],
                    ["2", "Preparing"],
                    ["3", "Ready"],
                    ["4", "Failed"],
                    ["5", "Cancelled"],
                ]) {
                    await expect(
                        rowFor(page, `archive-${id}.zip`).getByTestId("transfer-state-pill")
                    ).toHaveText(label);
                }
                await expect(rowFor(page, "archive-2.zip").getByRole("progressbar")).toBeVisible();
                await expect(rowFor(page, "archive-2.zip")).toContainText("1 of 2 files");
                await expect(rowFor(page, "archive-4.zip")).toContainText("out of space");
                await expect(rowFor(page, "archive-5.zip")).toContainText(
                    "Cancelled from workflow executions"
                );

                // Type scale: every text in the rows is 12 or 14 px.
                const sizes = await rows(page).evaluateAll((items) => {
                    const found = new Set<string>();
                    for (const item of items)
                        for (const el of Array.from(item.querySelectorAll("*")))
                            if (
                                Array.from(el.childNodes).some(
                                    (n) => n.nodeType === 3 && n.textContent?.trim()
                                )
                            )
                                found.add(getComputedStyle(el).fontSize);
                    return Array.from(found);
                });
                for (const size of sizes) expect(["12px", "14px"]).toContain(size);

                // Row height: one compact row stays short; nothing overflows sideways.
                if (wide) {
                    await expectHeightBetween(rowFor(page, "archive-3.zip"), 40, 96);
                }
                await expectNoHorizontalOverflow(page, view);

                // Icon actions are 32 px targets; a finished row has Download and Delete.
                const done = rowFor(page, "archive-3.zip");
                await expectTargetSize(
                    done.getByRole("button", { name: "Download archive-3.zip" }),
                    32,
                    "download"
                );
                await expectTargetSize(
                    done.getByRole("button", { name: "Delete archive-3.zip" }),
                    32,
                    "delete"
                );
                await expect(
                    rowFor(page, "archive-2.zip").getByRole("button", {
                        name: "More actions for archive-2.zip",
                    })
                ).toBeVisible();

                await expectNoSeriousA11yViolations(page, '[data-testid="transfers-page"]');
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-archive-view`);
            });

            test(`empty archive and no page seam at ${viewport.name}px, ${theme}`, async ({
                page,
            }, info) => {
                await page.setViewportSize({ width: viewport.width, height: 900 });
                await openArchive(page, theme, { ...FULL, zipJobs: [] });
                await expect(page.getByText("No download jobs", { exact: true })).toBeVisible();
                await expectNoSeam(page);
                await expectNoSeriousA11yViolations(page, '[data-testid="transfers-page"]');
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-archive-empty`);
            });

            test(`no background seam below the content, every segment, at ${viewport.name}px, ${theme}`, async ({
                page,
            }) => {
                await page.setViewportSize({ width: viewport.width, height: 900 });
                await open(page, theme);
                // Uploads: its empty state, and the loaded segments after it.
                await expect(page.getByTestId("transfers-uploads-empty")).toBeVisible();
                await expectNoSeam(page);
                await page.getByRole("tab", { name: "Downloads" }).click();
                await expect(page.getByTestId("transfers-downloads-empty")).toBeVisible();
                await expect(rows(page)).toHaveCount(ALL_STATUSES.length);
                await expectNoSeam(page);
            });
        }
    }
});

test.describe("Processed Download Queue archives in Active downloads (owner 2026-12-31)", () => {
    for (const theme of THEMES) {
        test(`downloading a ready archive lists it in Active downloads and in the panel, ${theme}`, async ({
            page,
        }) => {
            await page.setViewportSize({ width: 1440, height: 900 });
            // No save dialog in a headless run: the browser downloads the archive itself, which the
            // queue lists as a row handed to the browser (the same path as a file in Firefox).
            await page.addInitScript(() => {
                (window as any).showSaveFilePicker = undefined;
            });
            await openArchive(page, theme);
            const active = page.getByTestId("transfers-active-downloads");
            await expect(active.getByTestId("download-row")).toHaveCount(0);
            await page.getByRole("button", { name: "Download archive-3.zip" }).click();
            const row = active.getByTestId("download-row");
            await expect(row).toHaveCount(1);
            await expect(row).toContainText("archive-3.zip");
            await expect(row).toContainText("Processed download · Boom Box");
            // The link came from the existing download-URL call for that job.
            const calls = await page.evaluate(() => (window as any).__harness.apiCalls ?? []);
            expect(
                calls.some(
                    (c: any) =>
                        c.method === "POST" && /download\/zip\/3\/url$/.test(c.path as string)
                )
            ).toBe(true);
            // The top-bar panel lists it too.
            await page.evaluate(() => (window as any).__harness.setPanelOpen(true));
            const panel = page.getByTestId("transfer-panel");
            await expect(panel.getByTestId("download-row")).toHaveCount(1);
            await expect(panel.getByTestId("download-row")).toContainText("archive-3.zip");
            await expectNoHorizontalOverflow(page);
            await shot(page, `active-archive-${theme}`);
        });
    }
});

test.describe("Processed Download Queue function", () => {
    test("the queue is absent with Download as Zip off, and with a role that cannot list jobs", async ({
        page,
        browser,
    }) => {
        await open(page, "light", { ...FULL, features: ["UPLOADSESSIONS"] });
        await page.getByRole("tab", { name: "Downloads" }).click();
        await expect(page.getByTestId("transfers-active-downloads")).toBeVisible();
        await expect(page.getByTestId("transfers-processed-queue")).toHaveCount(0);

        const denied = await browser.newPage();
        await open(denied, "light", { ...FULL, apiRoutes: ["GET /transfers"] });
        await denied.getByRole("tab", { name: "Downloads" }).click();
        await expect(denied.getByTestId("transfers-active-downloads")).toBeVisible();
        await expect(denied.getByTestId("transfers-processed-queue")).toHaveCount(0);
        await denied.close();
    });

    test("search narrows the rows and clears; refresh reads the list again", async ({ page }) => {
        await openArchive(page, "light");
        await expect(rows(page)).toHaveCount(ALL_STATUSES.length);
        const search = page.getByRole("textbox", { name: "Search download jobs" });
        await search.fill("archive-4");
        await expect(rows(page)).toHaveCount(1);
        await search.fill("nothing-matches-this");
        await expect(page.getByText("No matching download jobs")).toBeVisible();
        await page.getByRole("button", { name: "Clear search" }).click();
        await expect(rows(page)).toHaveCount(ALL_STATUSES.length);

        await page.evaluate(() => {
            (window as any).__harnessConfig.zipJobs = [(window as any).__harnessConfig.zipJobs[2]];
        });
        await page.getByRole("button", { name: "Refresh download queue" }).click();
        await expect(rows(page)).toHaveCount(1);
    });

    test("a running job is polled to Ready", async ({ page }) => {
        await openArchive(page, "light", { ...FULL, zipJobs: [job("2", "RUNNING")] });
        await expect(rowFor(page, "archive-2.zip")).toContainText("Preparing");
        await page.evaluate(() => {
            (window as any).__harnessConfig.zipJobs = [
                { ...(window as any).__harnessConfig.zipJobs[0], status: "SUCCEEDED" },
            ];
        });
        await expect(rowFor(page, "archive-2.zip")).toContainText("Ready", { timeout: 15000 });
    });

    test("cancel and delete ask first; Keep leaves the job alone", async ({ page }) => {
        await openArchive(page, "light");
        const running = rowFor(page, "archive-2.zip");
        await running.getByRole("button", { name: "More actions for archive-2.zip" }).click();
        await page.getByRole("menuitem", { name: "Cancel" }).click();
        const dialog = page.getByRole("dialog");
        await expect(dialog).toContainText("Stop preparing archive-2.zip?");
        await dialog.getByRole("button", { name: "Keep it" }).click();
        await expect(dialog).toHaveCount(0);

        await rowFor(page, "archive-3.zip")
            .getByRole("button", { name: "Delete archive-3.zip" })
            .click();
        await expect(page.getByRole("dialog")).toContainText("cannot be recovered");
        await page.getByRole("dialog").getByRole("button", { name: "Keep", exact: true }).click();
        await expect(rows(page)).toHaveCount(ALL_STATUSES.length);
    });

    test("Download is off with the reason when the role cannot create a link", async ({ page }) => {
        await openArchive(page, "light", { ...FULL, apiRoutes: ["GET /download/zip"] });
        const button = rowFor(page, "archive-3.zip").getByRole("button", {
            name: "Download archive-3.zip",
        });
        await expect(button).toBeDisabled();
        await expect(button.locator("xpath=..")).toHaveAttribute(
            "title",
            /does not allow downloading archives/
        );
    });

    test("the selection list opens inside the row and reads in the same scale", async ({
        page,
    }) => {
        await openArchive(page, "light");
        const row = rowFor(page, "archive-3.zip");
        await row.getByText("2 files").click();
        await expect(row.getByText("/models/a.glb")).toBeVisible();
    });
});
