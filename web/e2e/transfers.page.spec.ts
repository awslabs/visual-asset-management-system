/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Transfers page (#2931, part of #1528): `#/transfers`, opened from the profile menu, with an
 * Uploads and a Downloads segment (active downloads, then the Processed Download Queue).
 *
 * Read-only. It creates and changes nothing, so it passes on a clean deployment or a fork: every
 * case skips with its reason when the deployment has no upload sessions (`UPLOADSESSIONS`), and the
 * Processed Download Queue case reads the API's own route listing (`allowedApiRoutes`) to learn
 * whether the queue should be there for this role. Opt-in variables: none.
 */

import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { test, expect } from "@playwright/test";
import {
    allowedApiRoutes,
    collectPageErrors,
    expectNoPageOverflowX,
    gotoFresh,
    openProfileMenu,
    pageAllowed,
    profileMenuLink,
    readFeaturesEnabled,
    routeAllowed,
    VIEWPORTS,
} from "./support/fixtures";

let features: string[] = [];

test.beforeEach(async ({ page }) => {
    await gotoFresh(page, "/#/");
    await expect(
        page.locator("#headerWrapper").getByRole("button", { name: "Settings" })
    ).toBeVisible({ timeout: 60_000 });
    features = (await readFeaturesEnabled(page)) ?? [];
    test.skip(!features.includes("UPLOADSESSIONS"), "This deployment has no upload sessions");
});

async function openTransfers(page: Page): Promise<void> {
    await gotoFresh(page, "/#/transfers");
    const allowed = await pageAllowed(page, "Transfers");
    test.skip(!allowed, "This login's role does not allow the Transfers page");
    await expect(page.getByRole("heading", { level: 1, name: "Transfers" })).toBeVisible();
}

const tab = (page: Page, name: string) => page.getByRole("tab", { name, exact: true });

test.describe("Transfers page", () => {
    test.use({ viewport: VIEWPORTS.laptop });

    test("the top-bar Transfers panel links to it (no profile entry) and the page opens with its title and Uploads segment", async ({
        page,
    }) => {
        const errors = collectPageErrors(page);
        // The profile menu has no Transfers entry; the top-bar button is there even with no transfers.
        await openProfileMenu(page);
        await expect(profileMenuLink(page, "#/transfers/")).toHaveCount(0);
        await page.keyboard.press("Escape");
        await page.getByRole("button", { name: /^Transfers/ }).click();
        const link = page.getByTestId("transfer-panel").getByRole("link", {
            name: /Transfers page/,
        });
        const offered = await link
            .waitFor({ state: "visible", timeout: 15_000 })
            .then(() => true)
            .catch(() => false);
        test.skip(!offered, "This login's role does not allow the Transfers page");
        await link.click();
        await expect(page).toHaveURL(/#\/transfers\/?$/);
        await expect(page.getByRole("heading", { level: 1, name: "Transfers" })).toBeVisible({
            timeout: 60_000,
        });
        await expect(page).toHaveTitle(/Transfers$/);
        await expect(tab(page, "Uploads")).toHaveAttribute("aria-selected", "true");
        // Either the rows the queue holds or the empty text; never a blank segment.
        await expect(
            page.getByTestId("transfer-row").first().or(page.getByTestId("transfers-uploads-empty"))
        ).toBeVisible();
        expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
    });

    test("the Downloads segment says what it tracks", async ({ page }) => {
        await openTransfers(page);
        await tab(page, "Downloads").click();
        await expect(page.getByTestId("transfers-downloads-empty")).toBeVisible();
        await expect(page.getByText(/shows as Interrupted/)).toBeVisible();
    });

    test("the Processed Download Queue sits under Downloads exactly when Download as Zip is on and the API lists the job route", async ({
        page,
    }) => {
        await openTransfers(page);
        const routes = await allowedApiRoutes(page);
        test.skip(!routes, "The allowed-routes listing could not be read");
        const expected =
            features.includes("ZIPDOWNLOADS") && routeAllowed(routes!, "GET", "/download/zip");
        await expect(tab(page, "Archive")).toHaveCount(0);
        await tab(page, "Downloads").click();
        await expect(page.getByTestId("transfers-active-downloads")).toBeVisible();
        if (expected) {
            const queue = page.getByTestId("transfers-processed-queue");
            await expect(queue).toBeVisible({ timeout: 30_000 });
            await expect(queue.getByTestId("archive-view")).toBeVisible({ timeout: 30_000 });
        } else {
            await expect(page.getByTestId("transfers-processed-queue")).toHaveCount(0);
        }
    });

    test("the arrow keys move between the segments", async ({ page }) => {
        await openTransfers(page);
        await tab(page, "Uploads").focus();
        await page.keyboard.press("ArrowRight");
        await expect(tab(page, "Downloads")).toBeFocused();
        await page.keyboard.press("Enter");
        await expect(tab(page, "Downloads")).toHaveAttribute("aria-selected", "true");
    });

    test("Processed Download Queue keeps working", async ({ page }) => {
        test.skip(!features.includes("ZIPDOWNLOADS"), "This deployment has no Download as Zip");
        await gotoFresh(page, "/#/zipdownloads");
        const allowed = await pageAllowed(page, "Processed Download Queue");
        test.skip(!allowed, "This login's role does not allow the Processed Download Queue page");
        // The old address sends a role that may open /transfers to the queue on the Transfers page;
        // any other role keeps the queue at the old address.
        await expect(
            page
                .getByRole("heading", { level: 1, name: "Processed Download Queue" })
                .or(page.getByTestId("transfers-processed-queue"))
                .first()
        ).toBeVisible({ timeout: 30_000 });
    });
});

test.describe("Transfers page at the phone width", () => {
    test.use({ viewport: VIEWPORTS.phone });

    test("fits the screen with no sideways scroll", async ({ page }) => {
        await openTransfers(page);
        await expectNoPageOverflowX(page, "the Transfers page");
        await tab(page, "Downloads").click();
        await expectNoPageOverflowX(page, "the Transfers page, Downloads");
    });
});

for (const theme of ["light", "dark"] as const) {
    test.describe(`Transfers page, ${theme} theme`, () => {
        test.use({ viewport: VIEWPORTS.laptop });

        test("has no serious accessibility violations and a polite live region", async ({
            page,
        }) => {
            await page.addInitScript((t) => {
                window.localStorage.setItem("vams-theme-preference", t);
            }, theme);
            await openTransfers(page);
            await expect(page.locator('[aria-live="polite"]').first()).toBeAttached();
            const results = await new AxeBuilder({ page }).analyze();
            const serious = results.violations.filter((v: any) =>
                ["serious", "critical"].includes(v.impact)
            );
            expect(serious.map((v: any) => `${v.id}: ${v.help}`)).toEqual([]);
        });
    });
}
