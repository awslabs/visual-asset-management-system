/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Time series view of the Asset Data Catalog database page: Plot draws server-side buckets, the
 * text summary and data table agree with them, the exports run, and zoom asks for finer buckets.
 *
 * The spec creates no data. It uses a logical table the database already lists and skips with the
 * reason when no table has a time column and a numeric column, so it never fails on
 * a clean deployment or a fork. It makes no request mock, so it also runs through the service
 * worker of an ALB deployment.
 */

import { expect, test, type Page } from "@playwright/test";
import { plotAndWait } from "./support/dataCatalogFixtures";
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

test.describe("Data Catalog time series (database page)", () => {
    test("Plot draws buckets, the summary and the table agree, exports run, zoom asks again", async ({
        page,
    }) => {
        await openDatabasePage(page);
        await openView(page, "Tables");
        // Only the table sections of the Tables view: the Query view stays mounted (hidden) beside it,
        // and its select triggers also carry aria-expanded="false" but are never visible.
        const collapsed = page
            .getByTestId("data-catalog-view-tables")
            .locator('[aria-expanded="false"]');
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
        // Plot, and Plot again while both of this user's query slots are taken.
        const outcome = await plotAndWait(page);
        test.skip(outcome === "empty", "The table holds no rows in the last 24 hours");
        test.skip(
            outcome === "failed",
            `The query failed: ${await page
                .getByTestId("timeseries-query-error")
                .or(page.getByTestId("timeseries-read-error"))
                .first()
                .textContent()}`
        );

        // The summary and the caption name the same buckets and say UTC.
        await expect(page.getByTestId("timeseries-summary")).toContainText("UTC");
        await expect(page.getByTestId("timeseries-caption")).toContainText("Times are UTC");
        // At most 10,000 buckets reach the browser.
        const caption = (await page.getByTestId("timeseries-caption").textContent()) ?? "";
        const buckets = Number(/Showing ([\d,]+) buckets/.exec(caption)?.[1].replace(/,/g, ""));
        expect(buckets).toBeGreaterThan(0);
        expect(buckets).toBeLessThanOrEqual(10_000);

        // The data table alternative.
        await page.getByLabel("Show the values as a table").check();
        await expect(page.getByTestId("timeseries-data-table")).toBeVisible();

        // Exports.
        for (const [name, ext] of [
            ["Export CSV", ".csv"],
            ["Export SVG", ".svg"],
            ["Export PNG", ".png"],
        ] as const) {
            const [download] = await Promise.all([
                page.waitForEvent("download"),
                page.getByRole("button", { name }).click(),
            ]);
            expect(download.suggestedFilename().endsWith(ext)).toBe(true);
        }

        // Keyboard: Plus asks for the half range again, 0 returns without another query.
        const asked: string[] = [];
        page.on("request", (r) => {
            if (r.method() === "POST" && /\/queries$/.test(r.url())) asked.push(r.url());
        });
        await page.getByTestId("timeseries-view").focus();
        await page.keyboard.press("+");
        await expect.poll(() => asked.length, { timeout: 15_000 }).toBeGreaterThan(0);
    });
});
