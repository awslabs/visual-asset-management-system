/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { test, expect, Page } from "@playwright/test";
import {
    apiContext,
    collectPageErrors,
    expectNoPageOverflowX,
    openProfileMenu,
    VIEWPORTS,
} from "./support/fixtures";

/**
 * Jobs (the core job framework): the top-level Jobs page, the job detail page and the asset page's
 * Jobs tab. Read-only: it creates no job, so it passes on any deployment, including one where no
 * job kind is registered yet (the list then shows its empty state). A role whose web-route check
 * does not allow /jobs skips the page cases with that reason. Cancelling a job needs a running job
 * of a kind that can be cancelled, which depends on the deployment's kinds; that case skips when the
 * caller has no open job.
 */

async function openDeepLink(page: Page, hashRoute: string): Promise<void> {
    await page.goto("about:blank");
    await page.goto(`/#${hashRoute}`, { waitUntil: "domcontentloaded" });
    await page.waitForLoadState("networkidle").catch(() => undefined);
}

/** Opens the Jobs page; skips the test when this login's role may not see it. */
async function openJobsPage(page: Page): Promise<void> {
    await openDeepLink(page, "/jobs");
    const heading = page.getByRole("heading", { level: 1, name: "Jobs" });
    const noAccess = page.getByText("You do not have access to this page");
    await expect(heading.or(noAccess).first()).toBeVisible({ timeout: 45_000 });
    if (await noAccess.isVisible()) {
        test.skip(true, "This login's role does not allow the Jobs page");
    }
}

/** The first database and asset the caller can list, or null. */
async function firstAsset(page: Page): Promise<{ databaseId: string; assetId: string } | null> {
    const ctx = await apiContext(page);
    if (!ctx) return null;
    const headers = { Authorization: `Bearer ${ctx.token}` };
    const itemsOf = (body: any): any[] => {
        const b = body?.message ?? body ?? {};
        const items = b?.Items ?? b?.items ?? b;
        return Array.isArray(items) ? items : [];
    };
    const dbs = itemsOf(await (await page.request.get(`${ctx.base}/database`, { headers })).json());
    for (const db of dbs.slice(0, 8)) {
        if (!db?.databaseId) continue;
        const assets = itemsOf(
            await (
                await page.request.get(`${ctx.base}/database/${db.databaseId}/assets`, { headers })
            ).json()
        );
        const asset = assets.find((a) => a?.assetId && a.status !== "archived");
        if (asset) return { databaseId: db.databaseId, assetId: asset.assetId };
    }
    return null;
}

test.describe("Jobs", () => {
    test("the Jobs page renders its rows or its empty state, with the filters", async ({
        page,
    }) => {
        const errors = collectPageErrors(page);
        await openJobsPage(page);
        const rows = page.locator("table tbody tr");
        const empty = page.getByText("No jobs", { exact: true });
        await expect(rows.first().or(empty).first()).toBeVisible({ timeout: 45_000 });
        await expect(page.getByRole("button", { name: "Refresh jobs" })).toBeVisible();
        await expect(
            page
                .getByRole("searchbox", { name: "Search jobs" })
                .or(page.getByLabel("Search jobs"))
                .first()
        ).toBeVisible();
        await expect(page.getByRole("button", { name: /Filter jobs by status/ })).toBeVisible();
        // The shared view is per asset; the global page never offers it.
        await expect(page.getByText("Show all users")).toHaveCount(0);
        expect(errors).toEqual([]);
    });

    test("the profile menu links to the Jobs page and marks it as the current page", async ({
        page,
    }) => {
        await openJobsPage(page);
        await openProfileMenu(page);
        const current = page
            .getByRole("menuitem", { name: "Jobs, current page" })
            .filter({ visible: true });
        await expect(current).toBeVisible();
        await expect(current).toHaveAttribute("href", /#\/jobs/);
    });

    test("a job id that does not exist reads as not found", async ({ page }) => {
        await openJobsPage(page);
        await openDeepLink(page, "/jobs/00000000000000000000000000");
        await expect(page.getByText("Job not found")).toBeVisible({ timeout: 45_000 });
        await expect(page.getByText(/does not exist, has expired, or is not yours/)).toBeVisible();
    });

    test("the asset page has a Jobs tab that lists this asset's jobs", async ({ page }) => {
        await openJobsPage(page);
        const asset = await firstAsset(page);
        test.skip(!asset, "No asset the caller can list on this deployment");
        await openDeepLink(
            page,
            `/databases/${asset!.databaseId}/assets/${encodeURIComponent(asset!.assetId)}`
        );
        const tab = page.getByRole("tab", { name: "Jobs" });
        await expect(tab).toBeVisible({ timeout: 45_000 });
        await tab.click();
        const rows = page.locator("table tbody tr");
        const empty = page.getByText("No jobs", { exact: true });
        const denied = page.getByText("Jobs are not available");
        await expect(rows.first().or(empty).or(denied).first()).toBeVisible({ timeout: 45_000 });
        await expect(page).toHaveURL(/tab=jobs/);
    });

    test("a database's jobs page opens from its URL and lists database-level jobs", async ({
        page,
    }) => {
        await openJobsPage(page);
        const asset = await firstAsset(page);
        test.skip(!asset, "No database the caller can list on this deployment");
        await openDeepLink(page, `/databases/${encodeURIComponent(asset!.databaseId)}/jobs`);
        await expect(
            page.getByRole("heading", { level: 1, name: `Jobs: ${asset!.databaseId}` })
        ).toBeVisible({ timeout: 45_000 });
        const rows = page.locator("table tbody tr");
        const empty = page.getByText("No jobs", { exact: true });
        const denied = page.getByText("Jobs are not available");
        await expect(rows.first().or(empty).or(denied).first()).toBeVisible({ timeout: 45_000 });
    });

    test("the scope filter is offered on the Jobs page", async ({ page }) => {
        await openJobsPage(page);
        await expect(page.getByRole("button", { name: /Filter jobs by scope/ })).toBeVisible();
    });

    test("cancel asks for confirmation and keeping the job changes nothing", async ({ page }) => {
        await openJobsPage(page);
        const cancel = page.getByRole("button", { name: /^Cancel .* job / }).first();
        const present = await cancel
            .waitFor({ state: "visible", timeout: 10_000 })
            .then(() => true)
            .catch(() => false);
        test.skip(!present, "The caller has no open job that can be cancelled");
        await cancel.click();
        const dialog = page.getByRole("dialog");
        await expect(dialog.getByRole("button", { name: "Keep it" })).toBeVisible();
        await dialog.getByRole("button", { name: "Keep it" }).click();
        await expect(dialog).toHaveCount(0);
    });

    test("the Jobs page fits a phone screen without sideways scrolling", async ({ page }) => {
        await page.setViewportSize(VIEWPORTS.phone);
        await openJobsPage(page);
        await expectNoPageOverflowX(page, "Jobs page at 390 px");
    });
});
