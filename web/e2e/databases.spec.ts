/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Core spec for the Databases list page.
 *
 * - Loading the page sends no `GET /buckets`: the create form mounts with the list but reads the
 *   bucket list only once it opens, and only for a role allowed that route. This holds for every
 *   role, so run the suite a second time signed in as a read-only role (`database-readonly`
 *   template) to cover the role that used to get a 403 and a console error on each load.
 * - At 1280 and 1440 px with the navigation open, the list (six default columns, Base Bucket
 *   Prefix and Bucket Layout hidden until chosen in the preferences, cell text wrapped) does not
 *   scroll sideways; with map thumbnails on (a Map column), only the page itself is held to that.
 * - The Asset Location column (#3309) shows the folder of a new asset of each database with a
 *   bucket: the bucket's prefix and layout resolved for the database, `{assetId}` kept, no leading
 *   `/` and a trailing one. The case skips when no database the role can read has a bucket.
 *   A Bucket Name wraps at its separators, never inside a short segment.
 *
 * Data-independent (Rule 1) and non-mutating (Rule 2): the create form is opened, then dismissed.
 */

import { test, expect, type Page, type Request } from "@playwright/test";
import { expectNoPageOverflowX, VIEWPORTS } from "./support/fixtures";

const isBucketsRead = (r: Request) =>
    r.method() === "GET" &&
    /\/buckets(\?|$)/.test(new URL(r.url()).pathname + new URL(r.url()).search);

async function openDatabases(page: Page): Promise<void> {
    await page.goto("/#/databases/", { waitUntil: "domcontentloaded" });
    await expect(page.getByRole("button", { name: /^Create / })).toBeVisible({ timeout: 60_000 });
    await page.waitForLoadState("networkidle").catch(() => undefined);
}

test.describe("Databases page", () => {
    test("loads without reading the bucket list or logging a 403", async ({ page }) => {
        const bucketReads: string[] = [];
        const forbidden: string[] = [];
        page.on("request", (r) => {
            if (isBucketsRead(r)) bucketReads.push(r.url());
        });
        page.on("console", (m) => {
            if (m.type() === "error" && /\b403\b/.test(m.text())) forbidden.push(m.text());
        });

        await openDatabases(page);
        expect(bucketReads, "GET /buckets on page load").toHaveLength(0);
        expect(forbidden, `403 console errors: ${forbidden.join(" | ")}`).toHaveLength(0);
    });

    test("reads the bucket list when the create form opens, for a role allowed to create", async ({
        page,
    }) => {
        await openDatabases(page);
        const create = page.getByRole("button", { name: /^Create / });
        test.skip(!(await create.isEnabled()), "This role may not create databases");

        const read = page.waitForRequest(isBucketsRead, { timeout: 30_000 }).catch(() => null);
        await create.click();
        await expect(page.getByRole("dialog")).toBeVisible();
        // A creating role is normally granted GET /buckets too; one that is not makes no request.
        const request = await read;
        if (request) {
            const response = await request.response();
            expect(response?.status()).toBeLessThan(400);
        }
        await page.keyboard.press("Escape");
    });
});

/** How far the list table is wider than its own scroll box, in pixels (0 when it fits). */
async function tableOverflowX(page: Page): Promise<number> {
    const table = page.locator("table").first();
    await expect(table).toBeVisible();
    return table.evaluate((el) => {
        const box = el.parentElement as HTMLElement;
        return Math.max(0, box.scrollWidth - box.clientWidth);
    });
}

/**
 * Bucket Name cells whose column is narrower than the name's longest segment between separators
 * (`-`, `.`, `_`; segments over 16 characters may break anywhere and are not counted). Such a cell
 * splits a short segment mid-word, which is how a 60-character name stacked in eight-character lines
 * (#3103). Each entry names the bucket; an empty list means every name wraps only at separators.
 */
async function bucketCellsSplittingSegments(page: Page): Promise<string[]> {
    return page.evaluate(() => {
        const headers = Array.from(document.querySelectorAll("table thead th"));
        const column = headers.findIndex((th) => /Bucket Name/.test(th.textContent || ""));
        if (column < 0) return [];
        const probe = document.createElement("span");
        probe.style.cssText = "position:absolute;visibility:hidden;white-space:nowrap";
        const split: string[] = [];
        for (const row of Array.from(document.querySelectorAll("table tbody tr"))) {
            const cell = row.children[column] as HTMLElement | undefined;
            const name = cell?.querySelector("span")?.textContent?.trim() || "";
            if (!cell || !name) continue;
            const longest = name
                .split(/(?<=[-._])/)
                .filter((segment) => segment.length <= 16)
                .reduce((a, b) => (b.length > a.length ? b : a), "");
            cell.appendChild(probe);
            probe.textContent = longest;
            const needed = probe.getBoundingClientRect().width;
            probe.remove();
            const style = getComputedStyle(cell);
            const inner =
                cell.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
            if (inner + 1 < needed) split.push(name);
        }
        return split;
    });
}

/** Opens the side navigation if it is closed, and waits for it to show. */
async function openNavigation(page: Page): Promise<void> {
    const open = page.getByRole("button", { name: /open .*navigation/i }).first();
    if (await open.isVisible().catch(() => false)) await open.click();
    await expect(page.getByRole("button", { name: /close .*navigation/i }).first()).toBeVisible();
}

/*
 * The table scrolls inside its own box, so the page itself never widens; the width that matters is
 * the table's against that box. The bucket's prefix and layout and the two upload-restriction
 * columns start hidden, so the six default columns (the bucket's name and the asset location among
 * them) fit beside an open navigation at 1280 and 1440 px. With map thumbnails on, the extra Map
 * column may scroll inside the table's box, so only the page overflow is checked there.
 */
test.describe("Databases list — width, navigation open", () => {
    for (const [name, viewport] of [
        ["laptop", VIEWPORTS.laptop],
        ["desktop", VIEWPORTS.desktop],
    ] as const) {
        test.describe(`${name} (${viewport.width} px)`, () => {
            test.use({ viewport });

            test("the table fits its container", async ({ page }) => {
                await openDatabases(page);
                await openNavigation(page);
                await expect(page.getByRole("columnheader", { name: /Bucket Name/ })).toBeVisible();
                await expect(page.getByRole("columnheader", { name: / Location\b/ })).toBeVisible();
                await expect(
                    page.getByRole("columnheader", {
                        name: /Base Bucket Prefix|Bucket Layout|Restrict (Metadata|File Upload)/,
                    })
                ).toHaveCount(0);
                // With the usage columns on, the Restrict columns and the Metadata link column start hidden too.
                if ((await page.getByRole("columnheader", { name: /^Downloads/ }).count()) > 0) {
                    await expect(
                        page.getByRole("columnheader", { name: /^Restrict / })
                    ).toHaveCount(0);
                }
                await expectNoPageOverflowX(page, "databases list");
                expect(
                    await bucketCellsSplittingSegments(page),
                    "bucket names split inside a short segment"
                ).toEqual([]);
                // A deployment with map thumbnails adds a fixed-width Map column the six-column
                // budget does not cover; there the table may scroll inside its box, so only the
                // page overflow above is asserted.
                const hasMapColumn =
                    (await page.getByRole("columnheader", { name: /^Map\b/ }).count()) > 0;
                // With Usage metrics on (#3103) the list shows Downloads, Uploads and Favorites and
                // starts with both Restrict columns and Metadata hidden, so it is seven default columns and
                // the table is held to its box.
                if (!hasMapColumn) {
                    expect(await tableOverflowX(page), "table wider than its container").toBe(0);
                }
            });
        });
    }
});

/**
 * #3309: the Asset Location column shows where a new asset of a database is written. Its value is
 * the bucket's prefix in canonical form (no leading `/`), then either `{assetId}/` or
 * `<databaseId>/{assetId}/`, so each shown value has that shape. Data-independent: the case skips
 * when no row shows one (no database with a bucket, or a role that reads none).
 */
const ASSET_LOCATION_SHAPE = /^([^/]+\/)*(\{assetId\}|[^/]+\/\{assetId\})\/$/;

test.describe("Databases list — Asset Location", () => {
    test("each shown location is a folder ending in the {assetId} placeholder", async ({
        page,
    }) => {
        await openDatabases(page);
        const header = page.getByRole("columnheader", { name: / Location\b/ });
        await expect(header).toBeVisible();
        // PathValue says the path once in a spoken copy beside its segmented display.
        const shown = await page
            .locator("table tbody [data-testid='bucket-path-spoken']")
            .allTextContents();
        test.skip(shown.length === 0, "No database on this page shows an asset location");
        for (const value of shown) {
            expect(value, `asset location ${value}`).toMatch(ASSET_LOCATION_SHAPE);
        }
    });
});

/**
 * #1279: with map thumbnails on, the page reads each database's location metadata only for the rows on
 * screen, never more than four at a time. The case skips when the deployment has no map column.
 */
test.describe("Databases list — map thumbnail reads", () => {
    test("no more metadata reads than rows on screen, at most four in flight", async ({ page }) => {
        let inFlight = 0;
        let peak = 0;
        const reads: string[] = [];
        await page.route(/\/database\/[^/]+\/metadata(\?.*)?$/, async (route) => {
            if (route.request().method() !== "GET") return route.fallback();
            reads.push(route.request().url());
            inFlight += 1;
            peak = Math.max(peak, inFlight);
            await new Promise((resolve) => setTimeout(resolve, 150));
            inFlight -= 1;
            await route.fallback();
        });
        await openDatabases(page);
        const toggle = page
            .getByRole("switch", { name: /map/i })
            .or(page.getByLabel(/map thumbnails/i));
        test.skip((await toggle.count()) === 0, "This deployment has no map thumbnails");
        await toggle.first().click();
        await page.waitForLoadState("networkidle").catch(() => undefined);
        const rows = await page.getByRole("row").count();
        expect(reads.length).toBeLessThanOrEqual(Math.max(rows - 1, 0));
        expect(peak).toBeLessThanOrEqual(4);
    });
});

/** #1300: a database the role cannot read shows a plain no-access message, with no Clear filter. */
test.describe("Database assets page — no access", () => {
    test("a 403 on the database read shows the generic message instead of No matches", async ({
        page,
    }) => {
        await page.route(/\/database\/e2e-no-such-database(\?.*)?$/, (route) =>
            route.request().method() === "GET"
                ? route.fulfill({ status: 403, json: { message: "Not Authorized" } })
                : route.fallback()
        );
        await page.goto("/#/databases/e2e-no-such-database/assets", {
            waitUntil: "domcontentloaded",
        });
        await expect(page.getByText(/does not exist or your role cannot read it/i)).toBeVisible({
            timeout: 60_000,
        });
        await expect(page.getByRole("button", { name: "Clear filter" })).toHaveCount(0);
        await expect(page.getByText("No matches")).toHaveCount(0);
    });
});

/**
 * #1902: a multi-select archive attempts every selected asset and names the refused one. The archive
 * calls are answered by the spec (the second is refused), so nothing in the environment changes.
 */
test.describe("Assets list — multi-select archive", () => {
    test("a refusal in the middle does not stop the rest and is named", async ({ page }) => {
        const attempted: string[] = [];
        await page.route(/\/database\/[^/]+\/assets\/[^/]+\/archiveAsset(\?.*)?$/, (route) => {
            attempted.push(route.request().url());
            return attempted.length === 2
                ? route.fulfill({ status: 400, json: { message: "e2e: refused" } })
                : route.fulfill({ status: 200, json: { message: "Success" } });
        });
        await page.goto("/#/assets/", { waitUntil: "domcontentloaded" });
        const checkboxes = page.getByRole("checkbox", { name: /select item|select row/i });
        await expect(checkboxes.first())
            .toBeVisible({ timeout: 60_000 })
            .catch(() => undefined);
        test.skip((await checkboxes.count()) < 3, "Fewer than three assets to select here");
        for (let i = 0; i < 3; i++) await checkboxes.nth(i).check();
        const del = page.getByRole("button", { name: /^Delete/ });
        test.skip(
            (await del.count()) === 0 || (await del.first().isDisabled()),
            "Delete is not offered to this role"
        );
        await del.first().click();
        await page
            .getByLabel(/reason/i)
            .first()
            .fill("e2e")
            .catch(() => undefined);
        await page.getByRole("button", { name: "Archive", exact: true }).click();
        await expect(page.getByText(/Not done:/)).toBeVisible({ timeout: 30_000 });
        expect(attempted).toHaveLength(3);
        await page.getByRole("button", { name: "Cancel" }).click();
    });
});
