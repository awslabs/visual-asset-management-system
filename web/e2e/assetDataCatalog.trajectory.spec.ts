/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Trajectory section on an asset's Data Catalog tab, against real catalogued data: an odometry
 * or pose topic of a ROS 2 bag, found by `support/dataCatalogFixtures.ts` (`findPositionTable`).
 * The section asks which frame when the table holds several, reads the path with bucketed queries,
 * and says what it drew in text. The spec creates no data and mocks no request, and it skips with
 * the reason when the deployment has no catalogued position table. `E2E_DATA_CATALOG_ASSET`
 * ("<databaseId>/<assetId>") names the asset.
 *
 * Run: cd web && npx playwright test e2e/assetDataCatalog.trajectory.spec.ts
 * Data: an asset with the Data Catalog on and a ready catalog of a bag with a nav_msgs/Odometry or
 * PoseStamped topic, or a /tf topic (its derived `tf_transforms` table).
 */

import { expect, test } from "@playwright/test";
import { findPositionTable } from "./support/dataCatalogFixtures";
import { gotoFresh } from "./support/fixtures";

test.describe("Data Catalog trajectory on real data (asset tab)", () => {
    test.setTimeout(300_000);

    test("a recorded path loads in one frame, with a text summary and a keyboard switch", async ({
        page,
    }) => {
        const subject = await findPositionTable(page);
        test.skip(!subject, "No catalogued asset with a position table was found");
        await gotoFresh(
            page,
            `/#/databases/${encodeURIComponent(subject!.databaseId)}/assets/${encodeURIComponent(
                subject!.assetId
            )}?tab=assetDataCatalog`
        );
        const tables = page.getByRole("button", { name: "Tables", exact: true });
        await expect(tables).toBeVisible({ timeout: 60_000 });
        await tables.click();
        await page
            .getByRole("button", { name: new RegExp(`^${subject!.table}\\b`) })
            .first()
            .click();
        await page
            .getByTestId("data-catalog-view-tables")
            .getByRole("button", { name: "Query this table" })
            .first()
            .click();

        await page.getByTestId("trajectory-open").click();
        await page.getByTestId("trajectory-load").click();

        // A table that holds several frames (or a transforms table with several frame pairs) asks
        // which one first; the spec takes the first, the pair with the most rows.
        const frame = page.getByTestId("trajectory-frame");
        const pair = page.getByTestId("trajectory-fixed-frame");
        const done = page
            .getByTestId("trajectory-summary")
            .or(page.getByTestId("trajectory-error"))
            .or(frame)
            .or(pair);
        await expect(done).toBeVisible({ timeout: 240_000 });
        if ((await frame.isVisible()) || (await pair.isVisible())) {
            await page
                .getByTestId("trajectory-load-frame")
                .or(page.getByTestId("trajectory-load-pair"))
                .click();
            await expect(
                page.getByTestId("trajectory-summary").or(page.getByTestId("trajectory-error"))
            ).toBeVisible({ timeout: 240_000 });
        }
        const error = page.getByTestId("trajectory-error");
        if (await error.isVisible()) {
            test.skip(true, `The table has no drawable path: ${await error.textContent()}`);
        }

        const summary = (await page.getByTestId("trajectory-summary").textContent()) ?? "";
        const points = Number(/: ([\d,]+) points in /.exec(summary)?.[1].replace(/,/g, ""));
        expect(points).toBeGreaterThan(0);
        expect(points).toBeLessThanOrEqual(5000);
        expect(summary).toMatch(/ in (frame \S+|frame not recorded), /);

        // The switch is a labelled checkbox: keyboard operable.
        const draw = page.getByLabel("Draw the path in the 3D viewer");
        await draw.focus();
        await page.keyboard.press("Space");
        await expect(draw).not.toBeChecked();
        await page.keyboard.press("Space");
        await expect(draw).toBeChecked();

        await page.getByTestId("trajectory-remove").click();
        await expect(page.getByTestId("trajectory-summary")).toHaveCount(0);
    });
});
