/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Favorites and usage in the asset list view and the unified search (#3103, slice 5b).
 *
 * Data-independent (Rule 1): the list and search answers, and the favorite calls, are answered by the
 * spec with small made-up rows, so the cases run on any deployment, a clean one or a fork included,
 * and nothing is changed in the deployment's favorites or data. `/secure-config` is answered with the
 * USAGEMETRICS switch added or removed, so the on and off paths run whatever the deployment's setting.
 * The search cases skip with a reason when the deployment offers no unified search (no OpenSearch).
 *
 * Round 2 adds: Favorite Asset on file results, the Total Downloads and Last Upload Date filters, the
 * hidden Last Upload column, and the same star, columns and filters in natural-language mode.
 *
 * Cases: asset list (star toggle, Favorites only, default columns, switch off); search (star toggle,
 * Favorites only request, sort by Total Downloads, a failed favorites search, switch off); axe scans
 * of both pages in light and dark.
 */

import { expect, test } from "./support/scratchData";
import {
    gotoSearch,
    modeToolbar,
    searchQueryBox,
    searchSubmitButton,
    searchViewSegment,
    searchViewSwitch,
    selectSearchMode,
} from "./support/fixtures";
import { seriousAxeViolations } from "./support/a11y";

const ROWS = [
    {
        assetId: "e2e-fav-a",
        assetName: "E2E starred asset",
        databaseId: "e2e-fav-db",
        description: "d",
        assetType: "glb",
        tags: [],
        isFavorite: true,
        favCount: 2,
        metrics: { dl: { count: 12, lastAt: "2026-12-20T10:00:00.000Z" }, ul: { count: 1 } },
    },
    {
        assetId: "e2e-fav-b",
        assetName: "E2E plain asset",
        databaseId: "e2e-fav-db",
        description: "d",
        assetType: "glb",
        tags: [],
        isFavorite: false,
        favCount: 0,
        metrics: { dl: { count: 3 } },
    },
];

const HITS = ROWS.map((row, index) => ({
    _id: row.assetId,
    _score: 1,
    _index_type: "asset",
    isFavorite: row.isFavorite,
    _source: {
        str_assetid: row.assetId,
        str_assetname: row.assetName,
        str_databaseid: row.databaseId,
        str_assettype: "glb",
        num_um_dl_count: index === 0 ? 12 : 3,
    },
}));

async function setSwitch(page: any, on: boolean) {
    await page.addInitScript((enable: boolean) => {
        try {
            const raw = window.localStorage.getItem("vams_cache_config");
            if (!raw) return;
            const config = JSON.parse(raw);
            const rest = (
                Array.isArray(config.featuresEnabled) ? config.featuresEnabled : []
            ).filter((f: string) => f !== "USAGEMETRICS");
            config.featuresEnabled = enable ? [...rest, "USAGEMETRICS"] : rest;
            window.localStorage.setItem("vams_cache_config", JSON.stringify(config));
        } catch {
            // an unreadable cache is left as it is; /secure-config below still answers
        }
    }, on);
    await page.route(/\/secure-config$/, async (route: any) => {
        const response = await route.fetch({ timeout: 45_000 });
        const body = await response.json();
        const features: string[] = Array.isArray(body.featuresEnabled) ? body.featuresEnabled : [];
        const rest = features.filter((f) => f !== "USAGEMETRICS");
        await route.fulfill({
            response,
            json: { ...body, featuresEnabled: on ? [...rest, "USAGEMETRICS"] : rest },
        });
    });
}

interface Seen {
    listQueries: string[];
    searchBodies: any[];
    favoritePuts: number;
}

async function mockApi(page: any, options: { searchStatus?: number } = {}): Promise<Seen> {
    const seen: Seen = { listQueries: [], searchBodies: [], favoritePuts: 0 };
    await page.route(/\/assets(\?.*)?$/, (route: any) => {
        if (route.request().method() !== "GET") return route.fallback();
        const url = route.request().url();
        seen.listQueries.push(url);
        const favoritesOnly = url.includes("favoritesOnly=true");
        return route.fulfill({
            status: 200,
            json: { Items: favoritesOnly ? [ROWS[0]] : ROWS },
        });
    });
    await page.route(/\/search$/, (route: any) => {
        if (route.request().method() !== "POST") return route.fallback();
        const body = route.request().postDataJSON();
        seen.searchBodies.push(body);
        if (options.searchStatus && body.favoritesOnly) {
            return route.fulfill({
                status: options.searchStatus,
                json: { message: "e2e: favorites read failed" },
            });
        }
        const hits = body.favoritesOnly ? [HITS[0]] : HITS;
        return route.fulfill({
            status: 200,
            json: {
                hits: { total: { value: hits.length, relation: "eq" }, hits },
                aggregations: {},
                aggregationTotal: hits.length,
            },
        });
    });
    await page.route(/\/assets\/[^/]+\/favorite$/, (route: any) => {
        const method = route.request().method();
        if (method === "PUT") {
            seen.favoritePuts += 1;
            return route.fulfill({ status: 200, json: { isFavorite: true, changed: true } });
        }
        if (method === "DELETE") {
            return route.fulfill({ status: 200, json: { isFavorite: false, changed: true } });
        }
        return route.fallback();
    });
    return seen;
}

async function openList(page: any) {
    await page.goto("about:blank");
    await gotoSearch(page, { tab: "asset-list" });
    if (await searchViewSwitch(page).count()) {
        await expect(searchViewSegment(page, /list$/i)).toHaveAttribute("aria-pressed", "true");
    }
    await expect(page.getByText("E2E plain asset")).toBeVisible({ timeout: 60_000 });
}

async function openSearch(page: any) {
    await page.goto("about:blank");
    await gotoSearch(page);
    if (!(await searchViewSwitch(page).count())) {
        test.skip(true, "This deployment offers no unified search (no OpenSearch)");
    }
    await expect(page.getByText("E2E plain asset")).toBeVisible({ timeout: 60_000 });
}

const addStar = (page: any, name: string) =>
    page.getByRole("button", { name: `Add ${name} to your favorites` });
const removeStar = (page: any, name: string) =>
    page.getByRole("button", { name: `Remove ${name} from your favorites` });

test.describe("Usage metrics: asset list view", () => {
    test("switch on: star column, Total Downloads, and no other usage column by default", async ({
        page,
    }) => {
        const seen = await mockApi(page);
        await setSwitch(page, true);
        await openList(page);
        expect(seen.listQueries.some((u) => u.includes("includeMetrics=true"))).toBe(true);
        await expect(page.getByRole("columnheader", { name: /^Favorite/ })).toBeVisible();
        await expect(page.getByRole("columnheader", { name: /^Total Downloads/ })).toBeVisible();
        await expect(page.getByRole("columnheader", { name: /^Total Uploads/ })).toHaveCount(0);
        await expect(page.getByRole("columnheader", { name: /^Total Workflow Runs/ })).toHaveCount(
            0
        );
        await expect(removeStar(page, "E2E starred asset")).toHaveAttribute("aria-pressed", "true");
    });

    test("the star toggles from the keyboard and the row updates without a refetch", async ({
        page,
    }) => {
        const seen = await mockApi(page);
        await setSwitch(page, true);
        await openList(page);
        const before = seen.listQueries.length;
        const star = addStar(page, "E2E plain asset");
        await star.focus();
        await page.keyboard.press("Enter");
        await expect(removeStar(page, "E2E plain asset")).toHaveAttribute("aria-pressed", "true");
        expect(seen.favoritePuts).toBe(1);
        expect(seen.listQueries.length).toBe(before);
    });

    test("Favorites only lists the starred asset and restarts the list", async ({ page }) => {
        const seen = await mockApi(page);
        await setSwitch(page, true);
        await openList(page);
        await page.getByRole("checkbox", { name: /Favorites only/ }).click();
        await expect(page.getByText("E2E plain asset")).toHaveCount(0);
        await expect(page.getByText("E2E starred asset")).toBeVisible();
        expect(seen.listQueries.some((u) => u.includes("favoritesOnly=true"))).toBe(true);
    });

    test("switch off: no metrics request, no star, no Favorites only", async ({ page }) => {
        const seen = await mockApi(page);
        await setSwitch(page, false);
        await openList(page);
        expect(seen.listQueries.filter((u) => /includeMetrics|favoritesOnly/.test(u))).toEqual([]);
        await expect(page.getByRole("checkbox", { name: /Favorites only/ })).toHaveCount(0);
        await expect(page.getByRole("columnheader", { name: /^Favorite/ })).toHaveCount(0);
    });
});

test.describe("Usage metrics: unified search", () => {
    test("switch on: star and Total Downloads, includeMetrics in the request", async ({ page }) => {
        const seen = await mockApi(page);
        await setSwitch(page, true);
        await openSearch(page);
        expect(seen.searchBodies.some((b) => b.includeMetrics === true)).toBe(true);
        await expect(page.getByRole("columnheader", { name: /^Favorite/ })).toBeVisible();
        await expect(page.getByRole("columnheader", { name: /^Total Downloads/ })).toBeVisible();
        await expect(page.getByText(/can lag the details page by about a minute/)).toBeVisible();
        await addStar(page, "E2E plain asset").click();
        await expect(removeStar(page, "E2E plain asset")).toHaveAttribute("aria-pressed", "true");
    });

    test("Favorites only sends favoritesOnly and narrows the results", async ({ page }) => {
        const seen = await mockApi(page);
        await setSwitch(page, true);
        await openSearch(page);
        await page.getByRole("checkbox", { name: /Favorites only/ }).click();
        await expect(page.getByText("E2E plain asset")).toHaveCount(0, { timeout: 30_000 });
        expect(seen.searchBodies.some((b) => b.favoritesOnly === true)).toBe(true);
    });

    test("sorting by Total Downloads sends the counter as the sort field", async ({ page }) => {
        const seen = await mockApi(page);
        await setSwitch(page, true);
        await openSearch(page);
        // The table draws a sticky copy of its header over the real one, and the copy takes the
        // click; Playwright's actionability check sees that as an obstruction, so the click is sent
        // without it (it lands on the copy's Total Downloads label, as a user's click does).
        await page
            .getByRole("columnheader", { name: /^Total Downloads/ })
            .first()
            .click({ force: true });
        await expect
            .poll(() =>
                seen.searchBodies.some((b) =>
                    (b.sort || []).some((s: any) => s.field === "num_um_dl_count")
                )
            )
            .toBe(true);
    });

    test("a failed favorites search says it failed and does not read as no results", async ({
        page,
    }) => {
        await mockApi(page, { searchStatus: 500 });
        await setSwitch(page, true);
        await openSearch(page);
        await page.getByRole("checkbox", { name: /Favorites only/ }).click();
        await expect(page.getByText("Search failed").first()).toBeVisible({ timeout: 30_000 });
        await expect(page.getByText(/None of your favorite/)).toHaveCount(0);
    });

    test("switch off: no includeMetrics, no star, no Favorites only", async ({ page }) => {
        const seen = await mockApi(page);
        await setSwitch(page, false);
        await openSearch(page);
        expect(seen.searchBodies.filter((b) => b.includeMetrics || b.favoritesOnly)).toEqual([]);
        await expect(page.getByRole("checkbox", { name: /Favorites only/ })).toHaveCount(0);
        await expect(page.getByRole("columnheader", { name: /^Favorite/ })).toHaveCount(0);
    });
});

// ---------------------------------------------------------------------------------------------
// Round 2: Favorite Asset on file results, Total Downloads and Last Upload filters, and the same
// columns and filters in natural-language mode. Answers are made up by the spec; nothing in the
// deployment is read or changed.
// ---------------------------------------------------------------------------------------------

const FILE_HITS = [
    {
        _id: "f1",
        _score: 1,
        _index_type: "file",
        isFavorite: true,
        _source: {
            str_key: "e2e/model.glb",
            str_assetid: "e2e-fav-a",
            str_assetname: "E2E starred asset",
            str_databaseid: "e2e-fav-db",
            str_fileext: "glb",
            num_um_dl_count: 4,
        },
    },
    {
        _id: "f2",
        _score: 1,
        _index_type: "file",
        isFavorite: false,
        _source: {
            str_key: "e2e/other.glb",
            str_assetid: "e2e-fav-b",
            str_assetname: "E2E plain asset",
            str_databaseid: "e2e-fav-db",
            str_fileext: "glb",
        },
    },
];

async function mockFileSearch(page: any): Promise<any[]> {
    const bodies: any[] = [];
    await page.route(/\/search$/, (route: any) => {
        if (route.request().method() !== "POST") return route.fallback();
        const body = route.request().postDataJSON();
        bodies.push(body);
        const hits = (body.entityTypes || []).includes("file") ? FILE_HITS : HITS;
        return route.fulfill({
            status: 200,
            json: {
                hits: { total: { value: hits.length, relation: "eq" }, hits },
                aggregations: {},
                aggregationTotal: hits.length,
            },
        });
    });
    return bodies;
}

const openFilters = async (page: any) => {
    const header = page.getByText("Advanced Filters").first();
    await header.click();
};

test.describe("Usage metrics: round 2, keyword search", () => {
    test("file results show a read-only Favorite Asset star", async ({ page }) => {
        await mockFileSearch(page);
        await setSwitch(page, true);
        await openSearch(page);
        await page.getByRole("button", { name: "Files", exact: true }).click();
        await expect(page.getByText("e2e/model.glb")).toBeVisible({ timeout: 60_000 });
        await expect(page.getByRole("columnheader", { name: /Favorite Asset/ })).toBeVisible();
        await expect(page.getByLabel("Asset is a favorite: E2E starred asset")).toBeVisible();
        await expect(page.getByLabel("Asset is not a favorite: E2E plain asset")).toBeVisible();
        // No toggle in the file view: the star cannot be changed from here.
        await expect(page.locator("table [aria-pressed]")).toHaveCount(0);
    });

    test("Total Downloads and Last Upload Date filters are sent as ranges", async ({ page }) => {
        const seen = await mockApi(page);
        await setSwitch(page, true);
        await openSearch(page);
        await openFilters(page);
        await page.getByTestId("search-usage-downloads-toggle").locator("input").check();
        await page.getByPlaceholder("Downloads", { exact: true }).fill("5");
        await expect
            .poll(() =>
                seen.searchBodies.some((b) =>
                    (b.filters || []).some((f: any) =>
                        String(f.query_string?.query).includes("num_um_dl_count:[5 TO *]")
                    )
                )
            )
            .toBe(true);
        await expect(page.getByTestId("search-usage-lastupload-toggle")).toBeVisible();
    });

    test("Last Upload is a hidden column until chosen, and files have no Last Upload filter", async ({
        page,
    }) => {
        await mockFileSearch(page);
        await setSwitch(page, true);
        await openSearch(page);
        await expect(page.getByRole("columnheader", { name: /^Last Upload/ })).toHaveCount(0);
        await page.getByRole("button", { name: "Files", exact: true }).click();
        await openFilters(page);
        await expect(page.getByTestId("search-usage-downloads-toggle")).toBeVisible();
        await expect(page.getByTestId("search-usage-lastupload-toggle")).toHaveCount(0);
    });
});

test.describe("Usage metrics: round 2, natural-language search", () => {
    test("the star, counters and filters ride in the natural-language request", async ({
        page,
    }) => {
        await mockApi(page);
        const nlpBodies: any[] = [];
        await page.route(/\/search\/nlp$/, (route: any) => {
            nlpBodies.push(route.request().postDataJSON());
            return route.fulfill({
                status: 200,
                json: {
                    hits: { total: { value: HITS.length, relation: "gte" }, hits: HITS },
                    aggregations: {},
                    aggregationTotal: HITS.length,
                    nlp: {
                        query: "q",
                        embeddingModelId: "m",
                        databasesSearched: 1,
                        candidatesEvaluated: 2,
                        itemsCollapsed: 0,
                        classIntent: [],
                        truncated: false,
                    },
                    warnings: [],
                },
            });
        });
        await setSwitch(page, true);
        await openSearch(page);
        if (!(await modeToolbar(page).count())) {
            test.skip(true, "This deployment offers only one search engine");
        }
        await selectSearchMode(page, "nlp");
        await searchQueryBox(page).fill("starred asset");
        await searchSubmitButton(page).click();
        await expect(page.getByText("E2E starred asset")).toBeVisible({ timeout: 60_000 });
        expect(nlpBodies.some((b) => b.includeMetrics === true)).toBe(true);
        await expect(page.getByRole("columnheader", { name: /^Favorite/ })).toBeVisible();
        await expect(page.getByRole("columnheader", { name: /^Total Downloads/ })).toBeVisible();
        await page.getByRole("checkbox", { name: /Favorites only/ }).click();
        await openFilters(page);
        await page.getByTestId("search-usage-downloads-toggle").locator("input").check();
        await page.getByLabel("Total Downloads", { exact: true }).fill("2");
        await expect
            .poll(() =>
                nlpBodies.some(
                    (b) =>
                        b.favoritesOnly === true &&
                        b.totalDownloadsMin === 2 &&
                        !(b.filters || []).some((f: any) =>
                            String(f.query_string?.query).includes("um_")
                        )
                )
            )
            .toBe(true);
    });
});

for (const theme of ["dark", "light"]) {
    test.describe(`Usage metrics: asset list and search accessibility (axe, ${theme})`, () => {
        test.beforeEach(async ({ page }) => {
            await page.addInitScript(
                (t) => localStorage.setItem("vams-theme-preference", t),
                theme
            );
        });

        test("asset list with the star column", async ({ page }) => {
            await mockApi(page);
            await setSwitch(page, true);
            await openList(page);
            await expect(removeStar(page, "E2E starred asset")).toBeVisible();
            expect(await seriousAxeViolations(page)).toEqual([]);
        });

        test("search table with the star column", async ({ page }) => {
            await mockApi(page);
            await setSwitch(page, true);
            await openSearch(page);
            await expect(removeStar(page, "E2E starred asset")).toBeVisible();
            expect(await seriousAxeViolations(page)).toEqual([]);
        });
    });
}
