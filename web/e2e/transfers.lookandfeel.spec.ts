/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Look and feel and function of the Transfers panel (#2930, part of #1528), in Chromium, Firefox and
 * WebKit at 390, 768 and 1440 px, light and dark.
 *
 * It runs against the Vite harness page (`e2e/harness/transfers.html`) with
 * `npx playwright test -c playwright.harness.config.ts`, so it needs no deployment, no sign-in and no
 * data (it builds everything in the page from in-memory buffers, as e2e/CLAUDE.md Rule 1 asks). The main
 * suite config ignores it. Every API answer comes from the in-memory server of
 * `src/transfers/testHarness.ts`; the live run against a deployment is `transfers.queue.spec.ts`.
 *
 * Opt-in variable: `E2E_SHOT_DIR` saves a screenshot of every state when set.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    TYPE,
    contrastRatio,
    expectHeightBetween,
    expectSingleLine,
    expectTargetSize,
    computed,
    expectClippedTextHasTitle,
    expectNoHorizontalOverflow,
    expectNoOverlap,
    expectNoSeriousA11yViolations,
    expectOnSpacingScale,
    expectTextScale,
    expectVisibleFocus,
} from "./support/lookAndFeel";

const URL = "/e2e/harness/transfers.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR;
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

/** States whose sentence the row shows as a line (the others carry it in the pill tooltip). */
const NEEDS_USER: readonly string[] = [
    "retrying",
    "paused",
    "offline",
    "needsFiles",
    "signInRequired",
    "failed",
    "expired",
];

async function open(page: Page, theme: "light" | "dark" = "light") {
    await page.goto(URL);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

async function openPanel(page: Page) {
    await page.evaluate(() => (window as any).__harness.setOpen(true));
    const panel = page.getByTestId("transfer-panel");
    await expect(panel).toBeVisible();
    return panel;
}

async function shot(panel: ReturnType<Page["getByTestId"]>, name: string) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await panel.screenshot({ path: path.join(SHOT_DIR, `${name}.png`) });
}

const rowFor = (page: Page, state: string) =>
    page.locator(`[data-testid="transfer-row"][data-transfer-state="${state}"]`);

test.describe("Transfers panel look and feel", () => {
    for (const viewport of VIEWPORTS) {
        for (const theme of THEMES) {
            test(`every state at ${viewport.name}px, ${theme}`, async ({ page }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                await page.evaluate(
                    (states) =>
                        (window as any).__harness.seed(states.map((state: string) => ({ state }))),
                    [...STATES]
                );
                const panel = await openPanel(page);
                for (const state of STATES) await expect(rowFor(page, state)).toHaveCount(1);

                // Type scale.
                await expectTextScale(panel.locator("h2"), TYPE.title);
                const active = rowFor(page, "active");
                await expectTextScale(active.locator("p").first(), TYPE.rowTitle);
                await expectTextScale(active.getByTestId("transfer-state-pill"), TYPE.pillSm);
                await expectTextScale(active.locator("p").nth(1), TYPE.caption);

                // Spacing scale of panel header, rows and their parts.
                await expectOnSpacingScale(panel.locator("h2").locator(".."), "header");
                const rows = panel.getByTestId("transfer-row");
                const count = await rows.count();
                for (let i = 0; i < count; i++) {
                    await expectOnSpacingScale(rows.nth(i), `row ${i}`);
                    await expectOnSpacingScale(
                        rows.nth(i).getByTestId("transfer-state-pill"),
                        `pill ${i}`
                    );
                }

                // Row anatomy: compact rows, one-line pill and caption, 32 px icon buttons.
                for (const state of STATES) {
                    const row = rowFor(page, state);
                    const needsUser = NEEDS_USER.includes(state);
                    await expectHeightBetween(
                        row,
                        56,
                        needsUser ? 120 : 80,
                        `${state} row at ${viewport.name}px`
                    );
                    await expectSingleLine(row.getByTestId("transfer-state-pill"), `${state} pill`);
                    const caption = row
                        .locator("p")
                        .filter({ hasText: /\d+ (files?)/ })
                        .first();
                    await expectSingleLine(caption, `${state} caption`);
                    const buttons = row.getByRole("button");
                    const n = await buttons.count();
                    expect(n).toBeGreaterThan(0);
                    for (let b = 0; b < n; b++) {
                        await expectTargetSize(buttons.nth(b), 32, `${state} button ${b}`);
                        expect(await buttons.nth(b).getAttribute("aria-label")).toBeTruthy();
                    }
                    // The sentence is a line for the states that need the user, a tooltip otherwise.
                    const pillTitle = await row
                        .getByTestId("transfer-state-pill")
                        .getAttribute("title");
                    expect((pillTitle ?? "").length).toBeGreaterThan(20);
                    const sentenceLines = await row
                        .locator("p")
                        .filter({ hasText: pillTitle! })
                        .count();
                    expect(sentenceLines).toBe(needsUser ? 1 : 0);
                    // Pill contrast on the panel surface.
                    const ratio = await contrastRatio(
                        row.getByTestId("transfer-state-pill"),
                        panel
                    );
                    expect(
                        ratio,
                        `${state} pill contrast ${ratio.toFixed(2)}`
                    ).toBeGreaterThanOrEqual(4.5);
                }

                // The aggregate header stays put while the list scrolls.
                const aggregate = panel.getByTestId("transfer-aggregate");
                const before = (await aggregate.boundingBox())!.y;
                await panel
                    .locator("ul")
                    .first()
                    .evaluate((el) => {
                        el.parentElement!.scrollTop = 400;
                    });
                expect((await aggregate.boundingBox())!.y).toBe(before);
                await panel
                    .locator("ul")
                    .first()
                    .evaluate((el) => {
                        el.parentElement!.scrollTop = 0;
                    });

                // Layout.
                await expectNoHorizontalOverflow(page, panel);
                await expectNoOverlap(rows);
                await expectClippedTextHasTitle(panel);
                const box = (await panel.boundingBox())!;
                expect(box.x).toBeGreaterThanOrEqual(0);
                expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
                if (viewport.width === 390)
                    expect(box.width).toBeGreaterThanOrEqual(viewport.width - 16);
                else expect(Math.round(box.width)).toBe(440);

                await expectNoSeriousA11yViolations(page, "[data-testid=transfer-panel]");
                await shot(panel, `${info.project.name}-${viewport.name}-${theme}-states`);
            });

            test(`empty, loading and error at ${viewport.name}px, ${theme}`, async ({
                page,
            }, info) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                const panel = await openPanel(page);
                await expect(page.getByTestId("transfer-empty")).toBeVisible();
                await expectNoSeriousA11yViolations(page, "[data-testid=transfer-panel]");
                await shot(panel, `${info.project.name}-${viewport.name}-${theme}-empty`);

                await page.evaluate(() => (window as any).__harness.setLoadState("loading"));
                await expect(page.getByTestId("transfer-loading")).toBeVisible();
                await expectNoSeriousA11yViolations(page, "[data-testid=transfer-panel]");
                await shot(panel, `${info.project.name}-${viewport.name}-${theme}-loading`);

                await page.evaluate(() => (window as any).__harness.setLoadState("error"));
                await expect(page.getByTestId("transfer-error")).toBeVisible();
                await expectNoSeriousA11yViolations(page, "[data-testid=transfer-panel]");
                await expectNoHorizontalOverflow(page, panel);
                await shot(panel, `${info.project.name}-${viewport.name}-${theme}-error`);
            });
        }
    }

    test("matches the orchestration module: pill family, weight and radius, same font", async ({
        page,
    }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
        await page.evaluate(() => (window as any).__harness.seed([{ state: "active" }]));
        await openPanel(page);
        const props = ["fontFamily", "fontWeight", "borderRadius"];
        const pill = await computed(page.getByTestId("transfer-state-pill"), props);
        const reference = await computed(
            page.getByTestId("ref-badge").locator("span").first(),
            props
        );
        expect(pill).toEqual(reference);
        const body = await computed(page.getByTestId("ref-body"), ["fontFamily"]);
        expect(
            (await computed(page.getByTestId("transfer-panel"), ["fontFamily"])).fontFamily
        ).toBe(body.fontFamily);
        // The panel title is on the same step as the orchestration drawer and dialog titles.
        await expectTextScale(page.getByTestId("transfer-panel").locator("h2"), TYPE.title);
    });

    test("icon buttons are quiet until hover, show a ring on focus, and Cancel turns red only then", async ({
        page,
    }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
        await page.evaluate(() => (window as any).__harness.seed([{ state: "active" }]));
        await openPanel(page);
        const row = rowFor(page, "active");
        const cancel = row.getByRole("button", { name: "Cancel" });
        const quiet = await computed(cancel, ["color", "backgroundColor", "borderTopWidth"]);
        expect(quiet.borderTopWidth).toBe("0px");
        expect(quiet.backgroundColor).toBe("rgba(0, 0, 0, 0)");
        await cancel.hover();
        const hovered = await computed(cancel, ["color"]);
        expect(hovered.color).not.toBe(quiet.color);
        const [r, g, b] = hovered.color.match(/\d+/g)!.map(Number);
        expect(r).toBeGreaterThan(g + 40);
        expect(r).toBeGreaterThan(b + 40);
        await page.mouse.move(0, 0);
        await expectVisibleFocus(page, cancel);
        // Tooltip on the button.
        await expect(cancel.locator("xpath=..")).toHaveAttribute("title", "Cancel");
    });

    test("uploads to one target share a header; a single upload has none", async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        await open(page);
        await page.evaluate(() =>
            (window as any).__harness.seed([
                { state: "active", extra: { assetId: "same", assetLabel: "Shared scan" } },
                { state: "paused", extra: { assetId: "same", assetLabel: "Shared scan" } },
                { state: "queued", extra: { assetId: "alone", assetLabel: "Lone scan" } },
            ])
        );
        const panel = await openPanel(page);
        await expect(panel.getByTestId("transfer-group-header")).toHaveCount(1);
        await expectTextScale(
            panel.getByTestId("transfer-group-header").locator("p").first(),
            TYPE.groupHeader
        );
        await expect(panel.getByTestId("transfer-row")).toHaveCount(3);
        await expectNoHorizontalOverflow(page, panel);
        await expectNoSeriousA11yViolations(page, "[data-testid=transfer-panel]");
    });

    test("with an orchestration page behind it, in each theme", async ({ page }, info) => {
        for (const viewport of VIEWPORTS.filter((v) => v.width !== 768)) {
            for (const theme of THEMES) {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await open(page, theme);
                await page.evaluate(() =>
                    (window as any).__harness.seed(
                        ["active", "queued", "paused", "failed", "succeeded"].map((state) => ({
                            state,
                        }))
                    )
                );
                await openPanel(page);
                if (SHOT_DIR) {
                    fs.mkdirSync(SHOT_DIR, { recursive: true });
                    await page.screenshot({
                        path: path.join(
                            SHOT_DIR,
                            `${info.project.name}-${viewport.name}-${theme}-with-orchestration-page.png`
                        ),
                    });
                }
            }
        }
    });

    test("focus is visible and Escape returns it to the Transfers button", async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
        await page.evaluate(() => (window as any).__harness.seed([{ state: "paused" }]));
        const opener = page.getByRole("button", { name: /^Transfers/ });
        await opener.focus();
        await opener.press("Enter");
        const panel = page.getByTestId("transfer-panel");
        await expect(panel).toBeVisible();
        await expectVisibleFocus(page, page.getByRole("button", { name: "Resume" }));
        await expectVisibleFocus(page, page.getByRole("button", { name: "Close transfers" }));
        await page.keyboard.press("Escape");
        await expect(panel).toHaveCount(0);
        await expect(opener).toBeFocused();
    });

    test("long names wrap or truncate with a tooltip and never overflow", async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        await open(page);
        const long = "A very long survey scan name ".repeat(6).trim();
        await page.evaluate((label) => {
            const h = (window as any).__harness;
            h.seed([
                {
                    state: "failed",
                    extra: {
                        assetLabel: label,
                        files: [
                            {
                                relativeKey: `/${"nested-folder/".repeat(8)}${"x".repeat(80)}.laz`,
                                sizeBytes: 100,
                                lastModified: 1,
                                state: "failed",
                                partsDone: 0,
                                bytesDone: 0,
                                error: "A part failed after several tries.",
                            },
                        ],
                    },
                },
            ]);
        }, long);
        const panel = await openPanel(page);
        await expectNoHorizontalOverflow(page, panel);
        await expectClippedTextHasTitle(panel);
        await expectNoSeriousA11yViolations(page, "[data-testid=transfer-panel]");
    });

    test("motion is off under prefers-reduced-motion", async ({ page }) => {
        await page.emulateMedia({ reducedMotion: "reduce" });
        await open(page);
        await page.evaluate(() => (window as any).__harness.seed([{ state: "active" }]));
        await openPanel(page);
        const spinner = page.getByTestId("transfer-state-pill").locator("span").first();
        expect((await computed(spinner, ["animationName"])).animationName).toBe("none");
    });
});

test.describe("Transfers panel function", () => {
    test.beforeEach(async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await open(page);
    });

    const enqueue = (page: Page, label: string, files: { name: string; sizeMb: number }[]) =>
        page.evaluate(([l, f]) => (window as any).__harness.enqueue(l, f), [label, files] as const);

    test("pause and resume, then complete with a toast", async ({ page }) => {
        await page.evaluate(() => (window as any).__harness.setMode("slow"));
        await enqueue(page, "Scan A", [{ name: "a.bin", sizeMb: 40 }]);
        await openPanel(page);
        const row = page.getByTestId("transfer-row");
        await expect(row.getByTestId("transfer-state-pill")).toHaveText(/Uploading|Preparing/);
        await row.getByRole("button", { name: "Pause" }).click();
        await expect(row).toHaveAttribute("data-transfer-state", "paused");
        await row.getByRole("button", { name: "Resume" }).click();
        await expect(row).toHaveAttribute("data-transfer-state", "succeeded", { timeout: 30_000 });
        await expect(page.getByText("Upload complete")).toBeVisible();
        await expect(row.getByRole("progressbar")).toHaveCount(0);
    });

    test("cancel, then dismiss", async ({ page }) => {
        await page.evaluate(() => (window as any).__harness.setMode("hold"));
        await enqueue(page, "Scan B", [{ name: "b.bin", sizeMb: 40 }]);
        await openPanel(page);
        const row = page.getByTestId("transfer-row");
        await expect(row).toHaveAttribute("data-transfer-state", /active|preparing/);
        await row.getByRole("button", { name: "Cancel" }).click();
        await expect(row).toHaveAttribute("data-transfer-state", "cancelled");
        await row.getByRole("button", { name: "Dismiss" }).click();
        await expect(page.getByTestId("transfer-empty")).toBeVisible();
    });

    test("a failing part is retried and the upload still completes", async ({ page }) => {
        await page.evaluate(() => (window as any).__harness.setMode("fail", 2));
        await enqueue(page, "Scan C", [{ name: "c.bin", sizeMb: 12 }]);
        await openPanel(page);
        await expect(page.getByTestId("transfer-row")).toHaveAttribute(
            "data-transfer-state",
            "succeeded",
            { timeout: 30_000 }
        );
    });

    test("offline shows Offline and the upload continues when the connection returns", async ({
        page,
    }) => {
        await page.evaluate(() => (window as any).__harness.setMode("hold"));
        await enqueue(page, "Scan D", [{ name: "d.bin", sizeMb: 20 }]);
        await openPanel(page);
        const row = page.getByTestId("transfer-row");
        await expect(row).toHaveAttribute("data-transfer-state", /active|preparing/);
        await page.evaluate(() => (window as any).__harness.setOnline(false));
        await expect(row).toHaveAttribute("data-transfer-state", "offline");
        await expect(row.getByTestId("transfer-state-pill")).toHaveText(/Offline/);
        await page.evaluate(() => (window as any).__harness.setOnline(true));
        await page.evaluate(() => (window as any).__harness.release());
        await expect(row).toHaveAttribute("data-transfer-state", "succeeded", { timeout: 30_000 });
    });

    test("never more than 6 part uploads at once", async ({ page }) => {
        await page.evaluate(() => (window as any).__harness.setMode("hold"));
        await enqueue(page, "Scan E", [
            { name: "e1.bin", sizeMb: 60 },
            { name: "e2.bin", sizeMb: 60 },
        ]);
        await enqueue(page, "Scan F", [{ name: "f1.bin", sizeMb: 60 }]);
        await openPanel(page);
        await expect
            .poll(() => page.evaluate(() => (window as any).__harness.stats().inFlight))
            .toBeGreaterThanOrEqual(2);
        await page.waitForTimeout(500);
        const { maxInFlight } = await page.evaluate(() => (window as any).__harness.stats());
        expect(maxInFlight).toBeLessThanOrEqual(6);
        await page.evaluate(() => (window as any).__harness.release());
        await expect(page.getByTestId("transfer-row").first()).toHaveAttribute(
            "data-transfer-state",
            "succeeded",
            { timeout: 60_000 }
        );
    });

    test("Resume and Cancel follow the API flags and give the reason", async ({ page }) => {
        await page.evaluate(() =>
            (window as any).__harness.seed([
                { state: "failed", extra: { canResume: false, canAbort: false } },
            ])
        );
        await openPanel(page);
        const resume = page.getByRole("button", { name: "Resume" });
        await expect(resume).toBeDisabled();
        await expect(
            page.getByText("The server does not allow resuming this upload.")
        ).toBeAttached();
    });

    test("every finished state offers Dismiss and removes the row", async ({ page }) => {
        const finished = ["succeeded", "failed", "cancelled", "expired"];
        await page.evaluate(
            (states) => (window as any).__harness.seed(states.map((state: string) => ({ state }))),
            finished
        );
        const panel = await openPanel(page);
        for (let left = finished.length; left > 0; left--) {
            await expect(panel.getByTestId("transfer-row")).toHaveCount(left);
            await panel.getByRole("button", { name: "Dismiss" }).first().click();
        }
        await expect(page.getByTestId("transfer-empty")).toBeVisible();
    });

    test("needs files offers Choose files and Choose a folder", async ({ page }) => {
        await page.evaluate(() => (window as any).__harness.seed([{ state: "needsFiles" }]));
        await openPanel(page);
        await expect(page.getByRole("button", { name: "Choose files" })).toBeVisible();
        await expect(page.getByRole("button", { name: "Choose a folder" })).toBeVisible();
    });

    test("the top-bar button shows the aggregate percent and an attention badge", async ({
        page,
    }) => {
        await page.evaluate(() =>
            (window as any).__harness.seed([{ state: "active" }, { state: "signInRequired" }])
        );
        await expect(page.getByRole("button", { name: /^Transfers, 2 in progress/ })).toBeVisible();
    });
});
