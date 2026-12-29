/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Logical tables on the Asset Data Catalog database page, on real data: the Tables view lists them
 * with the number of readable assets that hold each, Query this table opens one in the Query view,
 * the table field names the same number, the scope line names what the API offers, and the table
 * select lists each table with its count and filters.
 *
 * The spec creates no data. It reads the database schema route through the page itself and skips
 * with the reason when the database lists no logical table (only file_index), so it never fails on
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

test.describe("Data Catalog logical tables (database page)", () => {
    test("a logical table shows its asset count and opens in the Query view", async ({ page }) => {
        await openDatabasePage(page);
        await openView(page, "Tables");
        const holding = page.getByText(/(At least )?\d+ assets? you may read holds? this table/);
        const found = await holding
            .first()
            .waitFor({ state: "attached", timeout: 15_000 })
            .then(() => true)
            .catch(() => false);
        test.skip(!found, "This database lists no logical table, only file_index");

        // Open every collapsed table section; file_index has no button, a logical table has one.
        // Only the table sections of the Tables view: the Query view stays mounted (hidden) beside it,
        // and its select triggers also carry aria-expanded="false" but are never visible.
        const collapsed = page
            .getByTestId("data-catalog-view-tables")
            .locator('[aria-expanded="false"]');
        for (let i = (await collapsed.count()) - 1; i >= 0; i--) {
            await collapsed.nth(i).click();
        }
        // file_index has no button here, so the first button belongs to a logical table.
        const tablesView = page.getByTestId("data-catalog-view-tables");
        const headers = await tablesView.locator('[aria-expanded="true"]').allTextContents();
        await tablesView.getByRole("button", { name: "Query this table" }).first().click();
        // The page switches to Query with that logical table chosen.
        await expectView(page, "Query");
        const queryView = page.getByTestId("data-catalog-view-query");
        await expect(queryView).toBeVisible();
        await expect(tablesView).toBeHidden();
        const chosen =
            (await queryView
                .getByRole("button", { name: /^Table/ })
                .first()
                .textContent()) ?? "";
        const name = chosen.trim().split(/\s+/)[0];
        expect(name, "a table is chosen").toBeTruthy();
        expect(name, `the Table field after Query this table: "${chosen}"`).not.toBe("file_index");
        expect(headers.some((header) => header.includes(name))).toBe(true);
        await expect(holding.first()).toBeVisible();
        // The scope line names the tables the API offers.
        await expect(page.getByTestId("data-catalog-query-scope")).toContainText(
            "one data table across every"
        );

        // The table select names each logical table with its count, and filters as you type.
        const select = page.getByRole("button", { name: /^Table/ }).first();
        await select.click();
        const options = page.getByRole("option");
        await expect(
            options.filter({ hasText: /\((at least )?\d+ assets?\)/ }).first()
        ).toBeVisible();
        const filter = page
            .getByRole("combobox")
            .or(page.getByPlaceholder(/filter|find/i))
            .first();
        if (await filter.isVisible().catch(() => false)) {
            await filter.fill("file_index");
            await expect(options.filter({ hasText: /^file_index$/ })).toHaveCount(1);
            await expect(options.filter({ hasText: /assets?\)/ })).toHaveCount(0);
        }
        await page.keyboard.press("Escape");
    });
});
