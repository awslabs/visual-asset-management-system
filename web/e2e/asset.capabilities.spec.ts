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
 * Create Asset has three ways: use the database's defaults (the request omits `assetCapabilities`),
 * choose capabilities (an explicit list that starts empty) and none (`[]`). The create cases capture
 * the real `POST /assets` body, so each case fails when the web did not send what the way promises,
 * and read the asset back from the API.
 *
 * Each case works in its own scratch database (`support/scratchData.ts`) and removes it afterwards.
 * The refusal case answers one API call with a 400 (code `CAPABILITY_NOT_AVAILABLE_FOR_ASSET`) over a
 * real record, so it proves what the dialog shows for a refusal, not the API's own validation (the
 * backend suites cover that). The role case needs `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD`
 * and skips without them. The selectors of the database-edit case are audited against the real list
 * and form in `src/components/list/DatabaseList.e2eSelectors.test.tsx`.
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
    await expect(page.getByRole("dialog", { name: /^Update / })).toBeVisible();
}

/** The checkbox of one capability inside the capability control (never another checkbox on the page). */
const checkboxOf = (page: any, id: string) =>
    page
        .getByTestId("asset-capabilities-control")
        .getByTestId(`capability-${id}`)
        .getByRole("checkbox");

/**
 * Walks the Create Asset wizard. `chooseWay` runs on the first step once the capability choice shows;
 * the function returns the body the web sent to `POST /assets` and the new asset's id.
 */
async function createThroughWizard(
    page: any,
    databaseId: string,
    name: string,
    chooseWay: () => Promise<void>
): Promise<{ sent: any; assetId: string }> {
    let sent: any = null;
    page.on("request", (r: any) => {
        if (r.method() === "POST" && /\/assets$/.test(new URL(r.url()).pathname)) {
            try {
                sent = JSON.parse(r.postData() ?? "null");
            } catch {
                sent = null;
            }
        }
    });
    await gotoFresh(page, `/#/upload/${databaseId}`);
    await expect(page.getByRole("heading", { level: 1, name: /Create and Upload/ })).toBeVisible({
        timeout: 60_000,
    });
    await page.getByTestId("assetid-input").locator("input").fill(name);
    await page.getByTestId("asset-description-textarea").locator("textarea").fill("Playwright");
    // The choice appears once the database's record is read.
    await expect(page.getByTestId("asset-capabilities-choice")).toBeVisible({ timeout: 30_000 });
    await chooseWay();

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
    await expect(page).toHaveURL(new RegExp(`/databases/${databaseId}/assets/[^/]+$`), {
        timeout: 30_000,
    });
    const assetId = decodeURIComponent(
        new URL(page.url().replace("/#", "")).pathname.split("/").pop()!
    );
    // The web must have sent a create request; a spec that never saw one proves nothing.
    expect(sent, "the web sent no POST /assets body").not.toBeNull();
    return { sent, assetId };
}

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
        await expect(page.getByRole("dialog", { name: /^Update / })).toBeHidden({
            timeout: 30_000,
        });
        await expect
            .poll(() => assetCapabilities(scratch.api, scratch.databaseId, assetId))
            .toContain(cap!.id);

        // The asset heading shows it as a badge, by its label.
        await expect(page.getByTestId(`capability-readonly-${cap!.id}`)).toContainText(cap!.label);

        // Remove it: unticking asks first.
        await openEdit(page, scratch.databaseId, assetId);
        await expect(checkboxOf(page, cap!.id)).toBeChecked();
        // The box stays ticked until Remove is confirmed, so click it rather than uncheck().
        await checkboxOf(page, cap!.id).click({ force: true });
        await page.getByTestId("capability-remove-confirm").click();
        await page.getByRole("button", { name: /^Update / }).click();
        await expect(page.getByRole("dialog", { name: /^Update / })).toBeHidden({
            timeout: 30_000,
        });
        await expect
            .poll(() => assetCapabilities(scratch.api, scratch.databaseId, assetId))
            .not.toContain(cap!.id);
        expect(errors, errors.join(" | ")).toHaveLength(0);
    });

    test("an asset page view reads no database record until the Edit dialog opens", async ({
        page,
        scratch,
    }) => {
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        const assetId = await scratch.createAsset(`e2e-cap-${uniqueSuffix()}`);
        const reads: string[] = [];
        page.on("request", (r: any) => {
            const path = new URL(r.url()).pathname;
            if (r.method() === "GET" && path.endsWith(`/database/${scratch.databaseId}`)) {
                reads.push(path);
            }
        });
        await gotoFresh(page, `/#/databases/${scratch.databaseId}/assets/${assetId}`);
        await expect(page.getByRole("button", { name: "Edit", exact: true })).toBeVisible({
            timeout: 60_000,
        });
        await page.waitForLoadState("networkidle").catch(() => undefined);
        expect(reads, "GET /database/{id} before the dialog opened").toHaveLength(0);
        await page.getByRole("button", { name: "Edit", exact: true }).click();
        await expect.poll(() => reads.length, { timeout: 30_000 }).toBeGreaterThan(0);
    });

    test("a refused save shows the API's message at the control and keeps the dialog open", async ({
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
        // Once in the status area and once beside the control (attached by the error code).
        await expect(page.getByText(message)).toHaveCount(2, { timeout: 30_000 });
        await expect(page.getByRole("dialog", { name: /^Update / })).toBeVisible();
        expect(await assetCapabilities(scratch.api, scratch.databaseId, assetId)).not.toContain(
            cap!.id
        );
    });

    test("Create Asset, use database defaults: the request omits the field and the server applies the default", async ({
        page,
        scratch,
    }) => {
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        await allowOnDatabase(scratch.api, scratch.databaseId, cap!.id, true);
        const { sent, assetId } = await createThroughWizard(
            page,
            scratch.databaseId,
            `e2e-capdef-${uniqueSuffix()}`,
            async () => {
                await expect(page.getByRole("radio", { name: /^Use .* defaults/ })).toBeChecked();
                // The text names the database's defaults as information; nothing is ticked.
                await expect(page.getByTestId("asset-capabilities-choice")).toContainText(
                    cap!.label
                );
                await expect(page.getByTestId("asset-capabilities-control")).toHaveCount(0);
            }
        );
        expect(sent).not.toHaveProperty("assetCapabilities");
        expect(await assetCapabilities(scratch.api, scratch.databaseId, assetId)).toContain(
            cap!.id
        );
    });

    test("Create Asset, choose capabilities: the explicit list starts empty and is sent", async ({
        page,
        scratch,
    }) => {
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        await allowOnDatabase(scratch.api, scratch.databaseId, cap!.id, false);
        const { sent, assetId } = await createThroughWizard(
            page,
            scratch.databaseId,
            `e2e-capchoose-${uniqueSuffix()}`,
            async () => {
                await page.getByRole("radio", { name: /^Choose capabilities/ }).check();
                const box = checkboxOf(page, cap!.id);
                await expect(box).not.toBeChecked();
                await box.check({ force: true });
            }
        );
        expect(sent.assetCapabilities).toEqual([cap!.id]);
        expect(await assetCapabilities(scratch.api, scratch.databaseId, assetId)).toContain(
            cap!.id
        );
    });

    test("Create Asset, none: the request sends [] and the default is not applied", async ({
        page,
        scratch,
    }) => {
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        await allowOnDatabase(scratch.api, scratch.databaseId, cap!.id, true);
        const { sent, assetId } = await createThroughWizard(
            page,
            scratch.databaseId,
            `e2e-capnone-${uniqueSuffix()}`,
            async () => {
                await page.getByRole("radio", { name: /^None/ }).check();
            }
        );
        expect(sent.assetCapabilities).toEqual([]);
        expect(await assetCapabilities(scratch.api, scratch.databaseId, assetId)).toEqual([]);
    });

    test("a limited role sees the stored capability but no capability control", async ({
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
        // Web-first: wait for the heading (isVisible() does not wait), then decide.
        const heading = role.getByRole("heading", { level: 2 }).first();
        const readable = await expect(heading)
            .toBeVisible({ timeout: 30_000 })
            .then(() => true)
            .catch(() => false);
        test.skip(!readable, "The limited role cannot read the scratch database");
        await expect(role.getByTestId(`capability-readonly-${cap!.id}`)).toContainText(cap!.label);
        // Scoped to the capability control: other checkboxes (file tables) are not the subject. The
        // closed Update Asset modal renders no control, so none exists on the page; `:visible` keeps
        // the assertion about what the user sees.
        await expect(
            role.locator('[data-testid="asset-capabilities-control"]:visible')
        ).toHaveCount(0);
        await expect(role.getByTestId("asset-capabilities-control")).toHaveCount(0);
        await expect(role.getByTestId(`capability-${cap!.id}`)).toHaveCount(0);
        // The Edit dialog is offered to every role (it shows the API's refusal), so open it and
        // check that a control there changes nothing the API refuses: the stored list stays.
        const edit = role.getByRole("button", { name: "Edit", exact: true });
        if (await edit.isEnabled().catch(() => false)) {
            await edit.click();
            const box = role.getByTestId("asset-capabilities-control");
            const offered = await expect(box)
                .toBeVisible({ timeout: 10_000 })
                .then(() => true)
                .catch(() => false);
            if (offered) {
                await checkboxOf(role, cap!.id).click({ force: true });
                await role.getByTestId("capability-remove-confirm").click();
                await role.getByRole("button", { name: /^Update / }).click();
                await expect(role.getByRole("dialog", { name: /^Update / })).toBeVisible();
            }
        }
        expect(await assetCapabilities(scratch.api, scratch.databaseId, assetId)).toContain(
            cap!.id
        );
    });
});

test.describe("Database capability lists", () => {
    test("the create form offers the allowed and default lists", async ({ page, scratch }) => {
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        await gotoFresh(page, "/#/databases/");
        const create = page.getByRole("button", { name: /^Create / });
        await expect(create).toBeVisible({ timeout: 60_000 });
        // Route decisions load after the page: wait for the answer, then decide.
        const mayCreate = await expect(create)
            .toBeEnabled({ timeout: 30_000 })
            .then(() => true)
            .catch(() => false);
        test.skip(!mayCreate, "This role may not create databases");
        await create.click();
        const dialog = page.getByRole("dialog", { name: /^Create / });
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
        // Narrow the list to the scratch database so its row is on the page (as the
        // bucket-disconnected spec does), then select it: the list is a multi-select table.
        await page.getByRole("searchbox", { name: "Filter databases" }).fill(scratch.databaseId);
        const row = page.getByRole("row", { name: new RegExp(scratch.databaseId) });
        await expect(row).toBeVisible({ timeout: 30_000 });
        await row.getByRole("checkbox").check({ force: true });
        await page.getByRole("button", { name: "Edit", exact: true }).click();
        const dialog = page.getByRole("dialog", { name: /^Update / });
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
