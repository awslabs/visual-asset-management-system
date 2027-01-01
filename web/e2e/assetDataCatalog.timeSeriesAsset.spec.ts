/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Time series view on an asset's Data Catalog tab, against real catalogued data. "All the data"
 * asks the table for its first and last time and plots that window from server-side buckets; the
 * caption, the text summary and the data table agree; the exports download; a zoom key asks for
 * finer buckets and Reset zoom returns from the cache with no query; a line switches off.
 *
 * The subject comes from the deployment (`support/dataCatalogFixtures.ts`); the spec creates no data,
 * makes no request mock (so it also runs through an ALB deployment's service worker), and skips with
 * the reason when no catalogued table can be plotted. `E2E_DATA_CATALOG_ASSET="<databaseId>/<assetId>"`
 * (optional) names the asset.
 */

import { expect, test } from "@playwright/test";
import {
    chooseRange,
    findPlottableTable,
    findTableWithoutTimeAxis,
    openTimeSeries,
    plotAndWait,
    waitForZoomedPlot,
} from "./support/dataCatalogFixtures";

test.describe("Data Catalog time series on real data (asset tab)", () => {
    test.setTimeout(300_000);

    test("All the data plots buckets; summary, caption and table agree; exports and zoom work", async ({
        page,
    }) => {
        const subject = await findPlottableTable(page);
        test.skip(
            !subject,
            "No catalogued asset with a time column and a numeric column was found"
        );
        await openTimeSeries(page, subject!);
        await chooseRange(page, "All the data");

        const queries: string[] = [];
        page.on("request", (r) => {
            if (r.method() === "POST" && /\/queries$/.test(r.url())) queries.push(r.url());
        });
        const outcome = await plotAndWait(page);
        test.skip(outcome === "empty", "The table holds no rows with a time");
        expect(
            outcome,
            await page
                .getByTestId("timeseries-query-error")
                .textContent()
                .catch(() => "")
        ).toBe("plotted");
        // The extent query, then the bucket query.
        expect(queries.length).toBeGreaterThanOrEqual(2);

        const caption = (await page.getByTestId("timeseries-caption").textContent()) ?? "";
        const buckets = Number(/Showing ([\d,]+) buckets/.exec(caption)?.[1].replace(/,/g, ""));
        expect(buckets).toBeGreaterThan(0);
        expect(buckets).toBeLessThanOrEqual(10_000);
        expect(caption).toContain("Times are UTC");
        const summary = (await page.getByTestId("timeseries-summary").textContent()) ?? "";
        expect(summary).toContain(`of ${buckets.toLocaleString("en-US")} buckets`);
        expect(summary).toMatch(/lowest .*, highest /);
        // The plot is labelled with the same summary for a screen reader.
        await expect(page.getByTestId("timeseries-view-plot").getByRole("img")).toHaveAttribute(
            "aria-label",
            summary
        );

        await page.getByLabel("Show the values as a table").check();
        const rows = page.getByTestId("timeseries-data-table").locator("tbody tr");
        expect(await rows.count()).toBeGreaterThan(0);
        expect(await rows.count()).toBeLessThanOrEqual(200);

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

        // A zoom key asks for finer buckets after the pause.
        const before = queries.length;
        await page.getByTestId("timeseries-view").focus();
        await page.keyboard.press("+");
        await expect.poll(() => queries.length, { timeout: 30_000 }).toBeGreaterThan(before);
        // The middle half of the range can fall in a gap between recordings: then the zoomed
        // window says so and keeps Reset zoom.
        await waitForZoomedPlot(page);
        // Reset zoom comes from the cache.
        const afterZoom = queries.length;
        await page.getByRole("button", { name: "Reset zoom" }).click();
        await page.waitForTimeout(1500);
        expect(queries.length).toBe(afterZoom);
        await expect(page.getByTestId("timeseries-caption")).toContainText(
            `Showing ${buckets.toLocaleString("en-US")} buckets`
        );

        // A line switches off and on with its legend button.
        const legend = page.getByRole("group", { name: "Lines" }).getByRole("button").first();
        await expect(legend).toHaveAttribute("aria-pressed", "true");
        await legend.click();
        await expect(legend).toHaveAttribute("aria-pressed", "false");
        await legend.click();
        await expect(legend).toHaveAttribute("aria-pressed", "true");
    });

    test("a table whose time column is text says so and sends no query", async ({ page }) => {
        const subject = await findTableWithoutTimeAxis(page);
        test.skip(!subject, "No catalogued table with numbers but no time axis column was found");
        const queries: string[] = [];
        page.on("request", (r) => {
            if (r.method() === "POST" && /\/queries$/.test(r.url())) queries.push(r.url());
        });
        await openTimeSeries(page, subject!);
        await expect(page.getByTestId("timeseries-no-time-column")).toBeVisible();
        await expect(page.getByRole("button", { name: "Plot" })).toBeDisabled();
        expect(queries).toHaveLength(0);
    });

    test("a recent range on old data says there are no buckets instead of failing", async ({
        page,
    }) => {
        const subject = await findPlottableTable(page);
        test.skip(
            !subject,
            "No catalogued asset with a time column and a numeric column was found"
        );
        await openTimeSeries(page, subject!);
        await chooseRange(page, "Last hour");
        const outcome = await plotAndWait(page);
        expect(["plotted", "empty"]).toContain(outcome);
    });
});
