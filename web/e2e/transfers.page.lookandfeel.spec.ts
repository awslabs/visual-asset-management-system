/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Look and feel and function of the Transfers page (#2931, part of #1528), in Chromium and Firefox at
 * 390, 768 and 1440 px, light and dark.
 *
 * It runs against the Vite harness page `e2e/harness/transfers-page.html` with
 * `npx playwright test -c playwright.harness.config.ts`: the real page and transfer engine, an
 * in-memory session server and a stubbed API (`window.__harnessConfig` and `window.__harness.api`), so
 * it needs no deployment, no sign-in and no data. The main suite config ignores it; the live run is
 * `transfers.page.spec.ts`. Opt-in variable: `E2E_SHOT_DIR` saves a screenshot of each case.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    TYPE,
    computed,
    expectClippedTextHasTitle,
    expectHeightBetween,
    expectNoHorizontalOverflow,
    expectNoOverlap,
    expectNoSeriousA11yViolations,
    expectSingleLine,
    expectTargetSize,
    expectTextScale,
} from "./support/lookAndFeel";

const PAGE = "/e2e/harness/transfers-page.html";
const PANEL = "/e2e/harness/transfers.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/2931` : undefined;
const VIEWPORTS = [
    { name: "390", width: 390, height: 844 },
    { name: "768", width: 768, height: 1024 },
    { name: "1440", width: 1440, height: 900 },
] as const;
const THEMES = ["light", "dark"] as const;
const STATES = [
    "queued",
    "preparing",
    "active",
    "retrying",
    "paused",
    "offline",
    "needsFiles",
    "signInRequired",
    "finalizing",
    "succeeded",
    "failed",
    "cancelled",
    "expired",
] as const;
const NEEDS_USER = [
    "retrying",
    "paused",
    "offline",
    "needsFiles",
    "signInRequired",
    "failed",
    "expired",
];

interface Config {
    features?: string[];
    apiRoutes?: string[];
    webRoutes?: string[];
}
const FULL: Config = {
    features: ["UPLOADSESSIONS", "ZIPDOWNLOADS"],
    apiRoutes: ["GET /download/zip"],
};

async function open(
    page: Page,
    theme: "light" | "dark" = "light",
    config: Config = FULL,
    url = PAGE
) {
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), config);
    await page.goto(url);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

const seed = (page: Page, states: readonly string[], extra: Record<string, unknown> = {}) =>
    page.evaluate(
        ([list, more]) =>
            (window as any).__harness.seed(
                (list as string[]).map((state) => ({ state, extra: more }))
            ),
        [[...states], extra] as const
    );

const rowFor = (page: Page, state: string) =>
    page.locator(`[data-testid="transfer-row"][data-transfer-state="${state}"]`);

async function shot(page: Page, name: string) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`), fullPage: true });
}

test.describe("Transfers page look and feel", () => {
    for (const viewport of VIEWPORTS) {
        for (const theme of THEMES) {
            test(`uploads with every state at ${viewport.name}px, ${theme}`, async ({
                page,
            }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                await seed(page, STATES);
                const shell = page.getByTestId("transfers-page");
                await expect(page.getByTestId("transfer-row")).toHaveCount(STATES.length);

                // Page header on the orchestration scale and gutters.
                await expectTextScale(shell.locator("h1"), {
                    fontSize: "24px",
                    lineHeight: "30px",
                    fontWeight: "700",
                });
                await expectTextScale(shell.locator("h1 + p"), TYPE.body);
                const gutters = await computed(shell, ["paddingLeft", "paddingTop"]);
                expect(gutters).toEqual({ paddingLeft: "20px", paddingTop: "12px" });
                await expectTextScale(page.getByRole("tab", { name: "Uploads" }), TYPE.button);

                // Rows: the wide row on a large screen, the compact row below.
                const wide = viewport.width >= 1024;
                if (wide) await expect(page.getByTestId("transfer-columns")).toBeVisible();
                else await expect(page.getByTestId("transfer-columns")).toBeHidden();
                for (const state of STATES) {
                    const row = rowFor(page, state);
                    const needsUser = NEEDS_USER.includes(state);
                    if (wide) {
                        await expectHeightBetween(
                            row,
                            40,
                            needsUser ? 96 : 60,
                            `${state} wide row`
                        );
                    } else {
                        await expectHeightBetween(
                            row,
                            56,
                            needsUser ? 120 : 80,
                            `${state} row at ${viewport.name}px`
                        );
                    }
                    await expectSingleLine(row.getByTestId("transfer-state-pill"), `${state} pill`);
                    const icons = row.locator("button:not([data-action=more])");
                    expect(await icons.count(), `${state} icon buttons`).toBeLessThanOrEqual(2);
                    const buttons = row.getByRole("button");
                    for (let b = 0; b < (await buttons.count()); b++) {
                        await expectTargetSize(buttons.nth(b), 32, `${state} button ${b}`);
                    }
                }
                await expectNoOverlap(page.getByTestId("transfer-row"));
                await expectNoHorizontalOverflow(page);
                await expectClippedTextHasTitle(shell);
                await expectNoSeriousA11yViolations(page, "[data-testid=transfers-page]");
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-uploads`);
            });

            test(`empty, loading, error and the other segments at ${viewport.name}px, ${theme}`, async ({
                page,
            }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                await expect(page.getByTestId("transfers-uploads-empty")).toBeVisible();
                await expectNoSeriousA11yViolations(page, "[data-testid=transfers-page]");
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-empty`);

                await page.evaluate(() => (window as any).__harness.setLoadState("loading"));
                await expect(page.getByTestId("transfer-loading")).toBeVisible();
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-loading`);
                await page.evaluate(() => (window as any).__harness.setLoadState("error"));
                await expect(page.getByTestId("transfer-error")).toBeVisible();
                await expectNoSeriousA11yViolations(page, "[data-testid=transfers-page]");
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-error`);
                await page.evaluate(() => (window as any).__harness.setLoadState("ready"));

                await page.getByRole("tab", { name: "Downloads" }).click();
                await expect(page.getByTestId("transfers-downloads-empty")).toBeVisible();
                await expectNoSeriousA11yViolations(page, "[data-testid=transfers-page]");
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-downloads`);

                // The Processed Download Queue sits below the active downloads in the same segment.
                await expect(page.getByTestId("transfers-processed-queue")).toBeVisible();
                await expect(page.getByRole("tab")).toHaveCount(2);
                await expectNoHorizontalOverflow(page);
                await shot(page, `${info.project.name}-${viewport.name}-${theme}-archive`);
            });
        }
    }

    test("matches the orchestration pages: same title, gutters, and the panel's font", async ({
        page,
    }, info) => {
        for (const theme of THEMES) {
            await page.setViewportSize({ width: 1440, height: 900 });
            await open(page, theme);
            await seed(page, ["active", "paused", "failed"]);
            const mine = {
                h1: await computed(page.locator("h1"), ["fontSize", "fontWeight", "fontFamily"]),
                shell: await computed(page.getByTestId("transfers-page"), [
                    "paddingLeft",
                    "paddingTop",
                    "paddingBottom",
                ]),
            };
            await shot(page, `${info.project.name}-1440-${theme}-page`);
            const second = await page.context().newPage();
            await second.setViewportSize({ width: 1440, height: 900 });
            await open(second, theme, FULL, PANEL);
            const reference = {
                h1: await computed(second.getByTestId("reference").locator("h1"), [
                    "fontSize",
                    "fontWeight",
                    "fontFamily",
                ]),
                shell: await computed(second.getByTestId("reference"), [
                    "paddingLeft",
                    "paddingTop",
                    "paddingBottom",
                ]),
            };
            if (SHOT_DIR) {
                fs.mkdirSync(SHOT_DIR, { recursive: true });
                await second.screenshot({
                    path: path.join(
                        SHOT_DIR,
                        `${info.project.name}-1440-${theme}-orchestration.png`
                    ),
                });
            }
            await second.close();
            expect(mine).toEqual(reference);
        }
    });

    test("keyboard: arrow keys move between segments and focus is visible", async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
        const uploads = page.getByRole("tab", { name: "Uploads" });
        await uploads.focus();
        await page.keyboard.press("ArrowRight");
        await expect(page.getByRole("tab", { name: "Downloads" })).toBeFocused();
        await expect(page.getByRole("tab", { name: "Downloads" })).toHaveAttribute(
            "data-state",
            "active"
        );
        // A tab reached with the keyboard shows the focus ring.
        const ring = await page
            .getByRole("tab", { name: "Downloads" })
            .evaluate((el) => getComputedStyle(el).boxShadow !== "none");
        expect(ring, "no visible focus indicator on the tab").toBe(true);
        await page.keyboard.press("ArrowRight");
        await expect(uploads).toBeFocused();
    });

    test("long names and many rows stay inside the page", async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        await open(page);
        const long = "A very long survey scan name ".repeat(6).trim();
        await page.evaluate((label) => {
            const h = (window as any).__harness;
            h.seed(
                Array.from({ length: 40 }, (_v, i) => ({
                    state: ["active", "paused", "failed", "succeeded"][i % 4],
                    extra: { assetId: `a-${i}`, assetLabel: i % 5 === 0 ? label : `Scan ${i}` },
                }))
            );
        }, long);
        await expect(page.getByTestId("transfer-row")).toHaveCount(40);
        await expectNoHorizontalOverflow(page);
        await expectClippedTextHasTitle(page.getByTestId("transfers-page"));
    });
});

test.describe("Transfers page function", () => {
    test.beforeEach(async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
    });

    test("with upload sessions off the page says so and offers no segments", async ({ page }) => {
        await open(page, "light", { features: ["ZIPDOWNLOADS"] });
        await expect(page.getByTestId("transfer-notice")).toContainText(
            "Transfers are not available"
        );
        await expect(page.getByRole("tab")).toHaveCount(0);
        await expectNoSeriousA11yViolations(page, "[data-testid=transfers-page]");
    });

    test("the Processed Download Queue is under Downloads only with Download as Zip on and the API allowing the job list", async ({
        page,
    }) => {
        await open(page);
        await page.getByRole("tab", { name: "Downloads" }).click();
        await expect(
            page.getByRole("heading", { level: 2, name: "Processed Download Queue" })
        ).toBeVisible();
        const second = await page.context().newPage();
        await open(second, "light", { ...FULL, apiRoutes: [] });
        await second.getByRole("tab", { name: "Downloads" }).click();
        await expect(second.getByTestId("transfers-active-downloads")).toBeVisible();
        await expect(second.getByTestId("transfers-processed-queue")).toHaveCount(0);
        await second.close();
        const third = await page.context().newPage();
        await open(third, "light", {
            features: ["UPLOADSESSIONS"],
            apiRoutes: ["GET /download/zip"],
        });
        await third.getByRole("tab", { name: "Downloads" }).click();
        await expect(third.getByTestId("transfers-processed-queue")).toHaveCount(0);
        await third.close();
    });

    test("?view=processed opens Downloads at the Processed Download Queue", async ({ page }) => {
        await page.addInitScript((c) => ((window as any).__harnessConfig = c), FULL);
        await page.goto(`${PAGE}#/transfers?view=processed`);
        await page.waitForFunction(() => (window as any).__harness?.setDark);
        await expect(page.getByRole("tab", { name: "Downloads" })).toHaveAttribute(
            "data-state",
            "active"
        );
        const queue = page.getByTestId("transfers-processed-queue");
        await expect(queue).toBeVisible();
        await expect(queue).toBeInViewport();
    });

    test("every upload state shows its action; a changed file offers Upload again in the menu", async ({
        page,
    }) => {
        await open(page);
        await seed(page, STATES);
        await expect(rowFor(page, "paused").getByRole("button", { name: "Resume" })).toBeVisible();
        await expect(rowFor(page, "active").getByRole("button", { name: "Pause" })).toBeVisible();
        await expect(
            rowFor(page, "needsFiles").getByRole("button", { name: "Choose files" })
        ).toBeVisible();
        for (const state of ["succeeded", "cancelled", "expired"]) {
            await expect(
                rowFor(page, state).getByRole("button", { name: "Dismiss" })
            ).toBeVisible();
        }
        // A failed row keeps its session: Retry and Submit are its buttons, Dismiss is in its menu.
        await expect(
            rowFor(page, "failed").getByRole("button", { name: "Retry failed files" })
        ).toBeVisible();
        await expect(
            rowFor(page, "failed").getByRole("button", {
                name: "Submit with the failed files left out",
            })
        ).toBeVisible();
        await expect(page.getByTestId("transfer-notice")).toContainText("Some uploads need you");
    });

    test("pause, resume, cancel and dismiss work on the page", async ({ page }) => {
        await open(page);
        await page.evaluate(() => (window as any).__harness.setMode("slow"));
        await page.evaluate(() =>
            (window as any).__harness.enqueue("Scan A", [{ name: "a.bin", sizeMb: 40 }])
        );
        const row = page.getByTestId("transfer-row");
        await expect(row).toHaveCount(1);
        await row.getByRole("button", { name: "Pause" }).click();
        await expect(row).toHaveAttribute("data-transfer-state", "paused");
        await row.getByRole("button", { name: "Resume" }).click();
        await expect(row).toHaveAttribute("data-transfer-state", "succeeded", { timeout: 30_000 });
        await row.getByRole("button", { name: "Dismiss" }).click();
        await expect(page.getByTestId("transfers-uploads-empty")).toBeVisible();

        await page.evaluate(() => (window as any).__harness.setMode("hold"));
        await page.evaluate(() =>
            (window as any).__harness.enqueue("Scan B", [{ name: "b.bin", sizeMb: 40 }])
        );
        await expect(row).toHaveAttribute("data-transfer-state", /active|preparing/);
        await row.getByRole("button", { name: /^More actions for / }).click();
        await page.getByRole("menuitem", { name: "Cancel" }).click();
        await page.getByRole("button", { name: "Abort upload" }).click();
        await expect(row).toHaveAttribute("data-transfer-state", "cancelled");
        await page.evaluate(() => (window as any).__harness.release());
    });

    test("offline then online, and at most 6 part uploads at once", async ({ page }) => {
        await open(page);
        await page.evaluate(() => (window as any).__harness.setMode("hold"));
        await page.evaluate(() =>
            (window as any).__harness.enqueue("Scan C", [
                { name: "c1.bin", sizeMb: 60 },
                { name: "c2.bin", sizeMb: 60 },
            ])
        );
        const row = page.getByTestId("transfer-row");
        await expect
            .poll(() => page.evaluate(() => (window as any).__harness.stats().inFlight))
            .toBeGreaterThanOrEqual(2);
        await page.evaluate(() => (window as any).__harness.setOnline(false));
        await expect(row).toHaveAttribute("data-transfer-state", "offline");
        await page.evaluate(() => (window as any).__harness.setOnline(true));
        await page.waitForTimeout(300);
        const { maxInFlight } = await page.evaluate(() => (window as any).__harness.stats());
        expect(maxInFlight).toBeLessThanOrEqual(6);
        await page.evaluate(() => (window as any).__harness.release());
        await expect(row).toHaveAttribute("data-transfer-state", "succeeded", { timeout: 60_000 });
    });
});

test.describe("Top-bar panel link to the page", () => {
    test("is shown only when the API allows the /transfers web route", async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page, "light", { ...FULL, webRoutes: ["/transfers"] }, PANEL);
        await seed(page, ["active"]);
        await page.evaluate(() => (window as any).__harness.setOpen(true));
        await expect(page.getByRole("link", { name: "Open Transfers page" })).toBeVisible();
        const second = await page.context().newPage();
        await second.setViewportSize({ width: 1440, height: 900 });
        await open(second, "light", { ...FULL, webRoutes: [] }, PANEL);
        await seed(second, ["active"]);
        await second.evaluate(() => (window as any).__harness.setOpen(true));
        await expect(second.getByTestId("transfer-panel")).toBeVisible();
        await expect(second.getByRole("link", { name: "Open Transfers page" })).toHaveCount(0);
        await second.close();
    });
});
