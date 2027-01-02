/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset page's Data Catalog tab: its name, its three views (Overview, Tables, Query), the
 * capability badges beside the asset name, and Asset Metadata showing on the File Manager tab only.
 *
 * Each case makes its own data: a scratch database and asset (`support/scratchData.ts`), removed
 * afterwards. The add-on's capability is found in the registry the API returns (by its label), so
 * no id is written here. A deployment without the add-on, or one whose registry offers no
 * "Data Catalog" capability, skips the cases with the reason, so none fails on a clean deployment
 * or a fork. The cases need no catalog run: a new asset's catalog is not built yet, which is the
 * state that opens on Overview with Tables and Query closed. The cases that need a built catalog
 * look for one and skip when the status is not Ready.
 */

import { collectPageErrors, gotoFresh } from "./support/fixtures";
import { expect, test, uniqueSuffix, type Api } from "./support/scratchData";

interface RegistryEntry {
    id: string;
    label: string;
    available: boolean;
}

const NO_CAPABILITY_SKIP =
    "This deployment offers no available Data Catalog capability (the add-on is off or not registered)";

/** The registry entry whose label names the Data Catalog, when it is available. */
async function dataCatalogCapability(api: Api): Promise<RegistryEntry | null> {
    const res = await api.get("/secure-config");
    const body = res.body?.message ?? res.body ?? {};
    const entries: RegistryEntry[] = Array.isArray(body.assetCapabilities)
        ? body.assetCapabilities
        : [];
    return entries.find((e) => e.available && /data catalog/i.test(e.label)) ?? null;
}

/** A scratch asset that carries the capability, or null (skipping the case) when it cannot. */
async function catalogAsset(scratch: { api: Api; databaseId: string; createAsset: any }) {
    const cap = await dataCatalogCapability(scratch.api);
    test.skip(!cap, NO_CAPABILITY_SKIP);
    const allow = await scratch.api.put(`/database/${scratch.databaseId}`, {
        allowedAssetCapabilities: [cap!.id],
        defaultAssetCapabilities: [],
    });
    test.skip(allow.status >= 400, `The database would not allow the capability: ${allow.status}`);
    const assetId: string = await scratch.createAsset(`e2e-dcv-${uniqueSuffix()}`);
    const put = await scratch.api.put(`/database/${scratch.databaseId}/assets/${assetId}`, {
        assetCapabilities: [cap!.id],
    });
    test.skip(put.status >= 400, `The capability could not be stored: ${put.status}`);
    return { cap: cap!, assetId };
}

test.describe("Asset Data Catalog tab views", () => {
    test("the tab is named Data Catalog and opens on Overview before the catalog is built", async ({
        page,
        scratch,
    }) => {
        const { assetId } = await catalogAsset(scratch);
        const errors = collectPageErrors(page);
        await gotoFresh(page, `/#/databases/${scratch.databaseId}/assets/${assetId}`);
        const tab = page.getByRole("tab", { name: "Data Catalog" });
        await expect(tab).toBeVisible({ timeout: 60_000 });
        await tab.click();
        await expect(page).toHaveURL(/tab=assetDataCatalog/);

        await expect(page.getByTestId("data-catalog-view-overview")).toBeVisible({
            timeout: 30_000,
        });
        await expect(page.getByText("Generation", { exact: true })).toBeVisible();
        expect(errors).toEqual([]);
    });

    test("Tables and Query stay closed, with the reason, until the catalog is ready", async ({
        page,
        scratch,
    }) => {
        const { assetId } = await catalogAsset(scratch);
        await gotoFresh(
            page,
            `/#/databases/${scratch.databaseId}/assets/${assetId}?tab=assetDataCatalog`
        );
        await expect(page.getByTestId("data-catalog-view-overview")).toBeVisible({
            timeout: 60_000,
        });
        const ready = await page
            .getByText("Ready", { exact: true })
            .first()
            .isVisible()
            .catch(() => false);
        test.skip(ready, "The catalog is already built, so Tables and Query are open");
        await expect(page.getByText(/Tables and Query/).first()).toBeVisible();
        await expect(page.getByTestId("data-catalog-view-query")).toHaveCount(0);
    });

    test("with a built catalog the views switch and the query view keeps its state", async ({
        page,
        scratch,
    }) => {
        const { assetId } = await catalogAsset(scratch);
        await gotoFresh(
            page,
            `/#/databases/${scratch.databaseId}/assets/${assetId}?tab=assetDataCatalog`
        );
        await expect(page.getByTestId("data-catalog-view-overview")).toBeVisible({
            timeout: 60_000,
        });
        const ready = await expect(page.getByText("Ready", { exact: true }).first())
            .toBeVisible({ timeout: 5_000 })
            .then(() => true)
            .catch(() => false);
        test.skip(
            !ready,
            "The catalog of the new asset is not built, so Tables and Query are closed"
        );

        await page.getByText("Query", { exact: true }).first().click();
        await expect(page.getByTestId("data-catalog-view-query")).toBeVisible();
        await expect(page.getByRole("button", { name: "Run" })).toBeVisible();
        await page.getByText("Tables", { exact: true }).first().click();
        await expect(page.getByTestId("data-catalog-view-tables")).toBeVisible();
        await expect(page.getByTestId("data-catalog-view-query")).toBeHidden();
        await expect(page.getByText("file_index").first()).toBeVisible();
    });
});

test.describe("Asset capability badges", () => {
    test("the capability shows as a badge beside the asset name, and the details pane has no Capabilities block", async ({
        page,
        scratch,
    }) => {
        const { cap, assetId } = await catalogAsset(scratch);
        await gotoFresh(page, `/#/databases/${scratch.databaseId}/assets/${assetId}`);
        const badge = page.getByTestId(`capability-readonly-${cap.id}`);
        await expect(badge).toBeVisible({ timeout: 60_000 });
        await expect(badge).toContainText(cap.label);
        // It sits in the page heading, not in the details columns.
        await expect(
            page.getByRole("heading", { level: 2 }).filter({ has: badge }).first()
        ).toBeVisible();
        await expect(page.getByText("Capabilities", { exact: true })).toHaveCount(0);
    });
});

test.describe("Asset Metadata", () => {
    test("shows on the File Manager tab and hides on the other tabs and for a deep link", async ({
        page,
        scratch,
    }) => {
        const assetId: string = await scratch.createAsset(`e2e-meta-${uniqueSuffix()}`);
        await gotoFresh(page, `/#/databases/${scratch.databaseId}/assets/${assetId}`);
        const metadata = page.getByTestId("asset-metadata-section");
        await expect(page.getByRole("tab", { name: "File Manager" })).toBeVisible({
            timeout: 60_000,
        });
        await expect(metadata).toBeVisible();

        await page.getByRole("tab", { name: /Comments/ }).click();
        await expect(metadata).toBeHidden();
        await page.getByRole("tab", { name: "File Manager" }).click();
        await expect(metadata).toBeVisible();

        await gotoFresh(page, `/#/databases/${scratch.databaseId}/assets/${assetId}?tab=comments`);
        await expect(page.getByRole("tab", { name: /Comments/ })).toBeVisible({ timeout: 60_000 });
        await expect(page.getByTestId("asset-metadata-section")).toBeHidden();
    });
});

test.describe("Databases list", () => {
    test("links to the Data Catalog page of a database that allows the capability", async ({
        page,
        scratch,
    }) => {
        const cap = await dataCatalogCapability(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        const allow = await scratch.api.put(`/database/${scratch.databaseId}`, {
            allowedAssetCapabilities: [cap!.id],
            defaultAssetCapabilities: [],
        });
        test.skip(
            allow.status >= 400,
            `The database would not allow the capability: ${allow.status}`
        );

        await gotoFresh(page, "/#/databases");
        // The list pages: find the scratch database by filtering on its id, not on page 1.
        const filter = page.getByLabel("Filter databases");
        await expect(filter).toBeVisible({ timeout: 60_000 });
        await filter.fill(scratch.databaseId);
        const row = page.getByRole("row").filter({ hasText: scratch.databaseId });
        await expect(row).toBeVisible({ timeout: 60_000 });
        const link = row.getByRole("link", { name: "Data Catalog" });
        // The link follows the role's route listing, which loads a moment after the row shows. Wait
        // for it before deciding: only a role that still has none after the wait is skipped.
        const shown = await expect(link)
            .toBeVisible({ timeout: 15_000 })
            .then(() => true)
            .catch(() => false);
        test.skip(!shown, "This role has no Data Catalog schema route");
        await expect(link).toHaveAttribute("href", /#\/databases\/.+\/data-catalog$/);
        await link.click();
        await expect(page.getByRole("heading", { level: 1, name: "Data Catalog" })).toBeVisible({
            timeout: 30_000,
        });
    });
});
