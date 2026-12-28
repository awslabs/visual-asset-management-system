/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Saved views and deep links of the Time series view, on real catalogued data on an asset's Data
 * Catalog tab: a saved view stays in this browser after a reload and Delete removes it; a copied link
 * opens the same table with the same settings and runs nothing until Plot, which then plots the
 * link's window.
 *
 * The subject comes from the deployment (`support/dataCatalogFixtures.ts`): an asset whose catalog is
 * ready and holds a table with a time column and a numeric column. The spec creates no data and makes
 * no request mock, so it also runs through an ALB deployment's service worker, and it skips with the
 * reason when there is no such table. `E2E_DATA_CATALOG_ASSET="<databaseId>/<assetId>"` (optional)
 * names the asset.
 */

import { expect, test } from "@playwright/test";
import {
    chooseRange,
    findPlottableTable,
    openTimeSeries,
    plotAndWait,
} from "./support/dataCatalogFixtures";

test.describe("Data Catalog time series: saved views and links (asset tab, real data)", () => {
    test.setTimeout(300_000);

    test("a saved view survives a reload and Delete removes it", async ({ page }) => {
        const subject = await findPlottableTable(page);
        test.skip(
            !subject,
            "No catalogued asset with a time column and a numeric column was found"
        );
        await openTimeSeries(page, subject!);
        await chooseRange(page, "Last 7 days");
        const name = `e2e-view-${Date.now()}`;
        await page.getByLabel("Name of the view to save").fill(name);
        await page.getByRole("button", { name: "Save view" }).click();
        await expect(page.getByTestId("timeseries-share-message")).toContainText("Saved");

        await page.reload();
        await openTimeSeries(page, subject!);
        await page
            .getByRole("button", { name: /^Saved views/ })
            .first()
            .click();
        await page.getByRole("option", { name }).click();
        await expect(page.getByTestId("timeseries-share-message")).toContainText(
            `Loaded "${name}"`
        );
        await expect(page.getByRole("button", { name: /^Range/ }).first()).toContainText(
            "Last 7 days"
        );
        await page.getByRole("button", { name: `Delete "${name}"` }).click();
        await expect(page.getByTestId("timeseries-share-message")).toContainText("deleted");
    });

    test("a copied link reopens the view, runs nothing, and Plot uses the link's window", async ({
        page,
        context,
    }) => {
        const subject = await findPlottableTable(page);
        test.skip(
            !subject,
            "No catalogued asset with a time column and a numeric column was found"
        );
        await context
            .grantPermissions(["clipboard-read", "clipboard-write"])
            .catch(() => undefined);
        await openTimeSeries(page, subject!);
        await chooseRange(page, "All the data");
        const first = await plotAndWait(page);
        test.skip(first !== "plotted", "The table holds no rows with a time");
        const caption = await page.getByTestId("timeseries-caption").textContent();

        await page.getByRole("button", { name: "Copy link" }).click();
        await expect(page.getByTestId("timeseries-share-message")).toBeVisible();
        const field = page.getByLabel("Link to this view");
        const link = (await field.isVisible().catch(() => false))
            ? await field.inputValue()
            : await page.evaluate(() => navigator.clipboard.readText());
        expect(link).toContain("ts=");

        const queries: string[] = [];
        page.on("request", (r) => {
            if (r.method() === "POST" && /\/queries$/.test(r.url())) queries.push(r.url());
        });
        await page.goto(link);
        await page.reload();
        await expect(page.getByText(/opened from a link/)).toBeVisible({ timeout: 60_000 });
        expect(queries).toHaveLength(0);
        // The link's window is plotted directly: one bucket query, no extent query.
        expect(await plotAndWait(page)).toBe("plotted");
        expect(queries).toHaveLength(1);
        await expect(page.getByTestId("timeseries-caption")).toHaveText(caption ?? "");
    });
});
