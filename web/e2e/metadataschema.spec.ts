/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Metadata schemas page (`/#/metadataschema/<databaseId>`): create, edit and delete a schema through the
 * page, and prove the API enforces what the page saved.
 *
 * Every case works in its own scratch database (`support/scratchData.ts`), so it needs no seed data,
 * never touches a GLOBAL schema, and removes what it made. A role that may not create databases skips the
 * cases with that reason. Permission cases read the role's allowed routes from the API (the list the app
 * itself reads) and check that a route the role may not call is refused by the API when called directly.
 *
 * Users: the scratch data is created and removed as the suite's signed-in user (`E2E_USERNAME` /
 * `E2E_PASSWORD`, an admin). The limited-role case signs in a second user from
 * `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` (for example one with the shipped `basicReadOnly`
 * role) in its own browser context, checks the page as that user and that the API refuses its writes,
 * and skips with the reason without the variables. A scratch leftover fails the test.
 */

import type { Page } from "@playwright/test";
import {
    collectPageErrors,
    gotoFresh,
    NO_ACCESS_HEADING,
    pageAllowed,
    routeAllowed,
} from "./support/fixtures";
import {
    apiBaseOf,
    expect,
    expectOk,
    itemsOf,
    LIMITED_ROLE_SKIP,
    test,
    uniqueSuffix,
    watchFailedApiCalls,
} from "./support/scratchData";

const REQUIRED_FIELD = "e2e_required_field";

async function openSchemas(page: Page, databaseId: string): Promise<void> {
    await page.goto(`/#/metadataschema/${databaseId}`, { waitUntil: "domcontentloaded" });
    await expect(page.getByRole("heading", { name: "Metadata Schemas", level: 1 })).toBeVisible({
        timeout: 60_000,
    });
    await expect(page.getByText("Loading schemas...")).toHaveCount(0, { timeout: 30_000 });
}

async function listSchemas(api: any, databaseId: string): Promise<any[]> {
    const res = await api.get(`/metadataschema?databaseId=${databaseId}&maxItems=1000`);
    expect(res.status).toBeLessThan(400);
    return itemsOf(res.body);
}

test.describe("Metadata schemas page", () => {
    test("creates, edits and deletes a schema, and the API enforces the required field", async ({
        page,
        scratch,
    }) => {
        const errors = collectPageErrors(page);
        const name = `E2E schema ${uniqueSuffix()}`;
        const renamed = `${name} renamed`;
        const assetId = await scratch.createAsset(`e2e-asset-${uniqueSuffix()}`);
        await openSchemas(page, scratch.databaseId);

        // Create through the modal.
        await page.getByRole("button", { name: "Create Schema" }).first().click();
        const create = page.getByRole("dialog", { name: "Create Metadata Schema" });
        await expect(create).toBeVisible();
        await create.getByLabel("Schema Name").fill(name);
        await create.getByRole("button", { name: "Add Field" }).click();
        await create.getByLabel("Field Name").fill(REQUIRED_FIELD);
        // The Required checkbox is the only checkbox of the field besides the schema's Enabled one.
        await create
            .getByRole("checkbox", { name: /required/i })
            .first()
            .check();
        await create.getByRole("button", { name: "Create Schema" }).click();
        await expect(create).toBeHidden({ timeout: 30_000 });

        const row = page.getByRole("row", { name: new RegExp(name) });
        await expect(row).toBeVisible({ timeout: 30_000 });
        await expect(row).toContainText("Asset Metadata");
        await expect(row).toContainText("Enabled");

        // The API holds what the page saved.
        const saved = (await listSchemas(scratch.api, scratch.databaseId)).find(
            (s) => s.schemaName === name
        );
        expect(saved, "the created schema in the API listing").toBeTruthy();
        const fields = saved.fields?.fields ?? saved.fields;
        expect(fields.map((f: any) => f.metadataFieldKeyName)).toEqual([REQUIRED_FIELD]);
        expect(fields[0].required).toBe(true);
        scratch.onCleanup("schema", () =>
            scratch.api.del(
                `/database/${scratch.databaseId}/metadataSchema/${saved.metadataSchemaId}`
            )
        );

        // The API enforces it: a write without the required field is refused, one with it is stored.
        const withoutIt = await scratch.api.put(
            `/database/${scratch.databaseId}/assets/${assetId}/metadata`,
            {
                metadata: [
                    { metadataKey: "other", metadataValue: "x", metadataValueType: "string" },
                ],
                updateType: "update",
            }
        );
        expect(withoutIt.status, "metadata without the required field").toBe(400);
        const withIt = await scratch.api.put(
            `/database/${scratch.databaseId}/assets/${assetId}/metadata`,
            {
                metadata: [
                    {
                        metadataKey: REQUIRED_FIELD,
                        metadataValue: "v",
                        metadataValueType: "string",
                    },
                ],
                updateType: "update",
            }
        );
        expect(withIt.status, "metadata with the required field").toBeLessThan(300);

        // Edit: rename and disable.
        await row.getByRole("button", { name: "Edit" }).click();
        const edit = page.getByRole("dialog", { name: "Edit Metadata Schema" });
        await expect(edit).toBeVisible();
        await expect(edit.getByLabel("Schema Name")).toHaveValue(name);
        await edit.getByLabel("Schema Name").fill(renamed);
        await edit.getByRole("checkbox", { name: /schema is enabled/i }).uncheck();
        await edit.getByRole("button", { name: "Update Schema" }).click();
        await expect(edit).toBeHidden({ timeout: 30_000 });
        const renamedRow = page.getByRole("row", { name: new RegExp(renamed) });
        await expect(renamedRow).toBeVisible({ timeout: 30_000 });
        await expect(renamedRow).toContainText("Disabled");
        const after = (await listSchemas(scratch.api, scratch.databaseId)).find(
            (s) => s.metadataSchemaId === saved.metadataSchemaId
        );
        expect(after?.schemaName).toBe(renamed);
        expect(after?.enabled).toBe(false);

        // Delete needs the confirmation checkbox.
        await renamedRow.getByRole("button", { name: "Delete" }).click();
        const del = page.getByRole("dialog", { name: "Delete Metadata Schema" });
        await expect(del).toBeVisible();
        const confirm = del.getByRole("button", { name: "Delete Schema" });
        await expect(confirm).toBeDisabled();
        await del.getByRole("checkbox").check();
        await expect(confirm).toBeEnabled();
        await confirm.click();
        await expect(del).toBeHidden({ timeout: 30_000 });
        await expect(page.getByRole("row", { name: new RegExp(renamed) })).toHaveCount(0);
        expect(
            (await listSchemas(scratch.api, scratch.databaseId)).some(
                (s) => s.metadataSchemaId === saved.metadataSchemaId
            )
        ).toBe(false);
        expect(errors, errors.join(" | ")).toHaveLength(0);
    });

    test("a schema without a field is refused by the form and nothing is saved", async ({
        page,
        scratch,
    }) => {
        await openSchemas(page, scratch.databaseId);
        await page.getByRole("button", { name: "Create Schema" }).first().click();
        const create = page.getByRole("dialog", { name: "Create Metadata Schema" });
        await create.getByLabel("Schema Name").fill(`E2E empty ${uniqueSuffix()}`);
        await create.getByRole("button", { name: "Create Schema" }).click();
        await expect(create.getByText("At least one field is required")).toBeVisible();
        await expect(create).toBeVisible();
        await create.getByRole("button", { name: "Cancel" }).click();
        await expect(create).toBeHidden();
        expect(await listSchemas(scratch.api, scratch.databaseId)).toHaveLength(0);
    });

    test("a limited role sees the schemas, and the API refuses its create", async ({
        scratch,
        limited,
    }) => {
        test.skip(!limited, LIMITED_ROLE_SKIP);
        test.skip(
            routeAllowed(limited!.routes, "POST", "/metadataschema"),
            "The limited role may create schemas, so there is no denial to check"
        );
        const name = `E2E seen ${uniqueSuffix()}`;
        const seeded = await scratch.api.post("/metadataschema", {
            databaseId: scratch.databaseId,
            metadataSchemaEntityType: "assetMetadata",
            schemaName: name,
            fields: { fields: [{ metadataFieldKeyName: "k", metadataFieldValueType: "string" }] },
        });
        expectOk("seed schema", seeded);

        // The page follows the role's page access: it lists the schemas when the role may open it,
        // and otherwise shows the app's no-access panel instead of the page.
        const page = limited!.page;
        await gotoFresh(page, `/#/metadataschema/${scratch.databaseId}`);
        if (await pageAllowed(page, "Metadata Schemas")) {
            await expect(page.getByRole("row", { name: new RegExp(name) })).toBeVisible({
                timeout: 30_000,
            });
        } else {
            await expect(page.getByText(NO_ACCESS_HEADING, { exact: true })).toBeVisible();
            await expect(page.getByRole("button", { name: "Create Schema" })).toHaveCount(0);
        }

        // The API refuses the create, and nothing is stored.
        const res = await limited!.api.post("/metadataschema", {
            databaseId: scratch.databaseId,
            metadataSchemaEntityType: "assetMetadata",
            schemaName: `E2E denied ${uniqueSuffix()}`,
            fields: { fields: [{ metadataFieldKeyName: "k", metadataFieldValueType: "string" }] },
        });
        expect(res.status).toBe(403);
        const names = (await listSchemas(scratch.api, scratch.databaseId)).map((s) => s.schemaName);
        expect(names).toEqual([name]);
    });
});

test.describe("Metadata schemas page — no failed calls", () => {
    test("loading a database's schemas makes no failed API call", async ({ page, scratch }) => {
        const base = await apiBaseOf(page);
        test.skip(!base, "No API address for the signed-in user");
        const failed = watchFailedApiCalls(page, base!);
        await openSchemas(page, scratch.databaseId);
        await expect(page.getByText("No schemas")).toBeVisible();
        expect(failed, failed.join(" | ")).toHaveLength(0);
    });
});
