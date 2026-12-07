/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Disconnected-bucket states. A storage bucket removed from the deployment's configuration is reported by
 * the API as `bucketStatus: "disconnected"` on the database and its assets. A spec cannot disconnect a
 * bucket of a shared deployment, so these cases read a real scratch asset and database
 * (`support/scratchData.ts`) and change only that one field of the API's answer, as `support/*Mocks.ts`
 * do for other pages. They prove what the page shows and withholds for that state. They do not prove the
 * API's own 409 answers for a disconnected bucket; the backend suites cover those.
 *
 * Asserted: the asset page warns, offers no Delete, states the reason where the files would be and asks for
 * no file listing; the database list marks the bucket Disconnected. The same asset and database, not
 * changed, show none of it.
 */

import { collectPageErrors } from "./support/fixtures";
import { expect, test, uniqueSuffix } from "./support/scratchData";

const REASON = /not connected to this deployment/i;

/** Marks the asset (GET .../assets/<id>) as sitting on a disconnected bucket. */
async function disconnectAsset(page: any, databaseId: string, assetId: string): Promise<void> {
    await page.route(
        new RegExp(`/database/${databaseId}/assets/${assetId}(\\?.*)?$`),
        async (route: any) => {
            if (route.request().method() !== "GET") return route.fallback();
            const response = await route.fetch();
            const body = await response.json();
            const target = body?.message && typeof body.message === "object" ? body.message : body;
            target.bucketStatus = "disconnected";
            await route.fulfill({ response, json: body });
        }
    );
}

test.describe("Asset on a disconnected bucket", () => {
    test("warns, withholds delete and file listing, and says why", async ({ page, scratch }) => {
        const errors = collectPageErrors(page);
        const id = await scratch.createAsset(`e2e-bucket-${uniqueSuffix()}`, {
            files: [{ key: "file.txt", content: "x" }],
        });
        await disconnectAsset(page, scratch.databaseId, id);
        const listings: string[] = [];
        page.on("request", (r) => {
            if (/\/listFiles(\?|$)/.test(r.url())) listings.push(r.url());
        });

        await page.goto(`/#/databases/${scratch.databaseId}/assets/${id}`, {
            waitUntil: "domcontentloaded",
        });
        const alert = page.getByTestId("bucket-disconnected-alert");
        await expect(alert).toBeVisible({ timeout: 60_000 });
        await expect(alert).toContainText("Storage bucket disconnected");
        await expect(alert).toContainText(REASON);
        await expect(
            page.getByRole("button", { name: "Delete", exact: true }).first()
        ).toBeDisabled();

        // The Files panel states the reason in the place of the tree, and no listing is requested.
        await page
            .getByRole("tab", { name: /file manager/i })
            .first()
            .click();
        await expect(page.getByText(REASON).last()).toBeVisible();
        await expect(page.getByText(/Hold Ctrl or Shift to select/i)).toHaveCount(0);
        expect(listings, "listFiles for a disconnected bucket").toHaveLength(0);
        expect(errors, errors.join(" | ")).toHaveLength(0);
    });

    test("the same asset, unchanged, shows no warning and lists its files", async ({
        page,
        scratch,
    }) => {
        const id = await scratch.createAsset(`e2e-bucket-${uniqueSuffix()}`, {
            files: [{ key: "file.txt", content: "x" }],
        });
        await page.goto(`/#/databases/${scratch.databaseId}/assets/${id}`, {
            waitUntil: "domcontentloaded",
        });
        await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible({
            timeout: 60_000,
        });
        await page
            .getByRole("tab", { name: /file manager/i })
            .first()
            .click();
        await expect(page.getByText(/Hold Ctrl or Shift to select/i)).toBeVisible({
            timeout: 60_000,
        });
        await expect(page.getByTestId("bucket-disconnected-alert")).toHaveCount(0);
        await expect(page.getByText(REASON)).toHaveCount(0);
    });
});

test.describe("Database list on a disconnected bucket", () => {
    test("marks the bucket Disconnected only for the database the API reports", async ({
        page,
        scratch,
    }) => {
        await page.route(/\/database(\?.*)?$/, async (route: any) => {
            if (route.request().method() !== "GET") return route.fallback();
            const response = await route.fetch();
            const body = await response.json();
            const holder = body?.message && typeof body.message === "object" ? body.message : body;
            const items = holder?.Items ?? holder?.items;
            for (const item of items ?? []) {
                if (item.databaseId === scratch.databaseId) item.bucketStatus = "disconnected";
            }
            await route.fulfill({ response, json: body });
        });
        await page.goto("/#/databases/", { waitUntil: "domcontentloaded" });
        await expect(page.getByRole("button", { name: /^Create / })).toBeVisible({
            timeout: 60_000,
        });
        // Narrow the list to the scratch database so its row is on the page.
        await page
            .getByPlaceholder(/find|filter|search/i)
            .first()
            .fill(scratch.databaseId);
        const row = page.getByRole("row", { name: new RegExp(scratch.databaseId) });
        await expect(row).toBeVisible({ timeout: 30_000 });
        await expect(row.getByText("Disconnected")).toBeVisible();
        // No other row carries the marker.
        await expect(page.getByText("Disconnected")).toHaveCount(1);
    });
});
