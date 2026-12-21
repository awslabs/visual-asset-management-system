/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Core spec for the Roles page (`#/auth/roles/`).
 *
 * Creates its own role with a unique name through the UI, edits and deletes it, and removes it through
 * the API in `finally`. It never edits or deletes a role it did not create: the seeded `admin` role's
 * editor is opened only to read its "Default role" notice, then cancelled. A role not allowed to
 * create roles skips the mutating cases with the reason.
 *
 * Limited role: with `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` the last case signs in as that
 * user. The Roles list does not disable its Create, Edit and Delete buttons (the API decides), so the
 * case checks the outcome: a refused create shows the API's refusal in the form and creates nothing,
 * and the API denies the call made directly.
 */

import { test, expect } from "@playwright/test";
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

const ROUTE = "/#/auth/roles/";
const HEADING = /^Roles$/;

test.describe("Roles page", () => {
    test("renders its list with a filter and the create control", async ({ page }) => {
        const errors = watchConsoleErrors(page);
        const open = await openAuthPage(page, ROUTE, HEADING);
        test.skip(!open, "This role may not open the Roles page");
        await expect(page.getByTestId("create-new-element-button")).toBeVisible();
        for (const column of ["Name", "Source", "Created On", "Description", "MFA Required"]) {
            await expect(
                page.getByRole("columnheader", { name: column, exact: true })
            ).toBeVisible();
        }
        // Rows or the empty state, never a blank table.
        await expect(
            page
                .getByRole("row")
                .nth(1)
                .or(page.getByText(/No (roles|items)/i).first())
        ).toBeVisible();
        // The create control opens the form.
        await page.getByTestId("create-new-element-button").click();
        const form = page.getByRole("dialog", { name: "Create Role" });
        await expect(form).toBeVisible();
        await form.getByRole("button", { name: "Cancel" }).click();
        await expect(form).toBeHidden();
        expect(errors, `console errors: ${errors.join(" | ")}`).toHaveLength(0);
    });

    test("create, edit and delete a role", async ({ page }) => {
        const errors = watchConsoleErrors(page);
        const failures = watchApiFailures(page);
        const name = `e2e-role-${uniqueSuffix()}`;
        try {
            const open = await openAuthPage(page, ROUTE, HEADING);
            test.skip(!open, "This role may not open the Roles page");
            const routes = await allowedApiRoutes(page);
            test.skip(
                !routes || !routeAllowed(routes, "POST", "/roles"),
                "This role may not create roles"
            );

            await page.getByTestId("create-new-element-button").click();
            const dialog = page.getByRole("dialog", { name: "Create Role" });
            await expect(dialog).toBeVisible();
            const submit = dialog.getByTestId("Create-authcriteria-button");

            // Name needs 3 to 64 characters, description 4 to 256.
            await expect(submit).toBeDisabled();
            await field(dialog, "role").fill("ab");
            await expect(dialog.getByText("Name to be between 3 and 64 characters")).toBeVisible();
            await field(dialog, "role").fill(name);
            await field(dialog, "description").fill("abc");
            await expect(
                dialog.getByText("Description to be between 4 and 256 characters")
            ).toBeVisible();
            await expect(submit).toBeDisabled();
            await field(dialog, "description").fill("e2e role");
            await dialog.getByTestId("mfaRequired").locator("input").check();
            await expect(submit).toBeEnabled();
            await submit.click();
            await expect(dialog).toBeHidden({ timeout: 30_000 });

            await page.getByLabel("Filter Roles").fill(name);
            const row = rowWith(page, name);
            await expect(row).toBeVisible({ timeout: 45_000 });
            await expect(row.getByText("e2e role", { exact: true })).toBeVisible();
            await expect(row.getByText("true", { exact: true })).toBeVisible();

            // Edit: the name is fixed, the description and MFA flag change.
            await selectRow(page, name);
            await page.getByRole("button", { name: "Edit", exact: true }).click();
            const edit = page.getByRole("dialog", { name: "Update Role" });
            await expect(edit).toBeVisible();
            await expect(field(edit, "role")).toBeDisabled();
            await expect(field(edit, "role")).toHaveValue(name);
            await expect(edit.getByText("Default role")).toHaveCount(0);
            await field(edit, "description").fill("e2e role, edited");
            await edit.getByTestId("mfaRequired").locator("input").uncheck();
            await edit.getByTestId("Update-authcriteria-button").click();
            await expect(edit).toBeHidden({ timeout: 30_000 });
            await expect(rowWith(page, name).getByText("e2e role, edited")).toBeVisible({
                timeout: 30_000,
            });
            const api = await apiCaller(page);
            const stored = itemsOf((await api!.get("/roles")).body).find(
                (r) => r.roleName === name
            );
            expect(stored?.description).toBe("e2e role, edited");
            expect(String(stored?.mfaRequired)).toBe("false");

            // Delete: No keeps the role, Yes removes it.
            await selectRow(page, name);
            await page.getByRole("button", { name: "Delete Selected" }).click();
            const confirm = page.getByRole("dialog", { name: "Delete Role" });
            await expect(confirm).toBeVisible();
            await expect(confirm.getByText(name, { exact: true })).toBeVisible();
            await confirm.getByRole("button", { name: "No" }).click();
            await expect(confirm).toBeHidden();
            await expect(rowWith(page, name)).toBeVisible();
            await page.getByRole("button", { name: "Delete Selected" }).click();
            await confirm.getByRole("button", { name: "Yes" }).click();
            await expect(rowWith(page, name)).toHaveCount(0, { timeout: 30_000 });
            const after = itemsOf((await api!.get("/roles")).body);
            expect(after.some((r) => r.roleName === name)).toBe(false);
        } finally {
            const api = await apiCaller(page);
            await api?.del(`/roles/${name}`).catch(() => undefined);
        }
        expect(errors, `console errors: ${errors.join(" | ")}`).toHaveLength(0);
        expect(failures, `failed API calls: ${failures.join(" | ")}`).toHaveLength(0);
    });

    test("a duplicate role name is refused with the API's message and creates nothing", async ({
        page,
    }) => {
        const name = `e2e-role-${uniqueSuffix()}`;
        try {
            const open = await openAuthPage(page, ROUTE, HEADING);
            test.skip(!open, "This role may not open the Roles page");
            const routes = await allowedApiRoutes(page);
            test.skip(
                !routes || !routeAllowed(routes, "POST", "/roles"),
                "This role may not create roles"
            );
            const api = await apiCaller(page);
            const made = await api!.post("/roles", {
                roleName: name,
                description: "e2e duplicate",
                source: "INTERNAL_SYSTEM",
                sourceIdentifier: "",
                mfaRequired: false,
            });
            expect(made.status, "create the role through the API").toBeLessThan(300);

            await page.getByTestId("create-new-element-button").click();
            const dialog = page.getByRole("dialog", { name: "Create Role" });
            await field(dialog, "role").fill(name);
            await field(dialog, "description").fill("e2e duplicate again");
            const refused = page.waitForResponse(
                (r) => r.request().method() === "POST" && /\/roles$/.test(r.url())
            );
            await dialog.getByTestId("Create-authcriteria-button").click();
            // The dialog stays open with the refusal on the name field.
            await expect(dialog).toBeVisible();
            const refusal = await refused;
            expect(refusal.status()).toBe(400);
            const refusalMessage = String((await refusal.json())?.message ?? "");
            expect(refusalMessage).not.toBe("");
            await expect(dialog.getByText(refusalMessage, { exact: false }).first()).toBeVisible({
                timeout: 30_000,
            });
            const listed = itemsOf((await api!.get("/roles")).body).filter(
                (r) => r.roleName === name
            );
            expect(listed).toHaveLength(1);
            expect(listed[0].description).toBe("e2e duplicate");
            await dialog.getByRole("button", { name: "Cancel" }).click();
        } finally {
            const api = await apiCaller(page);
            await api?.del(`/roles/${name}`).catch(() => undefined);
        }
    });

    test("the editor of a seeded role carries the Default role notice", async ({ page }) => {
        const open = await openAuthPage(page, ROUTE, HEADING);
        test.skip(!open, "This role may not open the Roles page");
        await page.getByLabel("Filter Roles").fill("admin");
        // Wait for the filtered list to settle (the row or the empty state) before deciding to skip.
        const row = page.getByRole("row").filter({ has: page.getByText("admin", { exact: true }) });
        await expect(
            row.first().or(page.getByText(/No (roles|items|matches)/i).first())
        ).toBeVisible({
            timeout: 45_000,
        });
        test.skip((await row.count()) === 0, "This deployment has no seeded admin role");
        // Select the row whose role is exactly "admin": `selectRow` matches a substring, so it can
        // take another role whose name or description contains "admin".
        const seeded = row.first();
        await seeded.getByRole("checkbox").or(seeded.getByRole("radio")).first().check();
        await page.getByRole("button", { name: "Edit", exact: true }).click();
        const edit = page.getByRole("dialog", { name: "Update Role" });
        await expect(edit.getByText("Default role")).toBeVisible();
        await expect(edit.getByText(/rewrites it, undoing edits made here/)).toBeVisible();
        await edit.getByRole("button", { name: "Cancel" }).click();
        await expect(edit).toBeHidden();
    });
});

test.describe("Roles page: limited role", () => {
    const creds = readonlyCredentials();

    test("a role not allowed to create roles is refused by the API, and sees no page or the refusal in the form", async ({
        browser,
        baseURL,
    }) => {
        test.skip(!creds, "Set E2E_READONLY_USERNAME and E2E_READONLY_PASSWORD to run this case");
        await asLimitedRole(browser, baseURL!, creds!, async (page) => {
            const routes = await allowedApiRoutes(page);
            expect(routes, "allowed routes of the limited role").not.toBeNull();
            test.skip(
                routeAllowed(routes!, "POST", "/roles"),
                "The limited role is allowed to create roles"
            );
            const name = `e2e-denied-${uniqueSuffix()}`;
            const api = await apiCaller(page);
            const denied = await api!.post("/roles", {
                roleName: name,
                description: "e2e denied",
                source: "INTERNAL_SYSTEM",
            });
            expect([401, 403], "POST /roles for the limited role").toContain(denied.status);
            // Update and delete, called only when the role's listing refuses them.
            if (!routeAllowed(routes!, "PUT", "/roles")) {
                const put = await api!.put("/roles", { roleName: name, description: "e2e denied" });
                expect([401, 403], "PUT /roles for the limited role").toContain(put.status);
            }
            if (!routeAllowed(routes!, "DELETE", "/roles/{roleName}")) {
                const del = await api!.del(`/roles/${name}`);
                expect([401, 403], "DELETE /roles for the limited role").toContain(del.status);
            }

            const open = await openAuthPage(page, ROUTE, HEADING);
            if (!open) {
                await expect(page.getByText("You do not have access to this page")).toBeVisible();
                return;
            }
            await page.getByTestId("create-new-element-button").click();
            const dialog = page.getByRole("dialog", { name: "Create Role" });
            await field(dialog, "role").fill(name);
            await field(dialog, "description").fill("e2e denied");
            await dialog.getByTestId("Create-authcriteria-button").click();
            await expect(dialog.getByText(/Unable to Create role/)).toBeVisible({
                timeout: 30_000,
            });
            await dialog.getByRole("button", { name: "Cancel" }).click();
        });
    });
});
