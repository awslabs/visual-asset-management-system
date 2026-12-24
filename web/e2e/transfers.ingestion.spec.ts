/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset Ingestion through upload sessions (#2998, part of #1528): the page creates the asset, hands
 * its file to the transfer queue, resumes after a reload, and the asset page shows "Upload incomplete"
 * when the upload was cancelled or expired.
 *
 * Needs a deployment with upload sessions (the `UPLOADSESSIONS` switch); every case skips with that
 * reason without it. Each case makes its own asset in a scratch database that is removed afterwards.
 * Part PUTs are held with `page.route`. The expiry case answers the session list with an EXPIRED
 * session through `page.route`: it proves what the asset page shows for that API answer, not the
 * server's expiry clock (the backend suites cover that).
 */

import type { Page, Route } from "@playwright/test";
import { allowedApiRoutes, gotoFresh, readFeaturesEnabled, routeAllowed } from "./support/fixtures";
import { expect, itemsOf, test, uniqueSuffix } from "./support/scratchData";

const PART_PUT = /[?&]partNumber=\d+/;

test.beforeEach(async ({ page }) => {
    await gotoFresh(page, "/#/");
    const features = (await readFeaturesEnabled(page)) ?? [];
    test.skip(!features.includes("UPLOADSESSIONS"), "This deployment has no upload sessions");
});

async function holdPuts(page: Page) {
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => (release = resolve));
    const state = { held: 0 };
    await page.route(PART_PUT, async (route: Route) => {
        if (route.request().method() !== "PUT") return route.fallback();
        state.held += 1;
        await gate;
        await route.continue();
    });
    return { state, release };
}

/** Fills the Asset Ingestion page and submits it. */
async function ingest(
    page: Page,
    databaseId: string,
    assetName: string,
    file: { name: string; content: string }
): Promise<void> {
    await gotoFresh(page, "/#/assetIngestion");
    await page.locator('input[type="file"]').setInputFiles({
        name: file.name,
        mimeType: "application/octet-stream",
        buffer: Buffer.from(file.content, "utf8"),
    });
    await page
        .locator("textarea")
        .fill(JSON.stringify({ databaseId, assetName, description: "Playwright ingestion asset" }));
    await page.getByRole("button", { name: /^Upload Asset/ }).click();
    await expect(page.getByText("Asset created, upload queued")).toBeVisible({ timeout: 90_000 });
}

async function findAsset(api: any, databaseId: string, assetName: string): Promise<any> {
    const assets = itemsOf((await api.get(`/database/${databaseId}/assets`)).body);
    return assets.find((a: any) => a.assetName === assetName);
}

const panel = (page: Page) => page.getByTestId("transfer-panel");
const row = (page: Page, state?: string) =>
    panel(page).locator(
        `[data-testid="transfer-row"]${state ? `[data-transfer-state="${state}"]` : ""}`
    );
async function openPanel(page: Page): Promise<void> {
    if (!(await panel(page).isVisible())) {
        await page.getByRole("button", { name: /^Transfers/ }).click();
    }
    await expect(panel(page)).toBeVisible();
}

test.describe("Asset Ingestion with upload sessions", () => {
    test("creates the asset, queues the file, resumes after a reload and stores it", async ({
        page,
        scratch,
    }) => {
        const name = `e2e-ing-${uniqueSuffix()}`;
        const content = "ingest reload resume";
        const { state } = await holdPuts(page);
        await ingest(page, scratch.databaseId, name, { name: "ingest.bin", content });
        await expect.poll(() => state.held, { timeout: 90_000 }).toBeGreaterThan(0);
        // The asset exists while its file is still on the way.
        await expect.poll(() => findAsset(scratch.api, scratch.databaseId, name)).toBeTruthy();
        await page.waitForTimeout(3_000);
        await page.unroute(PART_PUT);
        await page.reload();
        await openPanel(page);
        await expect(row(page, "needsFiles")).toBeVisible({ timeout: 60_000 });
        await row(page, "needsFiles")
            .locator('input[type="file"]')
            .first()
            .setInputFiles({
                name: "ingest.bin",
                mimeType: "application/octet-stream",
                buffer: Buffer.from(content, "utf8"),
            });
        await expect(row(page, "succeeded")).toHaveCount(1, { timeout: 120_000 });
    });

    test("a cancelled upload leaves the asset marked Upload incomplete", async ({
        page,
        scratch,
    }) => {
        const name = `e2e-ing-${uniqueSuffix()}`;
        const { state } = await holdPuts(page);
        await ingest(page, scratch.databaseId, name, { name: "cancel.bin", content: "cancel me" });
        await expect.poll(() => state.held, { timeout: 90_000 }).toBeGreaterThan(0);
        await openPanel(page);
        // Cancel is an item of the row's "More actions" menu (a row shows at most two icon buttons).
        await row(page)
            .getByRole("button", { name: /^More actions for / })
            .click();
        await page.getByRole("menuitem", { name: "Cancel" }).click();
        await expect(row(page, "cancelled")).toBeVisible({ timeout: 60_000 });
        const asset = await findAsset(scratch.api, scratch.databaseId, name);
        await gotoFresh(
            page,
            `/#/databases/${encodeURIComponent(scratch.databaseId)}/assets/${encodeURIComponent(
                asset.assetId
            )}`
        );
        await expect(page.getByTestId("upload-incomplete-alert")).toContainText(
            "was cancelled before it finished",
            { timeout: 60_000 }
        );
    });

    test("an expired session is shown as Upload incomplete (API answer stubbed)", async ({
        page,
        scratch,
    }) => {
        const assetId = await scratch.createAsset(`e2e-ing-${uniqueSuffix()}`);
        await page.route(/\/uploads\/sessions(\?|$)/, async (route: Route) => {
            if (route.request().method() !== "GET") return route.fallback();
            await route.fulfill({
                status: 200,
                contentType: "application/json",
                body: JSON.stringify({
                    sessions: [{ uploadId: "stub", status: "EXPIRED", assetId }],
                }),
            });
        });
        await gotoFresh(
            page,
            `/#/databases/${encodeURIComponent(scratch.databaseId)}/assets/${encodeURIComponent(
                assetId
            )}`
        );
        await expect(page.getByTestId("upload-incomplete-alert")).toContainText("expired", {
            timeout: 60_000,
        });
    });

    test("a refused session create names the empty asset, then deletes it on request", async ({
        page,
        scratch,
    }) => {
        const name = `e2e-ing-${uniqueSuffix()}`;
        // The session create is refused (stubbed) after the asset was created for real.
        await page.route(/\/uploads\/sessions$/, async (route: Route) => {
            if (route.request().method() !== "POST") return route.fallback();
            await route.fulfill({
                status: 503,
                contentType: "application/json",
                body: JSON.stringify({ message: "Service unavailable" }),
            });
        });
        await gotoFresh(page, "/#/assetIngestion");
        await page.locator('input[type="file"]').setInputFiles({
            name: "orphan.bin",
            mimeType: "application/octet-stream",
            buffer: Buffer.from("orphan", "utf8"),
        });
        await page.locator("textarea").fill(
            JSON.stringify({
                databaseId: scratch.databaseId,
                assetName: name,
                description: "Playwright orphan asset",
            })
        );
        await page.getByRole("button", { name: /^Upload Asset/ }).click();
        const alert = page.getByTestId("orphan-asset-alert");
        // The create is bounded (3 attempts, about 10 seconds), so the notice comes quickly (W6-D2).
        await expect(alert).toContainText("It has no files", { timeout: 40_000 });
        await expect(alert.getByRole("link", { name })).toBeVisible();
        await expect(alert.getByRole("link", { name: "Upload files now" })).toBeVisible();
        // The delete shows only when the API's route listing allows it to this role. Read the same
        // listing, then wait for the page to act on it: the button appears after the listing loads,
        // so counting it right away would skip an admin's run (W6-D3).
        const remove = alert.getByRole("button", { name: /Delete empty/ });
        const routes = await allowedApiRoutes(page, { databaseId: scratch.databaseId });
        const mayDelete =
            !!routes &&
            routeAllowed(routes, "DELETE", "/database/{databaseId}/assets/{assetId}/deleteAsset");
        if (!mayDelete) {
            await expect(alert.getByRole("link", { name: "Upload files now" })).toBeVisible();
            await expect(remove).toHaveCount(0);
            test.skip(true, "This role may not delete the asset");
        }
        await expect(remove).toBeVisible({ timeout: 30_000 });
        await remove.click();
        await alert.getByRole("button", { name: "Confirm delete" }).click();
        await expect(page.getByText("Empty asset deleted")).toBeVisible({ timeout: 60_000 });
        await expect.poll(() => findAsset(scratch.api, scratch.databaseId, name)).toBeFalsy();
    });
});
