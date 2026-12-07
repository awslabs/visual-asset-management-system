/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Core spec for Cognito User Management (`#/auth/cognitousers/`).
 *
 * Creating a Cognito user sends an invitation e-mail with a temporary password, so by default no case
 * creates one: the create form's validation and the row actions are checked and dismissed (Rule 2 of
 * `e2e/CLAUDE.md`). With `E2E_COGNITO_CREATE_EMAIL=<address you can receive or discard>` one case
 * creates a user named `e2e-user-<suffix>` with that address, edits its phone number, and deletes the
 * user again (and in `finally`, through the API). Without it that case skips with the reason.
 *
 * A deployment that signs users in through an external identity provider has no Cognito user pool
 * routes for the role; the page then shows its "no access" panel or an empty list and the cases skip
 * with the reason.
 *
 * Limited role: with `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` the last case checks that the
 * API refuses the user list and every change to a role not granted the routes.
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

const ROUTE = "/#/auth/cognitousers/";
const HEADING = /^Cognito User Management$/;

test.describe("Cognito users page", () => {
    test("renders its list, filters and actions, with row actions off until a row is chosen", async ({
        page,
    }) => {
        const errors = watchConsoleErrors(page);
        const failures = watchApiFailures(page);
        const open = await openAuthPage(page, ROUTE, HEADING);
        test.skip(!open, "This role may not open the Cognito user page");
        await expect(page.getByTestId("create-new-element-button")).toBeVisible();
        for (const column of ["User ID", "Email", "Status", "MFA Enabled"]) {
            await expect(
                page.getByRole("columnheader", { name: column, exact: true })
            ).toBeVisible();
        }
        await expect(page.getByRole("button", { name: "Edit", exact: true })).toBeDisabled();
        await expect(page.getByRole("button", { name: "Delete Selected" })).toBeDisabled();
        await expect(page.getByRole("button", { name: "Reset Password" })).toBeDisabled();
        // The create control opens the form.
        await page.getByTestId("create-new-element-button").click();
        const form = page.getByRole("dialog", { name: "Create Cognito User" });
        await expect(form).toBeVisible();
        await form.getByRole("button", { name: "Cancel" }).click();
        await expect(form).toBeHidden();
        expect(errors, `console errors: ${errors.join(" | ")}`).toHaveLength(0);
        expect(failures, `failed API calls: ${failures.join(" | ")}`).toHaveLength(0);
    });

    test("the create form validates the user id and e-mail and creates nothing when dismissed", async ({
        page,
    }) => {
        const open = await openAuthPage(page, ROUTE, HEADING);
        test.skip(!open, "This role may not open the Cognito user page");
        const api = (await apiCaller(page))!;
        const idsOf = async () => {
            const listed = await api.get("/user/cognito");
            expect(listed.status).toBe(200);
            const items = itemsOf(listed.body);
            expect(items.length, "the user list is read from the answer").toBeGreaterThan(0);
            return items.map((u) => u.userId).sort();
        };
        const before = await idsOf();

        await page.getByTestId("create-new-element-button").click();
        const dialog = page.getByRole("dialog", { name: "Create Cognito User" });
        await expect(dialog).toBeVisible();
        await expect(dialog.getByText(/temporary password will be generated/)).toBeVisible();
        const submit = dialog.getByTestId("Create-cognito-user-button");
        await expect(submit).toBeDisabled();

        await field(dialog, "userId").fill("ab");
        await expect(
            dialog.getByText(
                "User ID should be at least 3 characters alphanumeric with support for special characters: . + - @"
            )
        ).toBeVisible();
        await field(dialog, "userId").fill(`e2e-user-${uniqueSuffix()}`);
        await field(dialog, "email").fill("not-an-email");
        await expect(dialog.getByText("Please enter a valid email address.")).toBeVisible();
        await expect(submit).toBeDisabled();
        await field(dialog, "email").fill("e2e.dismissed@example.com");
        await field(dialog, "phoneNumber").fill("12345");
        await expect(submit).toBeDisabled();
        await field(dialog, "phoneNumber").fill("+12345678900");
        await expect(submit).toBeEnabled();

        await dialog.getByRole("button", { name: "Cancel" }).click();
        await expect(dialog).toBeHidden();
        expect(await idsOf()).toEqual(before);
    });

    test("choosing a row turns on Edit, Delete and Reset Password; each opens its dialog", async ({
        page,
    }) => {
        const open = await openAuthPage(page, ROUTE, HEADING);
        test.skip(!open, "This role may not open the Cognito user page");
        // A user's row is chosen with a checkbox labelled "Select <user id>" ("Select all" is the header's).
        const choices = page.getByRole("checkbox", { name: /^Select (?!all$)/ });
        await expect
            .poll(
                async () =>
                    (await choices.count()) > 0 ||
                    (await page.getByText(/No (users|items)/i).count()) > 0,
                { timeout: 45_000 }
            )
            .toBe(true);
        test.skip((await choices.count()) === 0, "This deployment has no Cognito users to choose");

        const label = (await choices.first().getAttribute("aria-label")) ?? "";
        const userId = label.replace(/^Select /, "");
        await choices.first().check();
        await expect(page.getByRole("button", { name: "Edit", exact: true })).toBeEnabled();
        await expect(page.getByRole("button", { name: "Reset Password" })).toBeEnabled();
        await expect(page.getByRole("button", { name: "Delete Selected" })).toBeEnabled();

        await page.getByRole("button", { name: "Edit", exact: true }).click();
        const edit = page.getByRole("dialog", { name: "Update Cognito User" });
        await expect(edit).toBeVisible();
        await expect(field(edit, "userId")).toBeDisabled();
        await expect(field(edit, "userId")).toHaveValue(userId);
        await edit.getByRole("button", { name: "Cancel" }).click();
        await expect(edit).toBeHidden();

        await page.getByRole("button", { name: "Reset Password" }).click();
        const reset = page.getByRole("dialog", { name: "Reset User Password" });
        await expect(reset).toBeVisible();
        await reset.getByRole("button", { name: "Cancel" }).click();
        await expect(reset).toBeHidden();

        // Delete only asks: answer No.
        await page.getByRole("button", { name: "Delete Selected" }).click();
        const confirm = page
            .getByRole("dialog", { name: "Delete Cognito User Management" })
            .or(page.getByRole("dialog", { name: /^Delete / }));
        await expect(confirm.getByText(userId, { exact: true })).toBeVisible();
        await confirm.getByRole("button", { name: "No" }).click();
        await expect(confirm).toBeHidden();
        await expect(rowWith(page, userId).first()).toBeVisible();
    });

    test("create, edit and delete a user (opt-in: sends an invitation e-mail)", async ({
        page,
    }) => {
        const email = process.env.E2E_COGNITO_CREATE_EMAIL;
        test.skip(
            !email,
            "Set E2E_COGNITO_CREATE_EMAIL to an address that may receive an invitation e-mail"
        );
        const errors = watchConsoleErrors(page);
        const userId = `e2e-user-${uniqueSuffix()}`;
        try {
            const open = await openAuthPage(page, ROUTE, HEADING);
            test.skip(!open, "This role may not open the Cognito user page");
            const routes = await allowedApiRoutes(page);
            test.skip(
                !routes || !routeAllowed(routes, "POST", "/user/cognito"),
                "This role may not create Cognito users"
            );

            await page.getByTestId("create-new-element-button").click();
            const dialog = page.getByRole("dialog", { name: "Create Cognito User" });
            await field(dialog, "userId").fill(userId);
            await field(dialog, "email").fill(email!);
            await dialog.getByTestId("Create-cognito-user-button").click();
            await expect(dialog).toBeHidden({ timeout: 45_000 });
            await page.getByLabel("Filter Cognito User Management").fill(userId);
            await expect(rowWith(page, userId)).toBeVisible({ timeout: 45_000 });

            await selectRow(page, userId);
            await page.getByRole("button", { name: "Edit", exact: true }).click();
            const edit = page.getByRole("dialog", { name: "Update Cognito User" });
            await field(edit, "phoneNumber").fill("+12345678900");
            await edit.getByTestId("Update-cognito-user-button").click();
            await expect(edit).toBeHidden({ timeout: 45_000 });
            await expect(rowWith(page, userId).getByText("+12345678900")).toBeVisible({
                timeout: 30_000,
            });

            await selectRow(page, userId);
            await page.getByRole("button", { name: "Delete Selected" }).click();
            await page
                .getByRole("dialog", { name: /^Delete / })
                .getByRole("button", { name: "Yes" })
                .click();
            await expect(rowWith(page, userId)).toHaveCount(0, { timeout: 45_000 });
        } finally {
            const api = await apiCaller(page);
            await api?.del(`/user/cognito/${userId}`).catch(() => undefined);
        }
        expect(errors, `console errors: ${errors.join(" | ")}`).toHaveLength(0);
    });
});

test.describe("Cognito users page: limited role", () => {
    const creds = readonlyCredentials();

    test("the API refuses every route the limited role is not granted", async ({
        browser,
        baseURL,
    }) => {
        test.skip(!creds, "Set E2E_READONLY_USERNAME and E2E_READONLY_PASSWORD to run this case");
        await asLimitedRole(browser, baseURL!, creds!, async (page) => {
            const routes = await allowedApiRoutes(page);
            expect(routes, "allowed routes of the limited role").not.toBeNull();
            const api = await apiCaller(page);
            const target = `e2e-denied-${uniqueSuffix()}`;
            let checked = 0;
            // Only a route the listing refuses is called, so an allowed route changes nothing.
            if (!routeAllowed(routes!, "GET", "/user/cognito")) {
                expect([401, 403]).toContain((await api!.get("/user/cognito")).status);
                checked++;
            }
            if (!routeAllowed(routes!, "POST", "/user/cognito")) {
                const denied = await api!.post("/user/cognito", {
                    userId: target,
                    email: "e2e.denied@example.com",
                });
                expect([401, 403]).toContain(denied.status);
                checked++;
            }
            if (!routeAllowed(routes!, "DELETE", "/user/cognito/{userId}")) {
                expect([401, 403]).toContain((await api!.del(`/user/cognito/${target}`)).status);
                checked++;
            }
            test.skip(checked === 0, "The limited role is allowed every Cognito user route");

            // The page then shows the no-access panel rather than the list.
            if (!routeAllowed(routes!, "GET", "/user/cognito")) {
                await openAuthPage(page, ROUTE, HEADING);
                await expect(page.getByText("You do not have access to this page")).toBeVisible();
            }
        });
    });
});
