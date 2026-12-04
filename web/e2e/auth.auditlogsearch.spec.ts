/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { test, expect, Page } from "@playwright/test";
import { AuditMockMode, installAuditMocks } from "./support/auditSearchMocks";
import {
    expectNoPageOverflowX,
    NO_ACCESS_HEADING,
    pageAllowed,
    sideNavigation,
    VIEWPORTS,
    watchConsoleErrors,
} from "./support/fixtures";

/**
 * Audit Log Search page: permanent smoke coverage. The page's `/audit/*` calls are answered by a
 * scripted API (support/auditSearchMocks.ts), so the spec needs no audit data and passes on a
 * deployment without the audit backend. The web-route decision (`POST /auth/routes`) is read from
 * the real API and then changed to allow or deny the page, which is how the nav item and the page
 * gate are proven for both outcomes with one login. The real-API check runs separately, after
 * the backend is deployed.
 *
 * Role-aware (#2217): only the Audit Log Search route is changed. The Compliance Audit Log is a page
 * of its own with its own web route, so a role that may not open it sees the app's "You do not have
 * access to this page" panel there, and the cases about its link to Audit Log Search skip with that
 * reason. Every other case runs for any role.
 *
 * E2E_HARNESS=1 runs the page-only cases against a stub shell (no sign-in, no side navigation); the
 * cases that need the real shell skip themselves there.
 */

const HARNESS = process.env.E2E_HARNESS === "1";
const PAGE = "/#/auth/audit-log-search/";
const WEB_ROUTE = "/auth/audit-log-search";
const COMPLIANCE_AUDIT = "/#/compliance/audit/";
const COMPLIANCE_AUDIT_HEADING = /^Compliance Audit Log/;
const COMPLIANCE_AUDIT_DENIED = `This role may not open the Compliance Audit Log (the app shows "${NO_ACCESS_HEADING}"), so its link to Audit Log Search cannot be checked`;

/**
 * The Compliance Audit Log's link to Audit Log Search: the one in its header's sentence, not the
 * side navigation's item of the same name.
 */
const complianceSearchLink = (page: Page) =>
    page
        .getByText(/Looking for who called the API\?/)
        .getByRole("link", { name: "Audit Log Search" });

/** Lets the real `/auth/routes` answer, then adds or removes the audit page from the allowed list. */
async function decideAuditPage(page: Page, allowed: boolean) {
    await page.route(/\/auth\/routes$/, async (route) => {
        if (route.request().method() !== "POST") return route.fallback();
        const response = await route.fetch({ timeout: 45_000 });
        const body = await response.json();
        const list: { method: string; route__path: string }[] = Array.isArray(body.allowedRoutes)
            ? body.allowedRoutes.filter((r: { route__path: string }) => r.route__path !== WEB_ROUTE)
            : [];
        if (allowed) list.push({ method: "GET", route__path: WEB_ROUTE });
        await route.fulfill({ response, json: { ...body, allowedRoutes: list } });
    });
}

async function openPage(page: Page, mode: AuditMockMode = "ok", hash = PAGE) {
    const mock = await installAuditMocks(page, mode);
    if (!HARNESS) await decideAuditPage(page, true);
    await page.goto(hash);
    const heading = page.getByRole("heading", { level: 1, name: "Audit Log Search" });
    // The shell signs in and reads the real route decision before the page mounts; on a cold or busy
    // deployment that can pass 30 s. One reload then gives a warm start, so a slow shell never fails
    // a case that is about the page (the only failure seen in 21 cases was this wait).
    try {
        await expect(heading).toBeVisible({ timeout: 30_000 });
    } catch {
        await page.reload();
        await expect(heading).toBeVisible({ timeout: 60_000 });
    }
    return mock;
}

const searchButton = (page: Page) => page.getByRole("button", { name: "Search", exact: true });
const results = (page: Page) => page.getByRole("table", { name: "Audit records" });
/** The app's toast stack (Flashbar in a labelled fixed container). */
const toasts = (page: Page) => page.getByLabel("Notifications");
/** Opens an info popover by its icon's accessible name. */
const openInfo = async (page: Page, name: string) => {
    await page.getByRole("button", { name, exact: true }).click();
};

async function runSearch(page: Page) {
    await expect(searchButton(page)).toBeEnabled();
    await searchButton(page).click();
    await expect(results(page).getByText("assetUpdate").first()).toBeVisible({ timeout: 30_000 });
}

/** Adds a token through the property filter the way a user types it: property, operator, value. */
async function addFilter(page: Page, text: string) {
    const input = page.getByRole("combobox", { name: "Filters" });
    await input.click();
    await input.fill(text);
    await input.press("Enter");
}

test.describe("Audit Log Search: access", () => {
    test.skip(HARNESS, "needs the real navigation and web-route decision");

    test("the nav item and the page appear when the API allows the route", async ({ page }) => {
        await installAuditMocks(page);
        await decideAuditPage(page, true);
        await page.goto("/#/");
        await expect(
            sideNavigation(page).getByRole("link", { name: "Audit Log Search" })
        ).toBeVisible({ timeout: 60_000 });
        await sideNavigation(page).getByRole("link", { name: "Audit Log Search" }).click();
        await expect(
            page.getByRole("heading", { level: 1, name: "Audit Log Search" })
        ).toBeVisible();
    });

    test("neither the nav item nor the page appear when the API denies the route", async ({
        page,
    }) => {
        await installAuditMocks(page);
        await decideAuditPage(page, false);
        await page.goto("/#/");
        // The side navigation lists its entries once the web-route check has answered, whatever
        // the role (waiting on an admin-only entry cost a role without it the whole timeout).
        await expect(sideNavigation(page).first()).toBeVisible({ timeout: 60_000 });
        await expect(
            sideNavigation(page).getByRole("link", { name: "Audit Log Search" })
        ).toHaveCount(0);
        await page.goto(PAGE);
        await expect(page.getByText("You do not have access to this page")).toBeVisible({
            timeout: 60_000,
        });
        await expect(searchButton(page)).toHaveCount(0);
    });

    test("the compliance Audit Log links to the page only when it is allowed", async ({ page }) => {
        await installAuditMocks(page);
        await decideAuditPage(page, true);
        await page.goto(COMPLIANCE_AUDIT);
        test.skip(!(await pageAllowed(page, COMPLIANCE_AUDIT_HEADING)), COMPLIANCE_AUDIT_DENIED);
        await expect(complianceSearchLink(page)).toBeVisible({ timeout: 60_000 });
    });
});

/**
 * Makes `/secure-config` answer as a deployment with Audit Log Search switched off: the real answer
 * with the AUDITLOGSEARCH switch removed from `featuresEnabled`. The web-route decision is still
 * allowed, so the cases prove the switch hides the page on its own and that nothing it hides is a
 * permission.
 */
async function switchSearchOff(page: Page) {
    await page.route(/\/secure-config$/, async (route) => {
        const response = await route.fetch({ timeout: 45_000 });
        const body = await response.json();
        const features: string[] = Array.isArray(body.featuresEnabled) ? body.featuresEnabled : [];
        await route.fulfill({
            response,
            json: { ...body, featuresEnabled: features.filter((f) => f !== "AUDITLOGSEARCH") },
        });
    });
}

test.describe("Audit Log Search: the deployment switched it off", () => {
    test.skip(HARNESS, "needs the real navigation and secure-config");

    test("no nav item, and a direct URL shows the not-enabled state", async ({ page }) => {
        const mock = await installAuditMocks(page);
        await decideAuditPage(page, true);
        await switchSearchOff(page);
        await page.goto(PAGE);
        await expect(
            page.getByText("Audit Log Search is not enabled on this deployment")
        ).toBeVisible({ timeout: 60_000 });
        await expect(
            page.getByRole("heading", { level: 1, name: "Audit Log Search" })
        ).toBeVisible();
        await expect(searchButton(page)).toHaveCount(0);
        // The side navigation has its entries, and none for the page although the route is allowed.
        await expect(sideNavigation(page).first()).toBeVisible({ timeout: 60_000 });
        await expect(page.getByRole("link", { name: "Audit Log Search" })).toHaveCount(0);
        // The page made no /audit call (the mock layer records every one it answers).
        expect(mock.requests).toEqual([]);
    });

    test("the compliance Audit Log has no link to the page", async ({ page }) => {
        await installAuditMocks(page);
        await decideAuditPage(page, true);
        await switchSearchOff(page);
        await page.goto(COMPLIANCE_AUDIT);
        test.skip(!(await pageAllowed(page, COMPLIANCE_AUDIT_HEADING)), COMPLIANCE_AUDIT_DENIED);
        await expect(complianceSearchLink(page)).toHaveCount(0);
        await expect(page.getByRole("link", { name: "Audit Log Search" })).toHaveCount(0);
    });
});

test.describe("Audit Log Search: search", () => {
    test("a full search: start, long-poll, page, record details, export", async ({ page }) => {
        const errors = watchConsoleErrors(page);
        const mock = await openPage(page);

        // Nothing runs until the user asks.
        expect(mock.starts).toHaveLength(0);
        await expect(page.getByText("No results yet")).toBeVisible();

        await runSearch(page);
        expect(mock.starts).toHaveLength(1);
        expect(mock.starts[0]).not.toHaveProperty("query");
        expect(mock.starts[0].includeProbes).toBe(false);
        // The page asked the server to wait (long-poll) rather than polling at a rapid fixed rate.
        expect(Number(mock.polls[0].get("wait"))).toBeGreaterThan(0);
        // The start warning is information: an info icon beside the results, not a banner.
        await expect(page.getByText(/could not be used to narrow the scan/)).toHaveCount(0);
        await openInfo(page, "About these results");
        await expect(page.getByText(/could not be used to narrow the scan/)).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(page.getByText(/could not be used to narrow the scan/)).toHaveCount(0);

        // Server paging: first page of three, then the next by token.
        await expect(results(page).getByRole("radio")).toHaveCount(3);
        await page.getByRole("button", { name: "Next page of records" }).click();
        await expect(results(page).getByText("user4@example.com").first()).toBeVisible();
        expect(mock.polls.some((q) => q.get("startingToken") === "3")).toBe(true);
        await page.getByRole("button", { name: "Page 1 of records" }).click();

        // Record details: structured, and hostile text stays text.
        await results(page).getByRole("radio").first().check();
        await expect(page.getByRole("heading", { name: "Record details" })).toBeVisible();
        await expect(page.getByTestId("audit-value-tree")).toContainText("<img src=x");
        expect(await page.evaluate(() => (window as any).__auditXss)).toBeUndefined();
        expect(await page.locator("img[src='x'], #root script").count()).toBe(0);
        await expect(
            page.getByRole("button", { name: "Show records of this request" })
        ).toBeVisible();
        await page.getByRole("button", { name: "Close record details" }).click();
        await expect(page.getByRole("heading", { name: "Record details" })).toHaveCount(0);

        // Export: the dialog says what the file holds and the file is the server's text, joined.
        await page.getByRole("button", { name: "Export", exact: true }).click();
        const dialog = page.getByRole("dialog", { name: "Export audit records" });
        await expect(dialog).toContainText("7 records");
        const [download] = await Promise.all([
            page.waitForEvent("download"),
            dialog.getByRole("button", { name: "Export", exact: true }).click(),
        ]);
        expect(download.suggestedFilename()).toMatch(/^audit-log-\d{8}T\d{6}Z\.csv$/);
        expect(mock.exports.map((q) => q.get("format"))).toEqual(["csv", "csv"]);

        expect(errors, `console errors: ${errors.join(" | ")}`).toHaveLength(0);
    });

    test("filters reach the server as named values, and contains is checked first", async ({
        page,
    }) => {
        const mock = await openPage(page);
        await addFilter(page, "User = alice@example.com");
        await addFilter(page, "Outcome = denied");
        await expect(page.getByText("alice@example.com").first()).toBeVisible();

        // A contains term outside the server's rules is refused before any request.
        await addFilter(page, "Contains : ab");
        await expect(page.getByText(/A contains term has 3 to 64 characters/)).toBeVisible();
        await expect(searchButton(page)).toBeDisabled();
        await page.getByRole("button", { name: /Remove filter Contains/ }).click();
        await addFilter(page, "Contains : report.usd");
        await page.getByLabel("Hide permission-probe records").uncheck();

        await runSearch(page);
        expect(mock.starts[0]).toMatchObject({
            users: ["alice@example.com"],
            outcomes: ["denied"],
            contains: ["report.usd"],
            includeProbes: true,
        });
        // The candidate limit the server reported is a toast, shown once, and dismissible.
        await expect(toasts(page).getByText(/reached its record limit/)).toBeVisible();
        await expect(toasts(page).getByText(/reached its record limit/)).toHaveCount(1);
        await toasts(page)
            .getByRole("button", { name: /Dismiss warning/ })
            .click();
        await expect(page.getByText(/reached its record limit/)).toHaveCount(0);
    });

    test("a link restores the filters and does not run the search; reload keeps them", async ({
        page,
    }) => {
        const mock = await openPage(
            page,
            "ok",
            `${PAGE}?user=carol%40example.com&outcome=failed&rel=7d&sort=asc`
        );
        await expect(page.getByText("carol@example.com").first()).toBeVisible();
        await page.waitForTimeout(1000);
        expect(mock.starts).toHaveLength(0);
        await page.reload();
        await expect(page.getByText("carol@example.com").first()).toBeVisible();
        expect(page.url()).toContain("user=carol%40example.com");
        expect(page.url()).toContain("rel=7d");
        expect(mock.starts).toHaveLength(0);
        await runSearch(page);
        expect(mock.starts[0]).toMatchObject({ users: ["carol@example.com"], sort: "asc" });
    });

    test("the records of one request: a new search by request ID", async ({ page }) => {
        const mock = await openPage(page);
        await runSearch(page);
        await results(page).getByRole("radio").first().check();
        await page.getByRole("button", { name: "Show records of this request" }).click();
        await expect.poll(() => mock.starts.length).toBe(2);
        expect(mock.starts[1].requestIds).toEqual(["00000000-0000-4000-8000-000000000001"]);
        expect(mock.starts[1].includeProbes).toBe(true);
        expect(page.url()).toContain("requestId=");
    });

    test("stop ends a running search and says no records are kept", async ({ page }) => {
        const mock = await openPage(page);
        mock.holdRunning = true;
        await searchButton(page).click();
        await expect(page.getByTestId("audit-progress")).toContainText(
            "1200 records scanned so far"
        );
        await expect(page.getByTestId("audit-progress")).not.toContainText("matched");
        mock.holdRunning = false;
        await page.getByRole("button", { name: "Stop", exact: true }).click();
        await expect(page.getByText("Search stopped")).toBeVisible();
        await expect(page.getByText(/A stopped search shows no records/)).toHaveCount(0);
        await openInfo(page, "About the stopped search");
        await expect(page.getByText(/A stopped search shows no records/)).toBeVisible();
        expect(mock.stops).toBe(1);
    });

    test("stop pressed before the search handle arrives still cancels the search", async ({
        page,
    }) => {
        const mock = await openPage(page);
        mock.startDelayMs = 800;
        await searchButton(page).click();
        await page.getByRole("button", { name: "Stop", exact: true }).click();
        await expect(page.getByText("Search stopped")).toBeVisible();
        // The start answers after the stop: the handle is cancelled at once and no poll is made.
        await expect.poll(() => mock.stops).toBe(1);
        expect(mock.polls).toHaveLength(0);
        await expect(page.getByText("Search stopped")).toBeVisible();
    });
});

test.describe("Audit Log Search: states", () => {
    const cases: [AuditMockMode, string | RegExp][] = [
        ["empty", "No records"],
        ["startDenied", "You do not have access to audit logs."],
        ["startThrottled", /The service is busy/],
        ["startTooMany", "Too many audit searches are running. Try again later."],
        ["expired", "These results expired. Run the search again."],
        ["failed", /The search failed/],
    ];
    for (const [mode, text] of cases) {
        test(`${mode}: says so in words`, async ({ page }) => {
            await openPage(page, mode);
            await searchButton(page).click();
            await expect(page.getByText(text).first()).toBeVisible({ timeout: 30_000 });
            await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        });
    }

    test("a failed search is a dismissible toast, and not a banner in the page", async ({
        page,
    }) => {
        await openPage(page, "failed");
        await searchButton(page).click();
        const toast = toasts(page).getByText(/The search failed/);
        await expect(toast).toBeVisible({ timeout: 30_000 });
        await expect(toasts(page).getByText("The search could not be completed")).toBeVisible();
        await toasts(page)
            .getByRole("button", { name: /Dismiss error/ })
            .click();
        await expect(toast).toHaveCount(0);
    });

    test("a throttled search raises one toast, however often it is tried again", async ({
        page,
    }) => {
        await openPage(page, "startThrottled");
        const busy = toasts(page).getByText("The service is busy", { exact: true });
        await searchButton(page).click();
        await expect(busy).toBeVisible({ timeout: 30_000 });
        await searchButton(page).click();
        await expect(busy).toHaveCount(1);
    });

    test("no access to any group: a panel, no search form", async ({ page }) => {
        await openPage(page, "noGroups");
        await expect(page.getByText("No audit logs available to you")).toBeVisible();
        await expect(searchButton(page)).toHaveCount(0);
    });

    test("a denied group list: the no-access panel", async ({ page }) => {
        await openPage(page, "groupsDenied");
        await expect(page.getByText("You do not have access to audit logs.")).toBeVisible();
        await expect(searchButton(page)).toHaveCount(0);
    });
});

test.describe("Audit Log Search: info icons and layout", () => {
    test("an info popover opens with the mouse and the keyboard and closes with Escape", async ({
        page,
    }) => {
        await openPage(page);
        const hint = page.getByText(/Contains searches the identifiers/);
        await expect(hint).toHaveCount(0);

        await openInfo(page, "About the filters");
        await expect(hint).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(hint).toHaveCount(0);
        // The icon keeps focus, so the keyboard user can open it again.
        const icon = page.getByRole("button", { name: "About the filters", exact: true });
        await expect(icon).toBeFocused();
        await page.keyboard.press("Enter");
        await expect(hint).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(hint).toHaveCount(0);

        await openInfo(page, "About the time range");
        await expect(page.getByText(/Times are in UTC/)).toBeVisible();
    });

    test("the progress and the info sit beside the Search button while a search runs", async ({
        page,
    }) => {
        const mock = await openPage(page);
        mock.holdRunning = true;
        await searchButton(page).click();
        const progress = page.getByTestId("audit-progress");
        await expect(progress).toContainText("records scanned so far");
        await expect(page.getByText("Searching the audit logs")).toHaveCount(0);
        const stop = await page.getByRole("button", { name: "Stop", exact: true }).boundingBox();
        const box = await progress.boundingBox();
        expect(stop && box && Math.abs(stop.y - box.y) < 60).toBe(true);
        mock.holdRunning = false;
        await page.getByRole("button", { name: "Stop", exact: true }).click();
    });

    test("at 1280 the time range, the order and Search sit to the right of the filter", async ({
        page,
    }) => {
        await page.setViewportSize({ width: 1280, height: 900 });
        await openPage(page);
        const filter = await page.getByTestId("audit-filter-column").boundingBox();
        const controls = await page.getByTestId("audit-search-controls").boundingBox();
        const search = await searchButton(page).boundingBox();
        if (!filter || !controls || !search) throw new Error("layout boxes missing");
        expect(controls.x).toBeGreaterThanOrEqual(filter.x + filter.width - 1);
        expect(search.x).toBeGreaterThan(filter.x + filter.width - 1);
        await expectNoPageOverflowX(page, "Audit Log Search at 1280");
    });

    test("at 360 the controls stack below the filter", async ({ page }) => {
        await page.setViewportSize(VIEWPORTS.phone);
        await openPage(page);
        const filter = await page.getByTestId("audit-filter-column").boundingBox();
        const search = await searchButton(page).boundingBox();
        if (!filter || !search) throw new Error("layout boxes missing");
        expect(search.y).toBeGreaterThanOrEqual(filter.y + filter.height - 1);
        await expectNoPageOverflowX(page, "Audit Log Search at 360");
    });
});

test.describe("Audit Log Search: appearance and keyboard", () => {
    for (const theme of ["light", "dark"] as const) {
        test(`${theme} theme renders results without errors`, async ({ page }) => {
            const errors = watchConsoleErrors(page);
            await page.addInitScript(
                (value) => localStorage.setItem("vams-theme-preference", value),
                theme
            );
            await openPage(page);
            await runSearch(page);
            await results(page).getByRole("radio").first().check();
            await expect(page.getByRole("heading", { name: "Record details" })).toBeVisible();
            expect(errors).toHaveLength(0);
        });
    }

    test("a phone-width viewport does not scroll the page sideways", async ({ page }) => {
        await page.setViewportSize(VIEWPORTS.phone);
        await openPage(page);
        await runSearch(page);
        await expectNoPageOverflowX(page, "Audit Log Search at phone width");
        await expect(searchButton(page)).toBeVisible();
    });

    test("the whole flow works from the keyboard", async ({ page }) => {
        const mock = await openPage(page);
        const input = page.getByRole("combobox", { name: "Filters" });
        await input.focus();
        await page.keyboard.type("User = dave@example.com");
        await page.keyboard.press("Enter");
        // Tab from the form to the Search button and press it.
        await searchButton(page).focus();
        await expect(searchButton(page)).toBeFocused();
        await page.keyboard.press("Enter");
        await expect(results(page).getByText("assetUpdate").first()).toBeVisible({
            timeout: 30_000,
        });
        expect(mock.starts[0].users).toEqual(["dave@example.com"]);
        // A row opens its details from the keyboard and Escape-free close returns to the table.
        await results(page).getByRole("radio").first().focus();
        await page.keyboard.press("Space");
        await expect(page.getByRole("heading", { name: "Record details" })).toBeVisible();
        await expect(page.getByRole("button", { name: "Close record details" })).toBeVisible();
    });
});

/** Opens the page with a record-limit warning on screen (a contains filter makes the mock set it). */
async function openWithLimitToast(page: Page) {
    const mock = await openPage(page, "ok", `${PAGE}?contains=abc`);
    await searchButton(page).click();
    const warning = toasts(page).getByText(/reached its record limit/);
    await expect(warning).toBeVisible({ timeout: 30_000 });
    return { mock, warning };
}

test.describe("Audit Log Search: the record-limit warning does not outlive its results (D14)", () => {
    test("a new search dismisses it, and a search without the limit raises none", async ({
        page,
    }) => {
        const { warning } = await openWithLimitToast(page);
        await page.getByRole("button", { name: "Clear filters" }).click();
        await searchButton(page).click();
        await expect(warning).toHaveCount(0);
        await expect(results(page).getByText("assetUpdate").first()).toBeVisible({
            timeout: 30_000,
        });
        await expect(toasts(page).getByText(/reached its record limit/)).toHaveCount(0);
    });

    test("a link with other filters clears the results and the warning", async ({ page }) => {
        const { warning } = await openWithLimitToast(page);
        await page.evaluate(() => {
            window.location.hash = "#/auth/audit-log-search/?user=mallory";
        });
        await expect(page.getByText("No results yet")).toBeVisible();
        await expect(warning).toHaveCount(0);
    });

    test("leaving the page takes the warning along, and it is not on the next page", async ({
        page,
    }) => {
        test.skip(HARNESS, "needs the real shell to navigate to another page");
        const { warning } = await openWithLimitToast(page);
        await sideNavigation(page).getByRole("link", { name: "Databases" }).first().click();
        await expect(page.getByRole("heading", { level: 1, name: "Audit Log Search" })).toHaveCount(
            0
        );
        await expect(warning).toHaveCount(0);
    });
});

test.describe("Audit Log Search: controls stay level and in place (D15, D16)", () => {
    for (const theme of ["light", "dark"] as const) {
        for (const width of [1280, 1440]) {
            test(`${theme} ${width}: level with the filter input with 0, 1 and several tokens; status does not move them`, async ({
                page,
            }) => {
                await page.addInitScript(
                    (value) => localStorage.setItem("vams-theme-preference", value),
                    theme
                );
                await page.setViewportSize({ width, height: 900 });
                const hashes = [
                    PAGE,
                    `${PAGE}?user=a%40example.com`,
                    `${PAGE}?user=a%40example.com&user=b%40example.com&outcome=denied&action=assetUpdate&entityType=asset&group=auditActions`,
                ];
                const mock = await openPage(page, "ok", hashes[0]);
                for (const hash of hashes) {
                    await page.evaluate((h) => {
                        window.location.hash = h;
                    }, hash.replace("/#", "#"));
                    await expect(searchButton(page)).toBeEnabled();
                    const input = await page
                        .getByRole("combobox", { name: "Filters" })
                        .boundingBox();
                    const search = await searchButton(page).boundingBox();
                    const picker = await page
                        .getByRole("button", { name: /Time range of the search/ })
                        .boundingBox();
                    if (!input || !search || !picker) throw new Error("layout boxes missing");
                    // D16: the controls are on the input row, not the bottom of the filter column.
                    expect(Math.abs(search.y - input.y)).toBeLessThanOrEqual(6);
                    expect(Math.abs(picker.y - input.y)).toBeLessThanOrEqual(6);
                    const filter = await page.getByTestId("audit-filter-column").boundingBox();
                    if (!filter) throw new Error("filter box missing");
                    expect(search.x).toBeGreaterThan(filter.x + filter.width - 1);
                }
                // D15: starting a search does not move or resize the controls.
                const controls = page.getByTestId("audit-search-controls-row");
                const before = await controls.boundingBox();
                mock.holdRunning = true;
                await searchButton(page).click();
                await expect(page.getByTestId("audit-progress")).toContainText(
                    "1200 records scanned so far"
                );
                const after = await controls.boundingBox();
                if (!before || !after) throw new Error("boxes missing");
                expect(Math.abs(after.x - before.x)).toBeLessThanOrEqual(1);
                expect(Math.abs(after.y - before.y)).toBeLessThanOrEqual(1);
                expect(Math.abs(after.width - before.width)).toBeLessThanOrEqual(1);
                const filter = await page.getByTestId("audit-filter-column").boundingBox();
                if (!filter) throw new Error("filter box missing");
                expect(after.x).toBeGreaterThanOrEqual(filter.x + filter.width - 1);
                const status = await page.getByTestId("audit-status-slot").boundingBox();
                if (!status) throw new Error("status box missing");
                expect(status.y).toBeGreaterThanOrEqual(after.y + after.height - 1);
                expect(status.width).toBeLessThanOrEqual(after.width + 1);
                await expectNoPageOverflowX(page, `Audit Log Search ${theme} ${width}`);
                mock.holdRunning = false;
                await page.getByRole("button", { name: "Stop", exact: true }).click();
            });
        }
    }
});

test.describe("Audit Log Search: wording of the stopped state and the filters", () => {
    test("a stopped search says it was stopped in the table, not that no record matches", async ({
        page,
    }) => {
        const mock = await openPage(page);
        mock.holdRunning = true;
        await searchButton(page).click();
        await expect(page.getByTestId("audit-progress")).toBeVisible();
        mock.holdRunning = false;
        await page.getByRole("button", { name: "Stop", exact: true }).click();
        await expect(page.getByText("The search was stopped")).toBeVisible();
        await expect(page.getByText(/No records match this search/)).toHaveCount(0);
        await expect(page.getByText("No records", { exact: true })).toHaveCount(0);
    });

    test("the status is a live region that exists before its text", async ({ page }) => {
        const mock = await openPage(page);
        const live = page.getByTestId("audit-status-live");
        await expect(live).toHaveAttribute("aria-live", "polite");
        await expect(live).toHaveText("");
        mock.holdRunning = true;
        await searchButton(page).click();
        await expect(live).toContainText("records scanned so far");
        mock.holdRunning = false;
        await page.getByRole("button", { name: "Stop", exact: true }).click();
    });

    test("the running-a-search popover says records appear at the end and Stop is there", async ({
        page,
    }) => {
        await openPage(page);
        await openInfo(page, "About running a search");
        await expect(page.getByText(/Records appear when the search finishes/)).toBeVisible();
        await expect(page.getByText(/Choose Stop to end it early/)).toBeVisible();
    });

    test("a Log group token from a link reads as the group's label", async ({ page }) => {
        await openPage(page, "ok", `${PAGE}?group=auditActions`);
        await expect(page.getByText("auditActions")).toHaveCount(0);
        await expect(page.getByText(/Log group\s*=\s*Actions/).first()).toBeVisible();
    });

    test("the Authentication note icon carries a visible name beside the filter icon", async ({
        page,
    }) => {
        await openPage(page, "ok", `${PAGE}?group=auditAuthentication`);
        const note = page.getByRole("button", { name: "About the Authentication log group" });
        await expect(note).toContainText("Authentication group");
        await expect(page.getByRole("button", { name: "About the filters" })).toBeVisible();
    });

    test("a field problem stays inline with Search disabled and raises no toast", async ({
        page,
    }) => {
        await openPage(page, "ok", `${PAGE}?contains=ab`);
        await expect(page.getByText(/A contains term has 3 to 64 characters/)).toBeVisible();
        await expect(searchButton(page)).toBeDisabled();
        await expect(toasts(page)).toHaveCount(0);
    });
});
