/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Saved views and deep links of the Time series view: a saved view stays in this browser after a
 * reload, Delete removes it, and a copied link opens the same table with the same settings (Plot is
 * still a click).
 *
 * The spec creates no data. It uses a logical table the database already lists and skips with the
 * reason when no table has a time column and a numeric column, so it never fails on
 * a clean deployment or a fork. It makes no request mock, so it also runs through the service
 * worker of an ALB deployment.
 */

import { expect, test, type Page } from "@playwright/test";
import { allowedApiRoutes, gotoFresh, pageAllowed, routeAllowed } from "./support/fixtures";

const SCHEMA_ROUTE = "/addon/data-catalog/database/{databaseId}/schema";

/**
 * The id of the first database the list shows. The list's name cell is a link to the database's
 * assets (or compliance) page, so the id is read from that link's target rather than from the
 * row's text, which starts with a blank cell. The link only exists once the list has loaded.
 */
async function firstDatabaseId(page: import("@playwright/test").Page): Promise<string | null> {
    await gotoFresh(page, "/#/databases");
    const link = page.locator('table tbody a[href*="#/databases/"]').first();
    await link.waitFor({ timeout: 45_000 }).catch(() => undefined);
    if ((await link.count()) === 0) return null;
    const href = (await link.getAttribute("href")) ?? "";
    const id = /#\/databases\/([^/?#]+)/.exec(href)?.[1];
    return id ? decodeURIComponent(id) : null;
}

type ViewName = "Overview" | "Tables" | "Query";

/**
 * Opens a view of the page. On a wide viewport the view control is a segmented control (one button
 * per view); on a narrow one Cloudscape renders it as a select named "Data Catalog view". The
 * helper waits for either and uses the one that is there.
 */
async function openView(page: Page, name: ViewName) {
    const button = page.getByRole("button", { name, exact: true });
    const select = page.getByRole("button", { name: /Data Catalog view/ });
    await expect(button.or(select).first()).toBeVisible({ timeout: 30_000 });
    if (await button.isVisible()) {
        await button.click();
        return;
    }
    await select.click();
    await page.getByRole("option", { name, exact: true }).click();
}

/** The view showing now: the pressed segment, or the select's current value. */
async function expectView(page: Page, name: ViewName) {
    const button = page.getByRole("button", { name, exact: true });
    if (await button.isVisible()) {
        await expect(button).toHaveAttribute("aria-pressed", "true");
        return;
    }
    await expect(page.getByRole("button", { name: /Data Catalog view/ })).toContainText(name);
}

/** Opens the page for the first listed database; skips with the reason when it cannot. */
async function openDatabasePage(page: Page) {
    const routes = await allowedApiRoutes(page);
    test.skip(!routes, "The role's allowed API routes could not be read (no API context)");
    test.skip(
        !routeAllowed(routes!, "GET", SCHEMA_ROUTE),
        "This role has no Data Catalog schema route"
    );
    const id = await firstDatabaseId(page);
    test.skip(!id, "No database is listed for this role");
    await gotoFresh(page, `/#/databases/${encodeURIComponent(id!)}/data-catalog`);
    test.skip(!(await pageAllowed(page, /data catalog/i)), "This role may not open the page");
    return { routes: routes!, id: id! };
}

test.describe("Data Catalog time series: saved views and links (database page)", () => {
    async function openTimeSeries(page: Page) {
        await openDatabasePage(page);
        await openView(page, "Tables");
        const collapsed = page.locator('[aria-expanded="false"]');
        for (let i = (await collapsed.count()) - 1; i >= 0; i--) await collapsed.nth(i).click();
        const choose = page.getByRole("button", { name: "Query this table" }).first();
        test.skip((await choose.count()) === 0, "This database lists no logical table");
        await choose.click();
        await expectView(page, "Query");
        const open = page.getByRole("button", { name: "Time series" });
        test.skip(
            !(await open.isVisible().catch(() => false)),
            "The first logical table has no time column and numeric column"
        );
        await open.click();
    }

    test("a saved view survives a reload and Delete removes it", async ({ page }) => {
        await openTimeSeries(page);
        const name = `e2e-view-${Date.now()}`;
        await page.getByLabel("Name of the view to save").fill(name);
        await page.getByRole("button", { name: "Save view" }).click();
        await expect(page.getByTestId("timeseries-share-message")).toContainText("Saved");
        await page.reload();
        await openTimeSeries(page);
        await page
            .getByRole("button", { name: /Saved views|Choose a view/ })
            .first()
            .click();
        await page.getByRole("option", { name }).click();
        await expect(page.getByTestId("timeseries-share-message")).toContainText(
            `Loaded "${name}"`
        );
        await page.getByRole("button", { name: `Delete "${name}"` }).click();
        await expect(page.getByTestId("timeseries-share-message")).toContainText("deleted");
    });

    test("a copied link opens the same table and asks for Plot", async ({ page, context }) => {
        await context
            .grantPermissions(["clipboard-read", "clipboard-write"])
            .catch(() => undefined);
        await openTimeSeries(page);
        await page.getByRole("button", { name: "Copy link" }).click();
        const message = page.getByTestId("timeseries-share-message");
        await expect(message).toBeVisible();
        const link = await page
            .getByLabel("Link to this view")
            .inputValue()
            .catch(() => page.evaluate(() => navigator.clipboard.readText()));
        expect(link).toContain("ts=");
        await page.goto(link);
        await page.reload();
        await expect(page.getByText(/opened from a link/)).toBeVisible({ timeout: 60_000 });
    });
});
