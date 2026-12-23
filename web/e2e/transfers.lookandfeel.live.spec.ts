/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Look and feel of the Transfers surfaces on a DEPLOYED app (#1528, wave 6b): the Transfers page (all
 * segments the role sees) and the top-bar panel, measured element by element against the design spec
 * (`e2e/support/lookAndFeel.ts`: type scale, spacing scale, 32 px icon targets, at most two icon actions
 * per row, no overflow or overlap, background to the window's bottom, axe).
 *
 * The six `*.lookandfeel.spec.ts` specs measure the same rules on the local harness
 * (`playwright.harness.config.ts`). This one runs under the main config, with the e2e suite's base URL
 * (`E2E_BASE_URL`, required by `playwright.config.ts`, so a run with no deployment configured does not
 * start) and its sign-in setup (`auth.setup.ts`). It also skips with the reason when the page it was
 * pointed at is not the VAMS app (no top bar) and when the deployment has no upload sessions.
 *
 * Data: the page cases need none. The row cases measure the rows that exist. The download case makes
 * its own small scratch asset and downloads it to a folder of the origin private file system
 * (Chromium only, as `download.range-resume.spec.ts`), so a real download row is measured on every
 * deployment. Opt-in variable: `E2E_SHOT_DIR` saves screenshots.
 *
 * Not covered here: the Archive delete/cancel dialog (it needs a download job, and Download as Zip is
 * off on some deployments), and WebKit.
 */

import { expect, Locator, Page, test as base } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    gotoFresh,
    openFileManager,
    readFeaturesEnabled,
    selectTreePath,
} from "./support/fixtures";
import {
    TYPE,
    computed,
    contrastRatio,
    expectNoBackgroundSeam,
    expectNoHorizontalOverflow,
    expectNoOverlap,
    expectNoSeriousA11yViolations,
    expectOnSpacingScale,
    expectSingleLine,
    expectTargetSize,
    expectTextScale,
} from "./support/lookAndFeel";
import { expect as scratchExpect, test as scratchTest, uniqueSuffix } from "./support/scratchData";

const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/live` : undefined;
const VIEWPORTS = [
    { name: "390", width: 390, height: 900 },
    { name: "768", width: 768, height: 900 },
    { name: "1440", width: 1440, height: 900 },
] as const;
const THEMES = ["light", "dark"] as const;
const FOLDER = "e2e-live-laf-target";

async function setTheme(page: Page, theme: "light" | "dark") {
    await page.evaluate((dark) => {
        for (const el of [document.documentElement, document.body]) {
            el.classList.toggle("awsui-dark-mode", dark);
        }
    }, theme === "dark");
}

async function shot(page: Page, name: string) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`), fullPage: true });
}

/** The deployment has upload sessions and the page opens for this role; otherwise skip with the reason. */
async function openTransfersPage(page: Page) {
    await gotoFresh(page, "/#/");
    const bar = page.locator("#headerWrapper");
    const isApp = await bar
        .waitFor({ state: "visible", timeout: 60_000 })
        .then(() => true)
        .catch(() => false);
    base.skip(!isApp, "E2E_BASE_URL does not serve the VAMS app (no top bar)");
    await expect.poll(() => readFeaturesEnabled(page), { timeout: 30_000 }).not.toBeNull();
    const features = (await readFeaturesEnabled(page)) ?? [];
    base.skip(!features.includes("UPLOADSESSIONS"), "This deployment has no upload sessions");
    await gotoFresh(page, "/#/transfers");
    const heading = page.getByRole("heading", { level: 1, name: "Transfers" });
    const denied = page.getByText("You do not have access to this page", { exact: true });
    await expect(heading.or(denied)).toBeVisible({ timeout: 60_000 });
    base.skip(await denied.isVisible(), "This login's role does not allow the Transfers page");
}

/**
 * One row of the transfers list measured against the design spec: its name, caption and pill scales, its
 * height, one-line pill, at most two icon buttons (the overflow menu excepted), 32 px targets, spacing
 * on the scale, and the pill's contrast.
 */
async function expectRowMatchesSpec(row: Locator, under: Locator, label: string, wide: boolean) {
    await expectTextScale(row.locator("p").first(), TYPE.rowTitle);
    await expectTextScale(row.getByTestId("transfer-state-pill"), TYPE.pillSm);
    await expectSingleLine(row.getByTestId("transfer-state-pill"), `${label} pill`);
    const caption = row.locator("p.text-xs").last();
    if (await caption.count()) await expectTextScale(caption, TYPE.caption);
    await expectOnSpacingScale(row, `${label} row`);
    const box = (await row.boundingBox())!;
    expect(box.height, `${label} row is ${box.height}px high`).toBeGreaterThanOrEqual(
        wide ? 40 : 56
    );
    expect(box.height, `${label} row is ${box.height}px high`).toBeLessThanOrEqual(
        wide ? 110 : 150
    );
    expect(
        await row.locator("button:not([data-action=more])").count(),
        `${label}: icon actions`
    ).toBeLessThanOrEqual(2);
    const buttons = row.getByRole("button");
    for (let b = 0; b < (await buttons.count()); b++) {
        await expectTargetSize(buttons.nth(b), 32, `${label} button ${b}`);
    }
    const ratio = await contrastRatio(row.getByTestId("transfer-state-pill"), under);
    expect(ratio, `${label} pill contrast ${ratio.toFixed(2)}`).toBeGreaterThan(4.5);
}

async function expectIconFocusRing(button: Locator, page: Page) {
    await button.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    const style = await button.evaluate((el) => {
        const cs = getComputedStyle(el);
        return {
            outline: cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) > 0,
            shadow: cs.boxShadow !== "none",
        };
    });
    expect(style.outline || style.shadow, "icon button shows no focus ring").toBe(true);
}

base.describe("Transfers page on the deployed app", () => {
    for (const viewport of VIEWPORTS) {
        for (const theme of THEMES) {
            base(
                `page, segments and rows at ${viewport.name}px, ${theme}`,
                async ({ page }, info) => {
                    await page.setViewportSize({ width: viewport.width, height: viewport.height });
                    await openTransfersPage(page);
                    await setTheme(page, theme);
                    const shell = page.getByTestId("transfers-page");
                    const wide = viewport.width >= 1024;

                    // Page header: the title scale every page title measures, the body line under it, the
                    // shell's gutters, and the tab labels.
                    await expectTextScale(shell.locator("h1"), TYPE.pageTitle);
                    await expectTextScale(shell.locator("h1 + p"), TYPE.body);
                    expect(await computed(shell, ["paddingLeft", "paddingTop"])).toEqual({
                        paddingLeft: "20px",
                        paddingTop: "12px",
                    });
                    await expectTextScale(page.getByRole("tab", { name: "Uploads" }), TYPE.button);
                    await expectNoHorizontalOverflow(page);
                    await expectNoBackgroundSeam(page, "transfers-page");

                    // Uploads: the rows the browser holds (none on a clean session), else the empty state.
                    const uploadRows = page.getByTestId("transfer-row");
                    if (await uploadRows.count()) {
                        for (let i = 0; i < Math.min(await uploadRows.count(), 5); i++) {
                            await expectRowMatchesSpec(
                                uploadRows.nth(i),
                                shell,
                                `upload ${i}`,
                                wide
                            );
                        }
                        await expectNoOverlap(uploadRows);
                    } else {
                        await expect(page.getByTestId("transfers-uploads-empty")).toBeVisible();
                        await expectTextScale(
                            page.getByTestId("transfers-uploads-empty").locator("p").first(),
                            TYPE.rowTitle
                        );
                    }
                    await expectNoSeriousA11yViolations(page, "[data-testid=transfers-page]");
                    await shot(page, `${info.project.name}-${viewport.name}-${theme}-uploads`);

                    // Downloads.
                    await page.getByRole("tab", { name: "Downloads" }).click();
                    await expectNoBackgroundSeam(page, "transfers-page");
                    const downloadRows = page.getByTestId("download-row");
                    if (await downloadRows.count()) {
                        for (let i = 0; i < Math.min(await downloadRows.count(), 5); i++) {
                            await expectRowMatchesSpec(
                                downloadRows.nth(i),
                                shell,
                                `download ${i}`,
                                wide
                            );
                        }
                    } else {
                        await expect(page.getByTestId("transfers-downloads-empty")).toBeVisible();
                    }
                    await expectNoHorizontalOverflow(page);
                    await expectNoSeriousA11yViolations(page, "[data-testid=transfers-page]");
                    await shot(page, `${info.project.name}-${viewport.name}-${theme}-downloads`);

                    // Archive: only when the deployment and the role offer it.
                    const archive = page.getByRole("tab", { name: "Archive" });
                    if (await archive.count()) {
                        await archive.click();
                        const view = page.getByTestId("archive-view");
                        await expect(view).toBeVisible();
                        const refresh = view.getByRole("button", {
                            name: "Refresh download queue",
                        });
                        await expectTargetSize(refresh, 32, "refresh");
                        await expectNoHorizontalOverflow(page);
                        await expectNoBackgroundSeam(page, "transfers-page");
                        const archiveRows = page.getByTestId("archive-row");
                        if (await archiveRows.count()) {
                            if (viewport.width >= 1280) {
                                await expectTextScale(
                                    page.getByTestId("archive-columns").locator("span").first(),
                                    { fontSize: "12px", lineHeight: "16px", fontWeight: "700" }
                                );
                            }
                            await expectTextScale(
                                archiveRows.first().getByTestId("transfer-state-pill"),
                                TYPE.pillSm
                            );
                            for (let i = 0; i < Math.min(await archiveRows.count(), 5); i++) {
                                const row = archiveRows.nth(i);
                                expect(
                                    await row.locator("button:not([data-action=more])").count()
                                ).toBeLessThanOrEqual(2);
                                const buttons = row.getByRole("button");
                                for (let b = 0; b < (await buttons.count()); b++) {
                                    await expectTargetSize(
                                        buttons.nth(b),
                                        32,
                                        `archive ${i} button ${b}`
                                    );
                                }
                            }
                        }
                        await expectNoSeriousA11yViolations(page, "[data-testid=transfers-page]");
                        await shot(page, `${info.project.name}-${viewport.name}-${theme}-archive`);
                    }
                }
            );
        }
    }
});

scratchTest.describe("A real download row on the deployed app", () => {
    scratchTest.use({ viewport: { width: 1440, height: 900 } });

    scratchTest(
        "the panel and Downloads rows match the design spec and name the asset",
        async ({ page, scratch, browserName }, info) => {
            scratchTest.skip(
                browserName !== "chromium",
                "The File System Access API is Chromium only"
            );
            await page.addInitScript((folder: string) => {
                (window as any).showDirectoryPicker = async () => {
                    const root = await navigator.storage.getDirectory();
                    return root.getDirectoryHandle(folder, { create: true });
                };
            }, FOLDER);
            await openTransfersPage(page);
            const assetName = `e2e-live-laf-${uniqueSuffix()}`;
            const id = await scratch.createAssetViaSession(assetName, {
                files: [{ key: "folder/laf.txt", content: `laf ${uniqueSuffix()}\n`.repeat(2000) }],
            });
            await openFileManager(page, scratch.databaseId, id);
            await selectTreePath(page, "folder");
            await page.getByRole("button", { name: "Export" }).click();
            await page.getByRole("menuitem", { name: "Download Folder" }).click();
            await page.getByRole("button", { name: /Start Download|Restart Download/ }).click();

            await page.getByRole("button", { name: /^Transfers/ }).click({ timeout: 60_000 });
            const panel = page.getByTestId("transfer-panel");
            const panelRow = panel.getByTestId("download-row");
            await scratchExpect(panelRow).toHaveCount(1, { timeout: 60_000 });
            await scratchExpect(panelRow).toHaveAttribute("data-download-state", "succeeded", {
                timeout: 60_000,
            });

            // Panel: heading scale, the row, and the asset's name (never the bare id) in its caption.
            await expectTextScale(panel.locator("h2"), TYPE.title);
            await expectOnSpacingScale(panel, "panel");
            await expectRowMatchesSpec(panelRow, panel, "panel download", false);
            await scratchExpect(panelRow).toContainText(assetName);
            await expectIconFocusRing(panelRow.getByRole("button", { name: "Dismiss" }), page);
            await expectNoHorizontalOverflow(page, panel);
            await expectNoSeriousA11yViolations(page, "[data-testid=transfer-panel]");
            await shot(page, `${info.project.name}-1440-panel-download`);
            await page.keyboard.press("Escape");

            // Page: the same row in the Downloads segment.
            await page.evaluate(() => {
                window.location.hash = "#/transfers";
            });
            await page.getByRole("tab", { name: "Downloads" }).click();
            const shell = page.getByTestId("transfers-page");
            const pageRow = page.getByTestId("download-row");
            await scratchExpect(pageRow).toHaveCount(1);
            await expectRowMatchesSpec(pageRow, shell, "page download", true);
            await scratchExpect(pageRow).toContainText(assetName);
            await expectNoBackgroundSeam(page, "transfers-page");
            await expectNoSeriousA11yViolations(page, "[data-testid=transfers-page]");
            await shot(page, `${info.project.name}-1440-page-download`);

            await page.evaluate(async (folder: string) => {
                const root = await navigator.storage.getDirectory();
                await root.removeEntry(folder, { recursive: true }).catch(() => undefined);
            }, FOLDER);
        }
    );
});
