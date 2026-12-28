/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Logical tables on the Asset Data Catalog database page: the Tables view lists them with the
 * number of readable assets that hold each, Query this table opens one in the Query view, and the
 * table field names the same number.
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
        const holding = page.getByText(/\d+ assets? you may read holds? this table/);
        const found = await holding
            .first()
            .waitFor({ state: "attached", timeout: 15_000 })
            .then(() => true)
            .catch(() => false);
        test.skip(!found, "This database lists no logical table, only file_index");

        // Open every collapsed table section; file_index has no button, a logical table has one.
        const collapsed = page.locator('[aria-expanded="false"]');
        for (let i = (await collapsed.count()) - 1; i >= 0; i--) {
            await collapsed.nth(i).click();
        }
        await page.getByRole("button", { name: "Query this table" }).first().click();
        await expectView(page, "Query");
        await expect(holding.first()).toBeVisible();
    });
});
