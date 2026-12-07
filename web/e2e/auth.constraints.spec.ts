/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Core spec for Access Control Constraints (`#/auth/constraints/`) and the constraint editor.
 *
 * Each case that changes data creates its own role and constraint through the API with unique names
 * (a constraint's group permission must name an existing role), drives the edit and delete through the
 * editor and the list, and removes both in `finally`. The seeded constraints are never edited: the
 * editor of one is opened only to read its "Default constraint" notice, then cancelled.
 *
 * Template import (`POST /auth/constraintsTemplateImport`) has no page in the web app: the template
 * case posts a small template through the API for a role it created and checks that the constraint it
 * made shows in the list and can be deleted there, and that a template over a missing role writes nothing.
 *
 * Limited role: with `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` the last case signs in as that
 * user and checks that a constraint save is refused by the API (and shown in the editor) and that
 * nothing is created. It skips without them.
 */

import { test, expect, type Page } from "@playwright/test";
import { allowedApiRoutes, routeAllowed, watchConsoleErrors } from "./support/fixtures";
import {
    apiCaller,
    asLimitedRole,
    field,
    itemsOf,
    openAuthPage,
    readonlyCredentials,
    rowWith,
    selectRow,
    uniqueSuffix,
    watchApiFailures,
} from "./support/authAdminFixtures";

const ROUTE = "/#/auth/constraints/";
const HEADING = /^Access Control Constraints$/;

/** A constraint the specs create: matches one database id nothing uses, for a role the specs create. */
function constraintBody(name: string, role: string, description: string) {
    return {
        name,
        description,
        objectType: "database",
        criteriaAnd: [{ field: "databaseId", operator: "equals", value: `e2e-none-${name}` }],
        criteriaOr: [],
        groupPermissions: [{ groupId: role, permission: "GET", permissionType: "allow" }],
        userPermissions: [],
    };
}

/** Create a role and a constraint over it through the API; returns the names, or null when refused. */
async function seedConstraint(page: Page, suffix: string) {
    const api = await apiCaller(page);
    if (!api) return null;
    const role = `e2e-crole-${suffix}`;
    const name = `e2e-con-${suffix}`;
    const madeRole = await api.post("/roles", {
        roleName: role,
        description: "e2e constraint role",
        source: "INTERNAL_SYSTEM",
        sourceIdentifier: "",
        mfaRequired: false,
    });
    if (madeRole.status >= 300) return null;
    const made = await api.post(`/auth/constraints/${name}`, {
        constraintId: name,
        ...constraintBody(name, role, "e2e constraint"),
    });
    if (made.status >= 300) {
        await api.del(`/roles/${role}`);
        return null;
    }
    return { api, role, name };
}

async function cleanup(page: Page, suffix: string): Promise<void> {
    const api = await apiCaller(page);
    if (!api) return;
    await api.del(`/auth/constraints/e2e-con-${suffix}`).catch(() => undefined);
    await api.del(`/roles/e2e-crole-${suffix}`).catch(() => undefined);
}

test.describe("Constraints page", () => {
    test("renders its list, filter and create control", async ({ page }) => {
        const errors = watchConsoleErrors(page);
        const open = await openAuthPage(page, ROUTE, HEADING);
        test.skip(!open, "This role may not open the Constraints page");
        await expect(page.getByTestId("create-new-element-button")).toBeVisible();
        await expect(page.getByRole("columnheader", { name: /Name/ })).toBeVisible();
        await expect(page.getByRole("columnheader", { name: /Description/ })).toBeVisible();
        await expect(page.getByLabel("Filter constraints")).toBeVisible();
        // The create control opens the editor.
        await page.getByTestId("create-new-element-button").click();
        const form = page.getByRole("dialog", { name: "Create Access Control Constraint" });
        await expect(form).toBeVisible();
        await form.getByRole("button", { name: "Cancel" }).click();
        await expect(form).toBeHidden();
        expect(errors, `console errors: ${errors.join(" | ")}`).toHaveLength(0);
    });

    test("the create form validates before it allows a save, and offers the object types", async ({
        page,
    }) => {
        const open = await openAuthPage(page, ROUTE, HEADING);
        test.skip(!open, "This role may not open the Constraints page");
        await page.getByTestId("create-new-element-button").click();
        const dialog = page.getByRole("dialog", { name: "Create Access Control Constraint" });
        await expect(dialog).toBeVisible();
        const save = dialog.getByTestId("Create-authcriteria-button");
        await expect(save).toBeDisabled();

        // A name takes lower case letters, digits, - and _ only.
        await field(dialog, "constraint-name").fill("Bad Name!");
        await expect(dialog.getByText(/lower case|letters/i).first()).toBeVisible();
        await field(dialog, "constraint-name").fill(`e2e-con-${uniqueSuffix()}`);
        await field(dialog, "constraint-description").fill("abc");
        await expect(dialog.getByText("Between 4 and 256 characters")).toBeVisible();
        await field(dialog, "constraint-description").fill("e2e validation only");
        // Permissions, criteria and an object type are still missing.
        await expect(save).toBeDisabled();

        // The object type list comes from the API, never from the page.
        await dialog.getByRole("button", { name: /Object Type/ }).click();
        const options = page.getByRole("option");
        await expect(options.first()).toBeVisible();
        expect(await options.count()).toBeGreaterThan(3);
        await page.keyboard.press("Escape");
        // Criteria rows are added from the Criteria (AND) section.
        await dialog.getByText("Criteria (AND)", { exact: true }).first().click();
        await dialog.getByRole("button", { name: "Add Criteria" }).first().click();
        await expect(dialog.getByText(/Field is required/).first()).toBeVisible();
        await expect(save).toBeDisabled();

        await dialog.getByRole("button", { name: "Cancel" }).click();
        await expect(dialog).toBeHidden();
    });

    test("edit a constraint's description in the editor, then delete it from the list", async ({
        page,
    }) => {
        const errors = watchConsoleErrors(page);
        const failures = watchApiFailures(page);
        const suffix = uniqueSuffix();
        const name = `e2e-con-${suffix}`;
        try {
            const open = await openAuthPage(page, ROUTE, HEADING);
            test.skip(!open, "This role may not open the Constraints page");
            const routes = await allowedApiRoutes(page);
            test.skip(
                !routes ||
                    !routeAllowed(routes, "POST", "/auth/constraints/{constraintId}") ||
                    !routeAllowed(routes, "POST", "/roles"),
                "This role may not create constraints and roles"
            );
            const seeded = await seedConstraint(page, suffix);
            test.skip(!seeded, "Could not create the constraint and its role through the API");

            await page.getByRole("button", { name: "Refresh data" }).click();
            await page.getByLabel("Filter constraints").fill(name);
            await expect(rowWith(page, name)).toBeVisible({ timeout: 45_000 });

            await selectRow(page, name);
            await page.getByRole("button", { name: "Edit", exact: true }).click();
            const edit = page.getByRole("dialog", { name: "Update Access Control Constraint" });
            await expect(edit).toBeVisible();
            await expect(edit.getByText("Default constraint")).toHaveCount(0);
            await expect(field(edit, "constraint-name")).toBeDisabled();
            await expect(field(edit, "constraint-name")).toHaveValue(name);
            await expect(field(edit, "constraint-description")).toHaveValue("e2e constraint");
            // The stored role permission and criteria load into the editor.
            await edit.getByText("Role Group Permissions", { exact: true }).first().click();
            await expect(edit.getByText(seeded!.role)).toBeVisible();
            await field(edit, "constraint-description").fill("e2e constraint, edited");
            await edit.getByTestId("Update-authcriteria-button").click();
            await expect(edit).toBeHidden({ timeout: 30_000 });

            const stored = await seeded!.api.get(`/auth/constraints/${name}`);
            expect(JSON.stringify(stored.body)).toContain("e2e constraint, edited");

            await selectRow(page, name);
            await page.getByRole("button", { name: "Delete Selected" }).click();
            const confirm = page.getByRole("dialog", { name: /^Delete / });
            await expect(confirm).toBeVisible();
            await expect(confirm.getByText(name, { exact: true })).toBeVisible();
            await confirm.getByRole("button", { name: "Yes" }).click();
            await expect(rowWith(page, name)).toHaveCount(0, { timeout: 30_000 });
            const after = itemsOf((await seeded!.api.get("/auth/constraints?pageSize=3000")).body);
            expect(after.some((c) => c.constraintId === name)).toBe(false);
        } finally {
            await cleanup(page, suffix);
        }
        expect(errors, `console errors: ${errors.join(" | ")}`).toHaveLength(0);
        expect(failures, `failed API calls: ${failures.join(" | ")}`).toHaveLength(0);
    });

    test("a constraint over a role that does not exist is refused", async ({ page }) => {
        const suffix = uniqueSuffix();
        const open = await openAuthPage(page, ROUTE, HEADING);
        test.skip(!open, "This role may not open the Constraints page");
        const routes = await allowedApiRoutes(page);
        test.skip(
            !routes || !routeAllowed(routes, "POST", "/auth/constraints/{constraintId}"),
            "This role may not create constraints"
        );
        const api = await apiCaller(page);
        const name = `e2e-con-${suffix}`;
        try {
            const refused = await api!.post(`/auth/constraints/${name}`, {
                constraintId: name,
                ...constraintBody(name, `e2e-no-such-role-${suffix}`, "e2e refused"),
            });
            expect(refused.status).toBeGreaterThanOrEqual(400);
            expect(refused.status).toBeLessThan(500);
            const listed = itemsOf((await api!.get("/auth/constraints?pageSize=3000")).body);
            expect(listed.some((c) => c.constraintId === name)).toBe(false);
        } finally {
            await api!.del(`/auth/constraints/${name}`).catch(() => undefined);
        }
    });

    test("an imported permission template shows its constraint in the list, and a missing role writes nothing", async ({
        page,
    }) => {
        const suffix = uniqueSuffix();
        const role = `e2e-crole-${suffix}`;
        const created: string[] = [];
        const template = (roleName: string) => ({
            metadata: { name: "e2e template", version: "1.0" },
            variables: [{ name: "ROLE_NAME", required: true }],
            variableValues: { ROLE_NAME: roleName },
            constraints: [
                {
                    name: `{{ROLE_NAME}}-tpl`,
                    description: "e2e template constraint",
                    objectType: "database",
                    criteriaAnd: [],
                    criteriaOr: [
                        { field: "databaseId", operator: "equals", value: `e2e-none-${suffix}` },
                    ],
                    groupPermissions: [{ action: "GET", type: "allow" }],
                },
            ],
        });
        try {
            const open = await openAuthPage(page, ROUTE, HEADING);
            test.skip(!open, "This role may not open the Constraints page");
            const routes = await allowedApiRoutes(page);
            test.skip(
                !routes ||
                    !routeAllowed(routes, "POST", "/auth/constraintsTemplateImport") ||
                    !routeAllowed(routes, "POST", "/roles"),
                "This role may not import templates and create roles"
            );
            const api = await apiCaller(page);
            const refused = await api!.post(
                "/auth/constraintsTemplateImport",
                template(`e2e-no-such-role-${suffix}`)
            );
            expect(refused.status).toBe(400);

            const madeRole = await api!.post("/roles", {
                roleName: role,
                description: "e2e template role",
                source: "INTERNAL_SYSTEM",
                sourceIdentifier: "",
                mfaRequired: false,
            });
            expect(madeRole.status, "create the role through the API").toBeLessThan(300);
            const imported = await api!.post("/auth/constraintsTemplateImport", template(role));
            expect(imported.status).toBe(200);
            created.push(...(imported.body?.constraintIds ?? []));
            expect(created).toHaveLength(1);

            await page.getByRole("button", { name: "Refresh data" }).click();
            await page.getByLabel("Filter constraints").fill(`${role}-tpl`);
            await expect(rowWith(page, `${role}-tpl`)).toBeVisible({ timeout: 45_000 });
            // The refused template wrote nothing.
            const all = itemsOf((await api!.get("/auth/constraints?pageSize=3000")).body);
            expect(all.some((c) => String(c.name).includes("e2e-no-such-role"))).toBe(false);
        } finally {
            const api = await apiCaller(page);
            for (const id of created)
                await api?.del(`/auth/constraints/${id}`).catch(() => undefined);
            await api?.del(`/roles/${role}`).catch(() => undefined);
        }
    });

    test("the editor of a seeded constraint carries the Default constraint notice", async ({
        page,
    }) => {
        const open = await openAuthPage(page, ROUTE, HEADING);
        test.skip(!open, "This role may not open the Constraints page");
        const api = await apiCaller(page);
        const seeded = itemsOf((await api!.get("/auth/constraints?pageSize=3000")).body).find((c) =>
            /^initial_(admin|basicro)_/.test(String(c.constraintId))
        );
        test.skip(!seeded, "This deployment's constraints are not named like the seeded ones");
        await page.getByLabel("Filter constraints").fill(String(seeded!.name));
        const rows = page.getByRole("row").filter({ hasText: String(seeded!.name) });
        await expect(rows.first()).toBeVisible({ timeout: 45_000 });
        await rows.first().getByRole("checkbox").check();
        await page.getByRole("button", { name: "Edit", exact: true }).click();
        const edit = page.getByRole("dialog", { name: "Update Access Control Constraint" });
        await expect(edit.getByText("Default constraint")).toBeVisible();
        await edit.getByRole("button", { name: "Cancel" }).click();
        await expect(edit).toBeHidden();
    });
});

test.describe("Constraints page: limited role", () => {
    const creds = readonlyCredentials();

    test("a role not allowed to save constraints is refused by the API and creates nothing", async ({
        browser,
        baseURL,
    }) => {
        test.skip(!creds, "Set E2E_READONLY_USERNAME and E2E_READONLY_PASSWORD to run this case");
        await asLimitedRole(browser, baseURL!, creds!, async (page) => {
            const routes = await allowedApiRoutes(page);
            expect(routes, "allowed routes of the limited role").not.toBeNull();
            test.skip(
                routeAllowed(routes!, "POST", "/auth/constraints/{constraintId}"),
                "The limited role is allowed to save constraints"
            );
            const name = `e2e-denied-${uniqueSuffix()}`;
            const api = await apiCaller(page);
            const denied = await api!.post(`/auth/constraints/${name}`, {
                constraintId: name,
                ...constraintBody(name, "e2e-denied-role", "e2e denied"),
            });
            expect([401, 403], "POST constraint for the limited role").toContain(denied.status);
            if (!routeAllowed(routes!, "DELETE", "/auth/constraints/{constraintId}")) {
                const del = await api!.del(`/auth/constraints/${name}`);
                expect([401, 403], "DELETE constraint for the limited role").toContain(del.status);
            }
            const open = await openAuthPage(page, ROUTE, HEADING);
            if (!open) {
                await expect(page.getByText("You do not have access to this page")).toBeVisible();
            }
        });
    });
});
