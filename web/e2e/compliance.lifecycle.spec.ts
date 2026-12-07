/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { test, expect, type Page } from "@playwright/test";
import {
    allowedApiRoutes,
    chooseSelectOption,
    escapeRegExp,
    gotoFresh,
    routeAllowed,
    signInAs,
    watchConsoleErrors,
} from "./support/fixtures";
import {
    adminPage,
    apiCaller,
    complianceStateOf,
    createScratch,
    openAssetComplianceTab,
    quarantineByNameBody,
    removeScratch,
    rowWith,
    scratchName,
    unwrap,
    watchComplianceApi,
    type ApiCaller,
    type Scratch,
} from "./support/complianceFixtures";

/**
 * Compliance lifecycle, end to end through the UI, on data this spec creates and removes itself:
 *
 *  1. A scratch database and one zero-byte-file asset are made through the API.
 *  2. A schema whose single rule quarantines any asset whose name does not match is created in the
 *     Compliance Schemas editor, then edited (its version increments).
 *  3. The schema is bound to the database from the database's Compliance overview, with the
 *     confirmation dialogs (cancel changes nothing, confirm binds).
 *  4. "Evaluate Now" on the asset's Compliance tab quarantines it: badge, status, evaluation history
 *     row and the history dialog from the overview all agree.
 *  5. The Quarantine page lists the asset; an exception is granted and revoked from the asset tab;
 *     the asset is released from the Quarantine page.
 *  6. The Audit Log page and the audit API hold the events of those actions.
 *  7. The binding is removed (confirmation first).
 *  8. A permission-limited role (E2E_SECOND_USERNAME / E2E_SECOND_PASSWORD, skipped without them)
 *     gets no write controls where the API refuses the route, and the API still refuses the call.
 *
 * A role that may not create databases, assets or schemas skips the whole file with that reason.
 * Everything made here is deleted in `afterAll` whatever the cases did.
 */

test.describe.configure({ mode: "serial" });

const state: {
    scratch?: Scratch;
    skip?: string;
    cleaned?: string[];
} = {};

const schemaName = scratchName("schema");
const databaseName = scratchName("db");
const assetIdName = scratchName("asset");

let admin: Page;
let api: ApiCaller;

test.beforeAll(async ({ browser }) => {
    admin = await adminPage(browser);
    await admin.goto("/", { waitUntil: "domcontentloaded" });
    const caller = await apiCaller(admin);
    if (!caller) {
        state.skip = "No API context for the signed-in user";
        return;
    }
    api = caller;
    const routes = await allowedApiRoutes(admin);
    if (
        !routes ||
        !routeAllowed(routes, "POST", "/compliance/schemas") ||
        !routeAllowed(routes, "PUT", "/compliance/bind/{databaseId}")
    ) {
        state.skip = "This role may not create or bind compliance schemas";
        return;
    }
    const made = await createScratch(api, {
        database: databaseName,
        asset: assetIdName,
        schema: schemaName,
    });
    if ("skip" in made) state.skip = made.skip;
    else state.scratch = made.scratch;
});

test.afterAll(async () => {
    if (state.scratch && api) {
        state.cleaned = await removeScratch(api, state.scratch);
        // A leftover is reported, not hidden: a scratch record the next run would trip over.
        expect(state.cleaned, `cleanup left: ${state.cleaned.join(" | ")}`).toEqual([]);
    }
    await admin?.context().close();
});

test.beforeEach(() => {
    test.skip(!!state.skip, state.skip);
});

/** Types a JSON document into the Monaco editor of the schema dialog, replacing its content. */
async function setSchemaBody(page: Page, body: Record<string, any>): Promise<void> {
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("tab", { name: "JSON Editor" }).click();
    const editor = dialog.locator(".monaco-editor").first();
    await expect(editor).toBeVisible({ timeout: 60_000 });
    await editor.click();
    await page.keyboard.press("ControlOrMeta+A");
    await page.keyboard.insertText(JSON.stringify(body, null, 2));
}

test("creates a schema in the editor and lists it", async () => {
    const page = admin;
    const failures = watchComplianceApi(page);
    await gotoFresh(page, "/#/compliance/schemas/");
    await expect(page.getByRole("heading", { name: "Compliance Schemas" })).toBeVisible({
        timeout: 60_000,
    });

    await page.getByRole("button", { name: "Create Schema" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("Create Schema").first()).toBeVisible();
    await dialog.getByPlaceholder("e.g., engineering-asset-standard").fill(schemaName);
    await dialog
        .getByPlaceholder("Brief description of what this schema enforces")
        .fill("Compliance e2e schema");
    // The template starts the body; the e2e rule replaces it so the outcome is known.
    await chooseSelectOption(
        page,
        dialog.getByRole("button", { name: /Engineering|Blank rule set/ }).first(),
        /Blank rule set/,
        "the template select"
    );
    await setSchemaBody(page, quarantineByNameBody());
    await dialog.getByRole("button", { name: "Create", exact: true }).click();

    await expect(dialog).toBeHidden({ timeout: 30_000 });
    await expect(page.getByText(`Schema "${schemaName}" created`)).toBeVisible();
    await page.getByPlaceholder("Find schemas").first().fill(schemaName);
    const row = rowWith(page, schemaName);
    await expect(row).toHaveCount(1);
    await expect(row).toContainText("vams-rules-v1");
    expect(failures, failures.join(" | ")).toEqual([]);

    // The API holds the same record, at version 1.
    const stored = await api.get(`/compliance/schemas/${schemaName}`);
    expect(stored.status).toBe(200);
    expect(unwrap(stored.body).version).toBe(1);
});

test("the create dialog refuses a duplicate name and a body that is not JSON", async () => {
    const page = admin;
    await gotoFresh(page, "/#/compliance/schemas/");
    await page.getByRole("button", { name: "Create Schema" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByPlaceholder("e.g., engineering-asset-standard").fill(schemaName);
    await dialog.getByRole("button", { name: "Create", exact: true }).click();
    // A name that exists is refused by the API; the dialog stays open and says so.
    await expect(dialog.getByRole("alert")).toBeVisible({ timeout: 30_000 });
    await expect(dialog).toBeVisible();

    await setSchemaBody(page, quarantineByNameBody());
    await page.keyboard.insertText("{ not json");
    await dialog.getByRole("button", { name: "Create", exact: true }).click();
    await expect(dialog.getByRole("alert")).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toBeHidden();
});

test("edits the schema: the new description is saved as version 2", async () => {
    const page = admin;
    await gotoFresh(page, "/#/compliance/schemas/");
    await page.getByPlaceholder("Find schemas").first().fill(schemaName);
    await page.getByRole("button", { name: `Edit ${schemaName}` }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("Edit Schema")).toBeVisible();
    // The name cannot change once the schema exists.
    await expect(dialog.getByPlaceholder("e.g., engineering-asset-standard")).toBeDisabled();
    await dialog
        .getByPlaceholder("Brief description of what this schema enforces")
        .fill("Compliance e2e schema, edited");
    await dialog.getByRole("button", { name: "Update", exact: true }).click();
    await expect(dialog).toBeHidden({ timeout: 30_000 });
    await expect(page.getByText(`Schema "${schemaName}" updated`)).toBeVisible();

    const stored = unwrap((await api.get(`/compliance/schemas/${schemaName}`)).body);
    expect(stored.version).toBe(2);
    expect(stored.description).toBe("Compliance e2e schema, edited");
});

test("binds the schema to the database through the confirmation dialogs", async () => {
    const page = admin;
    const scratch = state.scratch!;
    const failures = watchComplianceApi(page);
    await gotoFresh(page, `/#/databases/${scratch.databaseId}/compliance`);
    await expect(page.getByText("No compliance schema bound")).toBeVisible({ timeout: 60_000 });

    const bound = page.getByTestId("database-compliance-bound-schema");
    await chooseSelectOption(
        page,
        bound.getByRole("button"),
        new RegExp(`^${escapeRegExp(schemaName)}`),
        "the bound-schema select"
    );
    const bind = page.getByRole("button", { name: "Bind", exact: true });
    await expect(bind).toBeEnabled();

    // Cancel changes nothing.
    await bind.click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("Bind a compliance schema")).toBeVisible();
    await expect(dialog).toContainText(
        new RegExp(`Bind ${escapeRegExp(schemaName)} to the .* ${escapeRegExp(scratch.databaseId)}`)
    );
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toBeHidden();
    expect((await api.get(`/compliance/bind/${scratch.databaseId}`)).status).toBeLessThan(500);
    await expect(page.getByText("No compliance schema bound")).toBeVisible();

    // Confirm binds.
    await bind.click();
    await dialog.getByRole("button", { name: "Bind schema" }).click();
    await expect(dialog).toBeHidden({ timeout: 30_000 });
    await expect(page.getByText(`Schema: ${schemaName}`)).toBeVisible({ timeout: 60_000 });
    const bindings = unwrap((await api.get(`/compliance/bind/${scratch.databaseId}`)).body);
    expect(JSON.stringify(bindings)).toContain(schemaName);
    // The same schema cannot be bound again from the page: Bind is disabled for the bound one.
    await expect(page.getByRole("button", { name: "Change", exact: true })).toBeDisabled();
    expect(failures, failures.join(" | ")).toEqual([]);
});

test("Evaluate Now quarantines the asset and the badge, status and history agree", async () => {
    const page = admin;
    const scratch = state.scratch!;
    const consoleErrors = watchConsoleErrors(page);
    await openAssetComplianceTab(page, scratch.databaseId, scratch.assetId);

    await page.getByRole("button", { name: "Evaluate Now" }).click();
    await expect
        .poll(() => complianceStateOf(api, scratch.databaseId, scratch.assetId), {
            timeout: 120_000,
            intervals: [1000, 2000, 5000],
        })
        .toBe("quarantined");

    // The status block and the asset header badge both read Quarantined.
    const status = page.getByTestId("compliance-status-fields");
    await expect(status).toContainText("Quarantined", { timeout: 30_000 });
    await expect(status).toContainText(schemaName);
    await expect(page.getByText("Quarantined", { exact: true }).first()).toBeVisible();

    // The history table holds a row for this schema and its result.
    const history = rowWith(page, schemaName);
    await expect(history.first()).toBeVisible();
    await expect(history.first()).toContainText(/Quarantin|Non-Compliant/i);
    await expect(page.getByRole("heading", { name: /Evaluation History/ })).toContainText(/\(\d+/);
    expect(consoleErrors, consoleErrors.join("\n")).toEqual([]);
});

test("the database overview counts the quarantined asset and opens its evaluation history", async () => {
    const page = admin;
    const scratch = state.scratch!;
    await gotoFresh(page, `/#/databases/${scratch.databaseId}/compliance`);
    await expect(page.getByText(`Schema: ${schemaName}`)).toBeVisible({ timeout: 60_000 });

    const assetRow = rowWith(page, scratch.assetName);
    await expect(assetRow).toHaveCount(1, { timeout: 60_000 });
    await expect(assetRow).toContainText("Quarantined");
    await expect(assetRow).toContainText(schemaName);

    await assetRow.getByRole("button", { name: /Evaluation history of/ }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText(/^Evaluation history: /)).toBeVisible();
    await expect(dialog).toContainText(schemaName);
    await expect(dialog.getByRole("columnheader", { name: "Rule results" })).toBeVisible();
    // The failed rule is named in the rule results.
    await expect(dialog).toContainText("asset-name-pattern");
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
});

test("the Quarantine page lists the asset", async () => {
    const page = admin;
    const scratch = state.scratch!;
    await gotoFresh(page, "/#/compliance/quarantine/");
    await expect(page.getByRole("heading", { name: /^Quarantined / })).toBeVisible({
        timeout: 60_000,
    });
    await page.getByPlaceholder(/^Search .* name or ID$/).fill(scratch.assetId);
    const row = rowWith(page, scratch.assetId);
    await expect(row).toHaveCount(1, { timeout: 60_000 });
    await expect(row).toContainText(scratch.databaseId);
    await expect(row).toContainText(schemaName);
    await expect(row.getByRole("button", { name: /^Release / })).toBeVisible();
    await expect(row.getByRole("button", { name: /^Exception for / })).toBeVisible();
});

test("grants an exception, then revokes it, from the asset's Compliance tab", async () => {
    const page = admin;
    const scratch = state.scratch!;
    await openAssetComplianceTab(page, scratch.databaseId, scratch.assetId);

    await page.getByRole("button", { name: "Grant Exception" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("Grant compliance exception")).toBeVisible();
    // A reason is required.
    await dialog.getByRole("button", { name: "Grant exception" }).click();
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText(/required|reason/i);
    await dialog.getByRole("textbox", { name: "Reason for exception" }).fill("e2e exception");
    await dialog.getByRole("button", { name: "Grant exception" }).click();
    await expect(dialog).toBeHidden({ timeout: 30_000 });

    await expect
        .poll(() => complianceStateOf(api, scratch.databaseId, scratch.assetId), {
            timeout: 60_000,
        })
        .toBe("exception");
    await expect(page.getByText("Exception", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("e2e exception")).toBeVisible();

    await page.getByRole("button", { name: "Revoke exception" }).click();
    const revoke = page.getByRole("dialog");
    await expect(revoke.getByText("Revoke compliance exception")).toBeVisible();
    await revoke.getByRole("button", { name: "Revoke", exact: true }).click();
    await expect(revoke).toBeHidden({ timeout: 30_000 });
    // Revoking returns the asset to the state of its last evaluation: quarantined.
    await expect
        .poll(() => complianceStateOf(api, scratch.databaseId, scratch.assetId), {
            timeout: 60_000,
        })
        .toBe("quarantined");
    await expect(page.getByRole("button", { name: "Revoke exception" })).toHaveCount(0);
});

test("releases the asset from the Quarantine page", async () => {
    const page = admin;
    const scratch = state.scratch!;
    await gotoFresh(page, "/#/compliance/quarantine/");
    await expect(page.getByRole("heading", { name: /^Quarantined / })).toBeVisible({
        timeout: 60_000,
    });
    await page.getByPlaceholder(/^Search .* name or ID$/).fill(scratch.assetId);
    const row = rowWith(page, scratch.assetId);
    await row.getByRole("button", { name: /^Release / }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText(/from quarantine$/)).toBeVisible();
    await dialog.getByRole("textbox", { name: "Reason for release" }).fill("e2e release");
    await dialog.getByRole("button", { name: /^Release / }).click();
    await expect(dialog).toBeHidden({ timeout: 30_000 });

    await expect
        .poll(() => complianceStateOf(api, scratch.databaseId, scratch.assetId), {
            timeout: 60_000,
        })
        .not.toBe("quarantined");
    await expect(rowWith(page, scratch.assetId)).toHaveCount(0, { timeout: 30_000 });
});

test("the Audit Log holds the events of those actions", async () => {
    const page = admin;
    const scratch = state.scratch!;
    // The API's per-asset history first: it is what the page reads for one asset.
    const history = await api.get(`/compliance/audit/${scratch.databaseId}/${scratch.assetId}`);
    expect(history.status, JSON.stringify(history.body)).toBe(200);
    const text = JSON.stringify(history.body);
    for (const event of ["exception", "release"]) {
        expect(text, `an audit event mentioning ${event}`).toMatch(new RegExp(event, "i"));
    }

    await gotoFresh(page, "/#/compliance/audit/");
    await expect(page.getByRole("heading", { name: "Compliance Audit Log" })).toBeVisible({
        timeout: 60_000,
    });
    await page.getByPlaceholder(/^Search .* name, ID or actor$/).fill(scratch.assetId);
    await page.keyboard.press("Enter");
    await expect(rowWith(page, scratch.assetId).first()).toBeVisible({ timeout: 60_000 });
});

test("removes the binding after its confirmation", async () => {
    const page = admin;
    const scratch = state.scratch!;
    await gotoFresh(page, `/#/databases/${scratch.databaseId}/compliance`);
    await expect(page.getByText(`Schema: ${schemaName}`)).toBeVisible({ timeout: 60_000 });

    await page.getByRole("button", { name: "Remove", exact: true }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("Remove the compliance schema binding")).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(page.getByText(`Schema: ${schemaName}`)).toBeVisible();

    await page.getByRole("button", { name: "Remove", exact: true }).click();
    await dialog.getByRole("button", { name: "Remove binding" }).click();
    await expect(dialog).toBeHidden({ timeout: 30_000 });
    await expect(page.getByText("No compliance schema bound")).toBeVisible({ timeout: 60_000 });
});

test("a permission-limited role gets no write controls where the API refuses, and the API still refuses", async ({
    browser,
}) => {
    const username = process.env.E2E_SECOND_USERNAME;
    const password = process.env.E2E_SECOND_PASSWORD;
    test.skip(
        !username || !password,
        "Set E2E_SECOND_USERNAME and E2E_SECOND_PASSWORD to run the limited-role check"
    );
    const scratch = state.scratch!;
    const other = await browser.newContext({ storageState: { cookies: [], origins: [] } });
    try {
        const page = await other.newPage();
        await signInAs(page, username!, password!);
        const second = await apiCaller(page);
        expect(second, "API context for the second user").toBeTruthy();
        const routes = await allowedApiRoutes(page);
        expect(routes, "allowed routes for the second user").toBeTruthy();

        const mayCreate = routeAllowed(routes!, "POST", "/compliance/schemas");
        const mayBind = routeAllowed(routes!, "PUT", "/compliance/bind/{databaseId}");
        const mayRelease = routeAllowed(
            routes!,
            "POST",
            "/compliance/quarantine/{databaseId}/{assetId}/release"
        );
        test.skip(
            mayCreate && mayBind && mayRelease,
            "The second user is allowed every compliance write; no limited role to check"
        );

        // Schemas page: the Create button follows the API's decision, and the API refuses the call.
        await gotoFresh(page, "/#/compliance/schemas/");
        const create = page.getByRole("button", { name: "Create Schema" });
        const denied = page.getByText("You do not have access to this page");
        await expect(
            page.getByRole("heading", { name: "Compliance Schemas" }).or(denied).first()
        ).toBeVisible({ timeout: 45_000 });
        if (!mayCreate) {
            await expect(create).toHaveCount(0);
            const refused = await second!.post("/compliance/schemas", {
                schemaName: scratchName("denied"),
                description: "must be refused",
                schemaBody: quarantineByNameBody(),
                databaseId: "GLOBAL",
            });
            expect(refused.status, JSON.stringify(refused.body)).toBe(403);
        }

        // Binding: the overview offers no Bind or Remove, and the API refuses both.
        if (!mayBind) {
            await gotoFresh(page, `/#/databases/${scratch.databaseId}/compliance`);
            await expect(
                page
                    .getByText(/^(Schema: .+|No compliance schema bound)$/)
                    .or(page.getByTestId("compliance-no-access"))
                    .first()
            ).toBeVisible({ timeout: 45_000 });
            await expect(page.getByRole("button", { name: "Bind", exact: true })).toHaveCount(0);
            await expect(page.getByRole("button", { name: "Remove", exact: true })).toHaveCount(0);
            const refused = await second!.put(`/compliance/bind/${scratch.databaseId}`, {
                schemaName,
            });
            expect([403, 404], JSON.stringify(refused.body)).toContain(refused.status);
        }

        // Release: no Release link on the Quarantine page, and the API refuses the call.
        if (!mayRelease) {
            const refused = await second!.post(
                `/compliance/quarantine/${scratch.databaseId}/${scratch.assetId}/release`,
                { reason: "must be refused" }
            );
            expect([403, 404], JSON.stringify(refused.body)).toContain(refused.status);
            await gotoFresh(page, "/#/compliance/quarantine/");
            await page.waitForLoadState("networkidle").catch(() => undefined);
            await expect(page.getByRole("button", { name: /^Release / })).toHaveCount(0);
        }
    } finally {
        await other.close();
    }
});
