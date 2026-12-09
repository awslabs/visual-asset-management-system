/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset and database capability controls (#2530). Capabilities are part of the core asset: the Create
 * Asset wizard, the Edit dialog and the asset detail pane show and set `assetCapabilities`, and the
 * database form sets the allowed and default lists. What the app offers comes from the API: the
 * registry in `/secure-config` (`assetCapabilities[].available`) and the database's own lists.
 *
 * The specs name no capability. They read the registry the deployment returns and use the first
 * available entry. A deployment that registers none (the normal state of a plain build) skips every
 * case with the reason; to exercise them on a test deployment, register a deploy-local entry through
 * `backend/backend/custom/customAssetCapabilities.py` (never committed; `coreAvailability: true`).
 *
 * Each case works in its own scratch database (`support/scratchData.ts`) and removes it afterwards.
 * The refusal case answers one API call with a 400 over a real record, so it proves what the dialog
 * shows for a refusal, not the API's own validation (the backend suites cover that). The role case
 * needs `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` and skips without them.
 */

import { collectPageErrors, gotoFresh } from "./support/fixtures";
import { expect, LIMITED_ROLE_SKIP, test, uniqueSuffix, type Api } from "./support/scratchData";

interface RegistryEntry {
    id: string;
    label: string;
    available: boolean;
}

const NO_CAPABILITY_SKIP =
    "This deployment registers no available asset capability (nothing to show); register a deploy-local entry to run these cases";

/** The first available capability the API reports, or null. */
async function firstAvailable(api: Api): Promise<RegistryEntry | null> {
    const res = await api.get("/secure-config");
    const body = res.body?.message ?? res.body ?? {};
    const entries: RegistryEntry[] = Array.isArray(body.assetCapabilities)
        ? body.assetCapabilities
        : [];
    return entries.find((e) => e.available) ?? null;
}

/** Lets the scratch database allow `id` (its own record, created by the fixture). */
async function allowOnDatabase(api: Api, databaseId: string, id: string, asDefault = false) {
    const res = await api.put(`/database/${databaseId}`, {
        allowedAssetCapabilities: [id],
        defaultAssetCapabilities: asDefault ? [id] : [],
    });
    test.skip(res.status >= 400, `The database would not allow ${id}: ${res.status}`);
}

async function assetCapabilities(api: Api, databaseId: string, assetId: string): Promise<string[]> {
    const res = await api.get(`/database/${databaseId}/assets/${assetId}`);
    expect(res.status).toBeLessThan(400);
    const body = res.body?.message ?? res.body ?? {};
    return Array.isArray(body.assetCapabilities) ? body.assetCapabilities : [];
}

async function openEdit(page: any, databaseId: string, assetId: string) {
    await gotoFresh(page, `/#/databases/${databaseId}/assets/${assetId}`);
    const edit = page.getByRole("button", { name: "Edit", exact: true });
    await expect(edit).toBeVisible({ timeout: 60_000 });
    await edit.click();
    await expect(page.getByRole("dialog")).toBeVisible();
}

const checkboxOf = (page: any, id: string) =>
    page.getByTestId(`capability-${id}`).getByRole("checkbox");

test.describe("Asset capabilities", () => {
    test("Edit adds and removes a capability", async ({ page, scratch }) => {
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        await allowOnDatabase(scratch.api, scratch.databaseId, cap!.id);
        const assetId = await scratch.createAsset(`e2e-cap-${uniqueSuffix()}`);
        const errors = collectPageErrors(page);

        await openEdit(page, scratch.databaseId, assetId);
        const box = checkboxOf(page, cap!.id);
        await expect(box).toBeVisible({ timeout: 30_000 });
        await expect(box).not.toBeChecked();
        await box.check({ force: true });
        await page.getByRole("button", { name: /^Update / }).click();
        await expect(page.getByRole("dialog")).toBeHidden({ timeout: 30_000 });
        await expect
            .poll(() => assetCapabilities(scratch.api, scratch.databaseId, assetId))
            .toContain(cap!.id);

        // The detail pane shows it read-only, by its label.
        await expect(page.getByTestId(`capability-readonly-${cap!.id}`)).toContainText(cap!.label);

        // Remove it: unticking asks first.
        await openEdit(page, scratch.databaseId, assetId);
        await expect(checkboxOf(page, cap!.id)).toBeChecked();
        await checkboxOf(page, cap!.id).uncheck({ force: true });
        await page.getByTestId("capability-remove-confirm").click();
        await page.getByRole("button", { name: /^Update / }).click();
        await expect(page.getByRole("dialog")).toBeHidden({ timeout: 30_000 });
        await expect
            .poll(() => assetCapabilities(scratch.api, scratch.databaseId, assetId))
            .not.toContain(cap!.id);
        expect(errors, errors.join(" | ")).toHaveLength(0);
    });

    test("a refused save shows the API's message inline and keeps the dialog open", async ({
        page,
        scratch,
    }) => {
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        await allowOnDatabase(scratch.api, scratch.databaseId, cap!.id);
        const assetId = await scratch.createAsset(`e2e-cap-${uniqueSuffix()}`);
        const message = `Capability ${cap!.id} is not available for this asset.`;
        await page.route(
            new RegExp(`/database/${scratch.databaseId}/assets/${assetId}$`),
            async (route: any) => {
                if (route.request().method() !== "PUT") return route.fallback();
                await route.fulfill({
                    status: 400,
                    contentType: "application/json",
                    body: JSON.stringify({ message, code: "CAPABILITY_NOT_AVAILABLE_FOR_ASSET" }),
                });
            }
        );
        await openEdit(page, scratch.databaseId, assetId);
        await checkboxOf(page, cap!.id).check({ force: true });
        await page.getByRole("button", { name: /^Update / }).click();
        await expect(page.getByText(message).first()).toBeVisible({ timeout: 30_000 });
        await expect(page.getByRole("dialog")).toBeVisible();
        expect(await assetCapabilities(scratch.api, scratch.databaseId, assetId)).not.toContain(
            cap!.id
        );
    });

    test("Create Asset shows the database's defaults and stores the chosen capability", async ({
        page,
        scratch,
    }) => {
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        await allowOnDatabase(scratch.api, scratch.databaseId, cap!.id, true);
        const name = `e2e-capup-${uniqueSuffix()}`;

        await gotoFresh(page, `/#/upload/${scratch.databaseId}`);
        await expect(
            page.getByRole("heading", { level: 1, name: /Create and Upload/ })
        ).toBeVisible({ timeout: 60_000 });
        await page.getByTestId("assetid-input").locator("input").fill(name);
        await page.getByTestId("asset-description-textarea").locator("textarea").fill("Playwright");
        // The control appears once the database's record is read, with its default preselected.
        const box = checkboxOf(page, cap!.id);
        await expect(box).toBeVisible({ timeout: 30_000 });
        await expect(box).toBeChecked();

        const next = page.getByRole("button", { name: "Next", exact: true });
        for (const marker of [
            page.getByRole("button", { name: "Add Row" }),
            page.getByText("Related Assets", { exact: true }),
        ]) {
            await expect(async () => {
                if (!(await marker.isVisible())) await next.click();
                await expect(marker).toBeVisible({ timeout: 5_000 });
            }).toPass({ timeout: 45_000 });
        }
        await expect(next).toBeEnabled({ timeout: 30_000 });
        await next.click();
        await page.getByTestId("upload-files-input").setInputFiles({
            name: "hello.txt",
            mimeType: "text/plain",
            buffer: Buffer.from("hello", "utf8"),
        });
        await expect(page.getByText(/Total Files to Upload: 1/)).toBeVisible();
        await next.click();
        await page.getByRole("button", { name: "Upload Object" }).click();
        await expect(page.getByText("Upload Complete")).toBeVisible({ timeout: 90_000 });
        await page.getByRole("button", { name: "View Asset" }).click();
        await expect(page).toHaveURL(new RegExp(`/databases/${scratch.databaseId}/assets/[^/]+$`), {
            timeout: 30_000,
        });
        const assetId = decodeURIComponent(
            new URL(page.url().replace("/#", "")).pathname.split("/").pop()!
        );
        expect(await assetCapabilities(scratch.api, scratch.databaseId, assetId)).toContain(
            cap!.id
        );
    });

    test("a limited role sees the stored capability but no control", async ({
        scratch,
        limited,
    }) => {
        test.skip(!limited, LIMITED_ROLE_SKIP);
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        await allowOnDatabase(scratch.api, scratch.databaseId, cap!.id);
        const assetId = await scratch.createAsset(`e2e-cap-${uniqueSuffix()}`);
        const put = await scratch.api.put(`/database/${scratch.databaseId}/assets/${assetId}`, {
            assetCapabilities: [cap!.id],
        });
        test.skip(put.status >= 400, `The capability could not be stored: ${put.status}`);

        const role = limited!.page;
        await gotoFresh(role, `/#/databases/${scratch.databaseId}/assets/${assetId}`);
        const heading = role.getByRole("heading", { level: 2 }).first();
        const readable = await heading.isVisible({ timeout: 30_000 }).catch(() => false);
        test.skip(!readable, "The limited role cannot read the scratch database");
        await expect(role.getByTestId(`capability-readonly-${cap!.id}`)).toContainText(cap!.label);
        await expect(role.getByRole("checkbox")).toHaveCount(0);
    });
});

test.describe("Database capability lists", () => {
    test("the create form offers the allowed and default lists", async ({ page, scratch }) => {
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        await gotoFresh(page, "/#/databases/");
        const create = page.getByRole("button", { name: /^Create / });
        await expect(create).toBeVisible({ timeout: 60_000 });
        test.skip(!(await create.isEnabled()), "This role may not create databases");
        await create.click();
        const dialog = page.getByRole("dialog");
        await expect(dialog).toBeVisible();
        await expect(dialog.getByTestId("database-allowed-capabilities")).toBeVisible();
        await expect(dialog.getByTestId("database-default-capabilities")).toBeVisible();
        await dialog.getByTestId("database-allowed-capabilities").click();
        await expect(page.getByRole("option", { name: new RegExp(cap!.label) })).toBeVisible();
        await page.keyboard.press("Escape");
        await page.keyboard.press("Escape");
    });

    test("the edit form saves the allowed list the API then reports", async ({ page, scratch }) => {
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        // Start from an empty allowed list so the form is the only thing that sets it.
        const reset = await scratch.api.put(`/database/${scratch.databaseId}`, {
            allowedAssetCapabilities: [],
            defaultAssetCapabilities: [],
        });
        test.skip(reset.status >= 400, `The scratch database could not be reset: ${reset.status}`);

        await gotoFresh(page, "/#/databases/");
        const row = page.getByRole("row", { name: new RegExp(scratch.databaseId) });
        const visible = await row.isVisible({ timeout: 30_000 }).catch(() => false);
        test.skip(!visible, "The scratch database is not on the first page of the list");
        await row.getByRole("radio").check({ force: true });
        await page.getByRole("button", { name: /^Edit / }).click();
        const dialog = page.getByRole("dialog");
        await expect(dialog.getByText(/does not remove it from existing assets/)).toBeVisible();
        await dialog.getByTestId("database-allowed-capabilities").click();
        await page.getByRole("option", { name: new RegExp(cap!.label) }).click();
        await page.keyboard.press("Escape");
        await dialog.getByRole("button", { name: /^Update / }).click();
        await expect(dialog).toBeHidden({ timeout: 30_000 });
        const read = await scratch.api.get(`/database/${scratch.databaseId}`);
        const body = read.body?.message ?? read.body ?? {};
        expect(body.allowedAssetCapabilities).toContain(cap!.id);
    });
});
