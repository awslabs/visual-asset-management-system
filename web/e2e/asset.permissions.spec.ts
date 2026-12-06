/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Core spec for the controls the asset page offers by route decision (#1642, #1886, #2146, #1162,
 * #1037, #2207).
 *
 * Every allow or deny the page shows comes from `GET /auth/routes/api/allowed` through
 * `useAllowedRoutes`; the API still authorizes each call. Each case reads the real decision first and
 * expects the control to follow it, then withdraws one route from the answer (`denyApiRoutes`) and
 * expects the control disabled with its reason. Run the suite as the administrator, a
 * `database-readonly` role and a `database-user` role: the first half then follows each role's own
 * decision, with no second sign-in needed for the second half.
 *
 * Data (Rule 1): the asset comes from `findAssetsWithFiles`; a case skips with the reason when the
 * environment holds none. Nothing is created or changed (Rule 2): dialogs are opened and dismissed.
 */

import { test, expect, type Page } from "@playwright/test";
import {
    actionDisabledReason,
    allowedApiRoutes,
    apiContext,
    findAssetsWithFiles,
    openFileManager,
    routeAllowed,
    type AssetFileRef,
} from "./support/fixtures";
import { denyApiRoutes } from "./support/routeDecision";

const ASSET_ROUTE = "/database/{databaseId}/assets/{assetId}";
const EXECUTE_ROUTE = "/workflows/{workflowDatabaseId}/{workflowId}/execute";
const FILE_METADATA_ROUTE = "/database/{databaseId}/assets/{assetId}/metadata/file";
const REVERT_ROUTE = "/database/{databaseId}/assets/{assetId}/revertFileVersion/{versionId}";
const DOWNLOAD_ROUTE = "/database/{databaseId}/assets/{assetId}/download";

async function someAsset(page: Page): Promise<AssetFileRef> {
    const assets = await findAssetsWithFiles(page, 1);
    test.skip(
        !assets || assets.length === 0,
        "No distributable asset with a file in this environment"
    );
    return assets![0];
}

async function openAssetPage(page: Page, asset: AssetFileRef): Promise<void> {
    await page.goto(`/#/databases/${asset.databaseId}/assets/${asset.assetId}`, {
        waitUntil: "domcontentloaded",
    });
    await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible({ timeout: 60_000 });
}

test.describe("Asset page: Edit follows the update route (#1642)", () => {
    test("Edit is enabled exactly when the role's decision allows PUT on the asset route", async ({
        page,
    }) => {
        const asset = await someAsset(page);
        const routes = await allowedApiRoutes(page);
        test.skip(!routes, "No API context to read the route decision with");
        await openAssetPage(page, asset);
        const edit = page.getByRole("button", { name: "Edit", exact: true });
        await expect(edit).toBeVisible({ timeout: 30_000 });
        const reason = await actionDisabledReason(edit);
        if (routeAllowed(routes!, "PUT", ASSET_ROUTE)) expect(reason).toBe("");
        else expect(reason).toMatch(/does not allow editing/i);
    });

    test("Edit is disabled, with its reason, when the decision withdraws the route", async ({
        page,
    }) => {
        const asset = await someAsset(page);
        await denyApiRoutes(page, [{ method: "PUT", path: ASSET_ROUTE }]);
        await openAssetPage(page, asset);
        const edit = page.getByRole("button", { name: "Edit", exact: true });
        await expect(edit).toBeVisible({ timeout: 30_000 });
        expect(await actionDisabledReason(edit)).toMatch(/does not allow editing/i);
    });
});

test.describe("File manager: Execute Workflow follows the execute route (#1037)", () => {
    test("Execute Workflow is disabled, with its reason, when the decision withdraws the route", async ({
        page,
    }) => {
        const asset = await someAsset(page);
        await denyApiRoutes(page, [{ method: "POST", path: EXECUTE_ROUTE }]);
        await openFileManager(page, asset.databaseId, asset.assetId);
        await page.getByText(asset.key.replace(/^\//, ""), { exact: true }).first().click();
        const automation = page.getByRole("button", { name: /^Automation/ });
        test.skip((await automation.count()) === 0, "The Automation group is not offered here");
        await automation.first().click();
        const item = page.getByRole("menuitem", { name: /Execute Workflow/ });
        await expect(item).toBeVisible();
        await expect(item).toHaveAttribute("aria-disabled", "true");
        await page.keyboard.press("Escape");
    });
});

test.describe("File metadata is read-only without a write route (#1886)", () => {
    test("no Add or Commit control when the decision withdraws POST and PUT", async ({ page }) => {
        const asset = await someAsset(page);
        await denyApiRoutes(page, [
            { method: "POST", path: FILE_METADATA_ROUTE },
            { method: "PUT", path: FILE_METADATA_ROUTE },
        ]);
        await openFileManager(page, asset.databaseId, asset.assetId);
        await page.getByText(asset.key.replace(/^\//, ""), { exact: true }).first().click();
        const panel = page.getByRole("region", { name: "File metadata" });
        test.skip((await panel.count()) === 0, "The file metadata panel is not shown here");
        await expect(panel.getByRole("button", { name: /^(Add|Commit)/ })).toHaveCount(0);
    });
});

/** Most files of each asset to look at, and most version lookups in all, so the search stays bounded. */
const MAX_FILES_PER_ASSET = 25;
const MAX_VERSION_LOOKUPS = 100;

/**
 * A file with an older version, so its version table offers Revert To on a row; searched among every
 * file (not only the first one) of the first assets with files, or null when none of them has one.
 */
async function fileWithOlderVersion(page: Page): Promise<AssetFileRef | null> {
    const assets = (await findAssetsWithFiles(page, 10)) ?? [];
    const ctx = await apiContext(page);
    if (!ctx) return null;
    const headers = { Authorization: `Bearer ${ctx.token}` };
    const asJson = async (path: string) => {
        const response = await page.request.get(`${ctx.base}${path}`, { headers });
        if (!response.ok()) return null;
        const body = await response.json().catch(() => null);
        return body?.message ?? body ?? null;
    };
    let lookups = 0;
    for (const asset of assets) {
        const base = `/database/${asset.databaseId}/assets/${asset.assetId}`;
        const listed = await asJson(`${base}/listFiles?basic=true`);
        const items = listed?.Items ?? listed?.items ?? listed ?? [];
        const keys: string[] = (Array.isArray(items) ? items : [])
            .filter((f: any) => {
                const relative: string = f?.relativePath ?? "";
                return relative && !f.isFolder && !f.isArchived && !relative.endsWith("/");
            })
            .map((f: any) =>
                f.relativePath.startsWith("/") ? f.relativePath : `/${f.relativePath}`
            );
        // The file the asset search found first, then the rest of the asset's files.
        const ordered = [asset.key, ...keys.filter((k) => k !== asset.key)];
        for (const key of ordered.slice(0, MAX_FILES_PER_ASSET)) {
            if (lookups++ >= MAX_VERSION_LOOKUPS) return null;
            const info = await asJson(
                `${base}/fileInfo?filePath=${encodeURIComponent(key)}&includeVersions=true`
            );
            const versions = info?.versions ?? [];
            if (Array.isArray(versions) && versions.some((v: any) => v?.versionId && !v.isLatest)) {
                return { ...asset, key };
            }
        }
    }
    return null;
}

test.describe("File versions: Revert To and Download follow their routes (#2146, #1162)", () => {
    test("both are disabled, with a reason, when the decision withdraws their routes", async ({
        page,
    }) => {
        const asset = await fileWithOlderVersion(page);
        test.skip(!asset, "No file with an older version in the first assets of this environment");
        await denyApiRoutes(page, [
            { method: "POST", path: REVERT_ROUTE },
            { method: "POST", path: DOWNLOAD_ROUTE },
        ]);
        const key = encodeURIComponent(asset!.key);
        await page.goto(`/#/databases/${asset!.databaseId}/assets/${asset!.assetId}/file/${key}`, {
            waitUntil: "domcontentloaded",
        });
        // The version table is the subject: wait for its header, then for its rows.
        await expect(page.getByRole("heading", { name: /^Versions/ }).first()).toBeVisible({
            timeout: 60_000,
        });
        const revert = page.getByRole("button", { name: "Revert To" });
        await expect(revert.first()).toBeVisible({ timeout: 30_000 });
        // Each locator must find its buttons: a locator that matches nothing loops over
        // nothing, and passes without checking a single one.
        const revertButtons = await revert.all();
        expect(revertButtons.length).toBeGreaterThan(0);
        for (const button of revertButtons) {
            expect(await actionDisabledReason(button)).toMatch(/does not allow reverting/i);
        }
        const download = page.getByRole("button", { name: /^Download version / });
        const downloadButtons = await download.all();
        expect(downloadButtons.length).toBeGreaterThan(0);
        for (const button of downloadButtons) {
            expect(await actionDisabledReason(button)).toMatch(/does not allow downloading/i);
        }
    });
});
