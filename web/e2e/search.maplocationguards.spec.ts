/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Core spec: the Search page's Map view still renders when a hit carries a location at a pole (latitude
 * 90 and -90) or a stored location with an out-of-range latitude.
 *
 * The search answer is route-mocked, so the spec needs no data on the deployment. It passes when the
 * map canvas is drawn, the page raises no uncaught error, and the valid hit is in view. Skips, with a
 * reason, when the deployment has no Map view (location services off). Non-mutating.
 */

import { test, expect } from "@playwright/test";
import { gotoSearch, searchQueryBox } from "./support/fixtures";
import { isInView, mapCamera } from "./support/mapFixtures";

const hit = (index: number, source: Record<string, unknown>) => ({
    _index: "file",
    _id: `e2e-locationguards#${index}`,
    _score: 1,
    _source: {
        str_rectype: "file",
        str_databaseid: "e2e-locationguards",
        str_assetid: `asset-${index}`,
        str_assetname: `Asset ${index}`,
        str_key: `/e2e-guard-${index}.laz`,
        str_fileext: "laz",
        num_filesize: 1024,
        ...source,
    },
});

test.describe("Search map location guards", () => {
    test("renders with locations at both poles and an out-of-range latitude", async ({ page }) => {
        const errors: string[] = [];
        page.on("pageerror", (error) => errors.push(error.message));

        const hits = [
            hit(0, { geo_MD_location: { type: "Point", coordinates: [10, 50] } }),
            hit(1, { geo_MD_location: { type: "Point", coordinates: [0, 90] } }),
            hit(2, { geo_MD_location: { type: "Point", coordinates: [0, -90] } }),
            hit(3, { MD_: { location: JSON.stringify({ latitude: 120, longitude: 10 }) } }),
            hit(4, {
                MD_: { location: JSON.stringify({ type: "Point", coordinates: [10, 200] }) },
            }),
        ];
        await page.route(/\/search$/, async (route) => {
            if (route.request().method() !== "POST") return route.fallback();
            await route.fulfill({
                status: 200,
                contentType: "application/json",
                body: JSON.stringify({
                    hits: { total: { value: hits.length, relation: "eq" }, hits },
                    aggregations: {},
                }),
            });
        });

        await gotoSearch(page);
        const files = page.getByRole("button", { name: "Files", exact: true });
        const map = page.getByRole("button", { name: "Map", exact: true });
        test.skip(
            (await files.count()) === 0 || (await map.count()) === 0,
            "No Map view on this deployment (location services are off)"
        );
        await files.click();
        await map.click();
        await searchQueryBox(page).fill("e2e");
        await page.getByRole("button", { name: "Search", exact: true }).last().click();

        await expect(page.locator("canvas.maplibregl-canvas").first()).toBeVisible({
            timeout: 60_000,
        });
        await expect
            .poll(async () => (await mapCamera(page)) !== null, { timeout: 30_000 })
            .toBe(true);
        // Let the framing ease finish, then the valid hit must be inside the viewport.
        await page.waitForTimeout(2500);
        const camera = (await mapCamera(page))!;
        expect(isInView(camera, 10, 50), `camera ${JSON.stringify(camera)}`).toBe(true);
        expect(errors, "uncaught page errors").toEqual([]);
    });
});
