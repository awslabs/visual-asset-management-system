/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Asset Data Catalog database page (the page "Search files across this database" opens).
 *
 * The spec creates no data and asserts no data-specific value: it needs one database the role may
 * open and the add-on's switch on, and skips with the reason when either is missing, so it never
 * fails on a clean deployment or a fork.
 */

import { expect, test, type Page } from "@playwright/test";
import {
    allowedApiRoutes,
    cachedFeaturesEnabled,
    gotoFresh,
    pageAllowed,
    routeAllowed,
} from "./support/fixtures";
import { denyApiRoutes } from "./support/routeDecision";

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

/**
 * Pairs of visible buttons and links of the page's own content whose boxes overlap (butted together
 * or on top of each other). The check is scoped to the page root, so the app shell (its side
 * navigation, whose Close button sits over the Home link) is left out.
 */
async function overlappingControls(page: Page): Promise<string[]> {
    return page.evaluate(() => {
        const root = document.querySelector('[data-testid="data-catalog-database-page"]');
        if (!root) return ["the page root is missing"];
        const nodes = Array.from(root.querySelectorAll<HTMLElement>("button, a")).filter(
            (el) => el.offsetParent !== null && !el.closest("[hidden]")
        );
        const boxes = nodes.map((el) => ({ el, r: el.getBoundingClientRect() }));
        const found: string[] = [];
        for (let i = 0; i < boxes.length; i++) {
            for (let j = i + 1; j < boxes.length; j++) {
                const a = boxes[i];
                const b = boxes[j];
                if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
                const w = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left);
                const h = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
                if (w > 1 && h > 1) {
                    found.push(`${a.el.textContent?.trim()} / ${b.el.textContent?.trim()}`);
                }
            }
        }
        return found;
    });
}

test.describe("Asset Data Catalog database page", () => {
    test.beforeEach(async ({ page }) => {
        const features = await cachedFeaturesEnabled(page);
        test.skip(
            !features.includes("ASSET_DATA_CATALOG_ADDON"),
            "The Asset Data Catalog add-on is not enabled on this deployment"
        );
    });

    test("opens with its heading and lists file_index", async ({ page }) => {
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
        await expect(page.getByRole("heading", { level: 1, name: "Data Catalog" })).toBeVisible();
        // The breadcrumb names the database and the page, and the page says what it searches.
        await expect(page.getByRole("navigation", { name: /breadcrumb/i })).toContainText(
            "Data Catalog"
        );
        await expect(
            page.getByText(/Search the files of every asset in this database/)
        ).toBeVisible();
        await openView(page, "Tables");
        await expect(page.getByText("file_index").first()).toBeVisible({ timeout: 30_000 });
    });

    test("has Overview, Tables and Query views, and Tables offers no dead Query this table button", async ({
        page,
    }) => {
        await openDatabasePage(page);
        for (const name of ["Overview", "Tables", "Query"] as const) {
            await openView(page, name);
            await expectView(page, name);
        }
        await openView(page, "Tables");
        await expect(page.getByText("file_index").first()).toBeVisible();
        await expect(page.getByRole("button", { name: "Query this table" })).toHaveCount(0);
    });

    test("Overview says what is searched and how the count is made", async ({ page }) => {
        await openDatabasePage(page);
        await openView(page, "Overview");
        await expect(page.getByTestId("data-catalog-search-scope")).toContainText(
            "This page searches the file index of"
        );
        await expect(page.getByText("How is this counted?").first()).toBeVisible();
        await expect(page.getByText("The asset is not archived.")).toBeVisible();
    });

    test("Overview loads the Assets included list on demand", async ({ page }) => {
        const { routes } = await openDatabasePage(page);
        test.skip(
            !routeAllowed(routes, "POST", "/addon/data-catalog/database/{databaseId}/queries"),
            "This role may not start a database query"
        );
        await openView(page, "Overview");
        const load = page.getByTestId("data-catalog-load-assets");
        await expect(load).toBeEnabled({ timeout: 30_000 });
        await load.click();
        // The list is read, or the failure is shown; the table is never left blank.
        const outcome = page.getByRole("button", { name: "Reload" });
        const failed = page.getByText(/could not be read|permission/i).first();
        await expect(outcome.or(failed)).toBeVisible({ timeout: 120_000 });
        test.skip(await failed.isVisible(), "The list could not be read on this deployment");
        const rows = await page.locator("table tbody tr").count();
        // The sentence over the list gives the counted assets and how many of them have indexed files.
        await expect(page.getByTestId("data-catalog-listed")).toContainText(
            /have a Data Catalog that you may read; \d+ of them ha(s|ve) indexed files/
        );
        test.skip(rows === 0, "This database has no cataloged assets to list");
        // The list picks its layout from the width its container has (an open side navigation
        // counts): cards when space is short, a table without the id column, or the full table.
        // In every layout the fields a user needs are visible without a sideways scroll.
        const list = page.getByTestId("data-catalog-included");
        const layout = await list.getAttribute("data-layout");
        if (layout === "cards") {
            await expect(page.getByRole("columnheader")).toHaveCount(0);
            for (const label of ["Files that form data tables", "Last catalogued"]) {
                await expect(list.getByText(label, { exact: true }).first()).toBeVisible();
            }
        } else {
            const idHeader = page.getByRole("columnheader", { name: /Asset id/ });
            if (layout === "compact") {
                await expect(idHeader).toHaveCount(0);
            } else {
                const idCell = page.getByTestId("data-catalog-included-asset-id").first();
                const box = await idCell.boundingBox();
                expect(box?.height ?? 0).toBeLessThan(30);
            }
            const listBox = await list.boundingBox();
            for (const header of [/Asset name/, /Files that form data tables/, /Last catalogued/]) {
                const cell = page.getByRole("columnheader", { name: header });
                await expect(cell).toBeVisible();
                const box = await cell.boundingBox();
                // Inside the list's own box: reachable without scrolling the table sideways.
                expect((box?.x ?? 0) + (box?.width ?? 0)).toBeLessThanOrEqual(
                    (listBox?.x ?? 0) + (listBox?.width ?? 0) + 1
                );
            }
        }
    });

    test("a recent query that held the Assets filter brings the filter back", async ({ page }) => {
        const { routes } = await openDatabasePage(page);
        test.skip(
            !routeAllowed(routes, "POST", "/addon/data-catalog/database/{databaseId}/queries"),
            "This role may not start a database query"
        );
        await openView(page, "Query");
        await page.getByRole("button", { name: "Load the assets to pick from" }).click();
        const picker = page.getByTestId("data-catalog-asset-filter");
        const failed = page.getByText(/could not be read|permission/i).first();
        await expect(picker.or(failed).first()).toBeVisible({ timeout: 120_000 });
        test.skip(await failed.isVisible(), "The list of assets could not be read");
        await picker.getByRole("button").first().click();
        const option = page.getByRole("option").first();
        test.skip(
            !(await option.isVisible().catch(() => false)),
            "This database has no asset with indexed files to pick"
        );
        await option.click();
        await page.keyboard.press("Escape");
        // Files mode needs no column choice, so Run is valid with the pick alone.
        await page.getByText("Advanced", { exact: true }).first().click();
        await page.getByRole("button", { name: /Result type/ }).click();
        await page.getByRole("option", { name: "Files" }).click();
        // Wait for the start response, not only the request: the page writes the query to Recent
        // queries when the response arrives, so a reload before then finds nothing to restore.
        const answered = page.waitForResponse(
            (response) =>
                response.request().method() === "POST" &&
                /\/data-catalog\/database\/[^/]+\/queries$/.test(response.url())
        );
        const run = page.getByRole("button", { name: "Run" });
        await expect(run).toBeEnabled({ timeout: 30_000 });
        await run.click();
        const response = await answered;
        const body = JSON.parse(response.request().postData() ?? "{}");
        expect(JSON.stringify(body.where ?? body.query?.where)).toContain('"asset_id"');
        test.skip(!response.ok(), `The query was not started (HTTP ${response.status()})`);
        await expect(
            page.getByRole("button", { name: "Recent queries (this session)" })
        ).toBeEnabled({
            timeout: 30_000,
        });

        // A reload keeps the session's recent queries and forgets the pick.
        await page.reload({ waitUntil: "domcontentloaded" });
        await openView(page, "Query");
        await expect(page.getByTestId("data-catalog-asset-filter-summary")).toHaveText(
            /Searching all assets\./,
            { timeout: 30_000 }
        );
        await page.getByText("Recent queries (this session)").click();
        await page.getByRole("menuitem").first().click();
        await expect(page.getByTestId("data-catalog-asset-filter-summary")).toHaveText(
            /Searching 1 picked asset\./
        );
    });

    test("Query offers an Assets filter", async ({ page }) => {
        await openDatabasePage(page);
        await openView(page, "Query");
        await expect(page.getByText("Assets to search")).toBeVisible({ timeout: 30_000 });
    });

    test("no two controls overlap in any view", async ({ page }) => {
        await openDatabasePage(page);
        for (const name of ["Overview", "Tables", "Query"] as const) {
            await openView(page, name);
            await expectView(page, name);
            expect(await overlappingControls(page), `${name} view`).toEqual([]);
        }
    });

    test("shows the schema explorer and the query builder without running a query", async ({
        page,
    }) => {
        const routes = await allowedApiRoutes(page);
        test.skip(!routes, "The role's allowed API routes could not be read (no API context)");
        test.skip(
            !routeAllowed(routes!, "GET", SCHEMA_ROUTE),
            "This role has no Data Catalog schema route"
        );
        const id = await firstDatabaseId(page);
        test.skip(!id, "No database is listed for this role");

        await gotoFresh(page, `/#/databases/${encodeURIComponent(id!)}/data-catalog`);
        test.skip(!(await pageAllowed(page, /data/i)), "This role may not open the page");
        await openView(page, "Query");
        await expect(page.getByRole("button", { name: "Run" })).toBeVisible({ timeout: 30_000 });
        await expect(page.getByText("Advanced", { exact: true }).first()).toBeVisible();
    });

    test("a time range is sent as one timeRange condition on the file index", async ({ page }) => {
        const routes = await allowedApiRoutes(page);
        test.skip(!routes, "The role's allowed API routes could not be read (no API context)");
        test.skip(
            !routeAllowed(routes!, "GET", SCHEMA_ROUTE),
            "This role has no Data Catalog schema route"
        );
        test.skip(
            !routeAllowed(routes!, "POST", "/addon/data-catalog/database/{databaseId}/queries"),
            "This role may not start a database query"
        );
        const id = await firstDatabaseId(page);
        test.skip(!id, "No database is listed for this role");

        await gotoFresh(page, `/#/databases/${encodeURIComponent(id!)}/data-catalog`);
        test.skip(!(await pageAllowed(page, /data catalog/i)), "This role may not open the page");
        await openView(page, "Query");
        const picker = page.getByTestId("data-catalog-time-range");
        await expect(picker).toBeVisible({ timeout: 30_000 });
        await picker.click();
        await page.getByRole("radio", { name: "Last 24 hours" }).check({ force: true });
        await page.getByRole("button", { name: "Apply" }).click();

        // Files mode needs no column choice, so Run is valid with the range alone.
        await page.getByText("Advanced", { exact: true }).first().click();
        await page.getByRole("button", { name: /Result type/ }).click();
        await page.getByRole("option", { name: "Files" }).click();

        // Whatever the query then does, the request carries the range; no result is asserted.
        const sent = page.waitForRequest(
            (request) =>
                request.method() === "POST" &&
                /\/data-catalog\/database\/[^/]+\/queries$/.test(request.url())
        );
        const run = page.getByRole("button", { name: "Run" });
        await expect(run).toBeEnabled({ timeout: 30_000 });
        await run.click();
        const body = JSON.parse((await sent).postData() ?? "{}");
        const where = body.where ?? body.query?.where;
        expect(JSON.stringify(where)).toContain('"timeRange"');
    });

    test("a role without the schema route gets the no-access panel", async ({ page }) => {
        const id = await firstDatabaseId(page);
        test.skip(!id, "No database is listed for this role");
        const requests: string[] = [];
        page.on("request", (request) => requests.push(request.url()));
        await denyApiRoutes(page, [{ method: "GET", path: SCHEMA_ROUTE }]);
        await gotoFresh(page, `/#/databases/${encodeURIComponent(id!)}/data-catalog`);
        await expect(page.getByTestId("data-catalog-no-access")).toBeVisible({ timeout: 30_000 });
        expect(requests.filter((url) => url.includes("/addon/data-catalog/"))).toEqual([]);
    });
});
