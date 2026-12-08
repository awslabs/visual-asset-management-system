/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Core spec for API Key Management (`#/auth/api-keys/`), admin mode (all users' keys) and user mode
 * (My Keys).
 *
 * Each case creates its own key with a unique name through the UI, exercises edit and delete, and
 * removes the key again through the API in `finally`, so nothing is left behind and no seed data is
 * needed. The key value is read only to prove the one-time display; it is never logged or stored.
 * A mode the signed-in role cannot use (the API's allowed-routes listing, the same list the page
 * reads) skips with the reason.
 *
 * Limited role: with `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` (a user whose role is not
 * allowed to create, edit or delete keys) the last cases sign in as that user and check that the page
 * disables each action the API refuses AND that the API itself denies the call. They skip without it.
 */

import { test, expect, type Page } from "@playwright/test";
import {
    actionDisabledReason,
    allowedApiRoutes,
    profileMenuName,
    routeAllowed,
    watchConsoleErrors,
} from "./support/fixtures";
import {
    apiCaller,
    asLimitedRole,
    field,
    itemsOf,
    openAuthPage,
    readonlyCredentials,
    rowWith,
    selectRow,
    tomorrowSlash,
    uniqueSuffix,
    watchApiFailures,
} from "./support/authAdminFixtures";

const ADMIN_ROUTE = "/#/auth/api-keys/?mode=admin";
const USER_ROUTE = "/#/auth/api-keys/?mode=user";
const PAGE_HEADING = "API Key Management";

/** Delete every key whose name starts with `prefix` through the API (best effort, for clean-up). */
async function purgeKeys(page: Page, admin: boolean, prefix: string): Promise<void> {
    const api = await apiCaller(page);
    if (!api) return;
    const base = admin ? "/auth/api-keys" : "/auth/user/api-keys";
    const listed = await api.get(`${base}?pageSize=1000`);
    for (const key of itemsOf(listed.body)) {
        // pragma: allowlist nextline secret - a type check on the key's display name, not a credential
        if (typeof key?.apiKeyName === "string" && key.apiKeyName.startsWith(prefix)) {
            await api.del(`${base}/${key.apiKeyId}`);
        }
    }
}

/** The table's header (`API Keys` in admin mode, `My API Keys` in user mode). */
function listHeading(page: Page, mine: boolean) {
    return page.getByRole("heading", { name: mine ? /^My API Keys/ : /^API Keys/ });
}

test.describe("API keys: admin mode", () => {
    test("create, one-time key display, edit, deactivate and delete a key", async ({ page }) => {
        const errors = watchConsoleErrors(page);
        const failures = watchApiFailures(page);
        const prefix = `e2e-key-${uniqueSuffix()}`;
        const name = `${prefix}-a`;
        const description = "e2e admin key";

        try {
            expect(await openAuthPage(page, ADMIN_ROUTE, PAGE_HEADING)).toBe(true);
            const routes = await allowedApiRoutes(page);
            test.skip(
                !routes ||
                    !routeAllowed(routes, "GET", "/auth/api-keys") ||
                    !routeAllowed(routes, "POST", "/auth/api-keys"),
                "This role may not manage all users' API keys"
            );
            await expect(listHeading(page, false)).toBeVisible();

            const owner = process.env.E2E_USERNAME ?? (await profileMenuName(page));
            test.skip(!owner, "No signed-in user name to attach the key to");

            // The form gates Create on a name, a user id and a description.
            await page.locator("#root").getByTestId("create-api-key-button").click();
            const dialog = page.getByRole("dialog", { name: "Create API Key" });
            await expect(dialog).toBeVisible();
            const submit = dialog.getByRole("button", { name: "Create API Key" });
            await expect(submit).toBeDisabled();
            await field(dialog, "api-key-name").fill(name);
            await expect(submit).toBeDisabled();
            await field(dialog, "api-key-userId").fill(owner!);
            await field(dialog, "api-key-description").fill("x".repeat(257));
            await expect(dialog.getByText(/256 characters or less/)).toBeVisible();
            await expect(submit).toBeDisabled();
            await field(dialog, "api-key-description").fill(description);
            await expect(submit).toBeEnabled();

            const created = page.waitForResponse(
                (r) => r.request().method() === "POST" && /\/auth\/api-keys$/.test(r.url())
            );
            await submit.click();
            expect((await created).status()).toBeLessThan(300);

            // The key is shown once, with the warning, and is not in the list.
            const shown = page.getByRole("dialog", { name: "API Key Created" });
            await expect(shown).toBeVisible();
            await expect(
                shown.getByText("Save this key now. It will not be shown again.")
            ).toBeVisible();
            await expect(shown.getByRole("button", { name: /Copy to Clipboard/ })).toBeVisible();
            await shown.getByRole("button", { name: "Done" }).click();
            await expect(shown).toBeHidden();

            const row = rowWith(page, name);
            await expect(row).toBeVisible({ timeout: 45_000 });
            await expect(row.getByText("Active", { exact: true })).toBeVisible();
            await expect(row.getByText(description)).toBeVisible();

            // Edit: change the description, then deactivate the key.
            await selectRow(page, name);
            await page.getByRole("button", { name: "Edit", exact: true }).click();
            const update = page.getByRole("dialog", { name: "Update API Key" });
            await expect(update).toBeVisible();
            await expect(update.getByText(name, { exact: true })).toBeVisible();
            await field(update, "update-api-key-description").fill("e2e admin key, edited");
            await update
                .getByTestId("update-api-key-active")
                .locator("input, [role=switch]")
                .first()
                .click();
            await update.getByTestId("update-api-key-button").click();
            await expect(update).toBeHidden({ timeout: 30_000 });
            await expect(rowWith(page, name).getByText("Inactive", { exact: true })).toBeVisible({
                timeout: 30_000,
            });
            await expect(rowWith(page, name).getByText("e2e admin key, edited")).toBeVisible();

            const api = await apiCaller(page);
            const stored = itemsOf((await api!.get("/auth/api-keys?pageSize=1000")).body).find(
                (k) => k.apiKeyName === name
            );
            expect(stored?.description).toBe("e2e admin key, edited");
            expect(String(stored?.isActive)).toBe("false");

            // Delete: Cancel keeps it, Delete removes it.
            await selectRow(page, name);
            await page.getByRole("button", { name: "Delete", exact: true }).click();
            const confirm = page.getByRole("dialog", { name: "Delete API Key" });
            await expect(confirm).toBeVisible();
            await expect(confirm.getByText(name, { exact: true })).toBeVisible();
            await expect(confirm.getByText(/cannot be undone/)).toBeVisible();
            await confirm.getByRole("button", { name: "Cancel" }).click();
            await expect(confirm).toBeHidden();
            await expect(rowWith(page, name)).toBeVisible();

            await page.getByRole("button", { name: "Delete", exact: true }).click();
            await confirm.getByTestId("confirm-delete-api-key-button").click();
            await expect(rowWith(page, name)).toHaveCount(0, { timeout: 30_000 });
            const after = itemsOf((await api!.get("/auth/api-keys?pageSize=1000")).body);
            expect(after.some((k) => k.apiKeyName === name)).toBe(false);
        } finally {
            await purgeKeys(page, true, prefix).catch(() => undefined);
        }
        expect(errors, `console errors: ${errors.join(" | ")}`).toHaveLength(0);
        expect(failures, `failed API calls: ${failures.join(" | ")}`).toHaveLength(0);
    });

    test("a filter narrows the list to the typed key", async ({ page }) => {
        const prefix = `e2e-key-${uniqueSuffix()}`;
        try {
            expect(await openAuthPage(page, ADMIN_ROUTE, PAGE_HEADING)).toBe(true);
            const routes = await allowedApiRoutes(page);
            test.skip(
                !routes ||
                    !routeAllowed(routes, "GET", "/auth/api-keys") ||
                    !routeAllowed(routes, "POST", "/auth/api-keys"),
                "This role may not manage all users' API keys"
            );
            const owner = process.env.E2E_USERNAME ?? (await profileMenuName(page));
            test.skip(!owner, "No signed-in user name to attach the key to");

            const api = await apiCaller(page);
            for (const suffix of ["one", "two"]) {
                const made = await api!.post("/auth/api-keys", {
                    apiKeyName: `${prefix}-${suffix}`,
                    userId: owner,
                    description: "e2e filter key",
                });
                expect(made.status, "create key through the API").toBeLessThan(300);
            }
            await page.getByRole("button", { name: "Refresh data" }).click();
            await expect(rowWith(page, `${prefix}-one`)).toBeVisible({ timeout: 45_000 });
            await expect(rowWith(page, `${prefix}-two`)).toBeVisible();

            await page.getByLabel("Filter API keys").fill(`${prefix}-two`);
            await expect(rowWith(page, `${prefix}-two`)).toBeVisible();
            await expect(rowWith(page, `${prefix}-one`)).toHaveCount(0);
        } finally {
            await purgeKeys(page, true, prefix).catch(() => undefined);
        }
    });
});

test.describe("API keys: user mode", () => {
    test("a user creates, sees and deletes their own key; an expiry date is required", async ({
        page,
    }) => {
        const errors = watchConsoleErrors(page);
        const failures = watchApiFailures(page);
        const prefix = `e2e-mykey-${uniqueSuffix()}`;
        const name = `${prefix}-a`;
        try {
            expect(await openAuthPage(page, USER_ROUTE, PAGE_HEADING)).toBe(true);
            const routes = await allowedApiRoutes(page);
            test.skip(
                !routes ||
                    !routeAllowed(routes, "GET", "/auth/user/api-keys") ||
                    !routeAllowed(routes, "POST", "/auth/user/api-keys"),
                "This role may not manage its own API keys"
            );
            await expect(listHeading(page, true)).toBeVisible();
            await expect(page).toHaveURL(/mode=user/);

            await page.locator("#root").getByTestId("create-api-key-button").click();
            const dialog = page.getByRole("dialog", { name: "Create API Key" });
            await expect(dialog).toBeVisible();
            // A user's own key has no User ID field; the expiry date is required.
            await expect(dialog.getByTestId("api-key-userId")).toHaveCount(0);
            const submit = dialog.getByRole("button", { name: "Create API Key" });
            await field(dialog, "api-key-name").fill(name);
            await field(dialog, "api-key-description").fill("e2e user key");
            await expect(submit).toBeDisabled();
            await field(dialog, "api-key-expiresDate").fill(tomorrowSlash());
            await field(dialog, "api-key-expiresDate").press("Tab");
            await expect(submit).toBeEnabled();

            const created = page.waitForResponse(
                (r) => r.request().method() === "POST" && /\/auth\/user\/api-keys$/.test(r.url())
            );
            await submit.click();
            expect((await created).status()).toBeLessThan(300);
            const shown = page.getByRole("dialog", { name: "API Key Created" });
            await expect(shown).toBeVisible();
            await shown.getByRole("button", { name: "Done" }).click();

            await expect(rowWith(page, name)).toBeVisible({ timeout: 45_000 });
            await selectRow(page, name);
            await page.getByRole("button", { name: "Delete", exact: true }).click();
            await page.getByTestId("confirm-delete-api-key-button").click();
            await expect(rowWith(page, name)).toHaveCount(0, { timeout: 30_000 });
        } finally {
            await purgeKeys(page, false, prefix).catch(() => undefined);
        }
        expect(errors, `console errors: ${errors.join(" | ")}`).toHaveLength(0);
        expect(failures, `failed API calls: ${failures.join(" | ")}`).toHaveLength(0);
    });

    test("the mode switch shows only when both modes are allowed, and follows the URL", async ({
        page,
    }) => {
        expect(await openAuthPage(page, ADMIN_ROUTE, PAGE_HEADING)).toBe(true);
        const routes = await allowedApiRoutes(page);
        test.skip(!routes, "No allowed-routes answer");
        const admin = routeAllowed(routes!, "GET", "/auth/api-keys");
        const user = routeAllowed(routes!, "GET", "/auth/user/api-keys");
        test.skip(!admin && !user, "This role may use neither API key mode");

        const toggle = page.getByRole("toolbar", { name: "API key management mode" });
        if (admin && user) {
            await expect(toggle).toBeVisible();
            await expect(listHeading(page, false)).toBeVisible();
            await toggle.getByText("My Keys").click();
            await expect(listHeading(page, true)).toBeVisible();
            await expect(page).toHaveURL(/mode=user/);
            await toggle.getByText("All Keys (Admin)").click();
            await expect(listHeading(page, false)).toBeVisible();
            await expect(page).toHaveURL(/mode=admin/);
        } else {
            await expect(toggle).toHaveCount(0);
            // A URL never opens a mode the API does not allow.
            await expect(listHeading(page, !admin)).toBeVisible();
        }
    });
});

test.describe("API keys: limited role", () => {
    const creds = readonlyCredentials();

    test("each action the API refuses is disabled with its reason, and the API denies the call", async ({
        browser,
        baseURL,
    }) => {
        test.skip(!creds, "Set E2E_READONLY_USERNAME and E2E_READONLY_PASSWORD to run this case");
        await asLimitedRole(browser, baseURL!, creds!, async (page) => {
            const open = await openAuthPage(page, ADMIN_ROUTE, PAGE_HEADING);
            const routes = await allowedApiRoutes(page);
            expect(routes, "allowed routes of the limited role").not.toBeNull();
            const adminList = routeAllowed(routes!, "GET", "/auth/api-keys");
            const userList = routeAllowed(routes!, "GET", "/auth/user/api-keys");

            // Whatever the role is refused, the API denies even when the page is bypassed. A call
            // is made only for a route the listing refuses, so an allowed one creates nothing.
            const api = await apiCaller(page);
            const body = { apiKeyName: `e2e-denied-${uniqueSuffix()}`, userId: "e2e-denied" }; // pragma: allowlist secret - test fixture, a generated key display name, not a credential
            for (const [path, allowed] of [
                ["/auth/api-keys", routeAllowed(routes!, "POST", "/auth/api-keys")],
                ["/auth/user/api-keys", routeAllowed(routes!, "POST", "/auth/user/api-keys")],
            ] as const) {
                if (allowed) continue;
                const denied = await api!.post(path, body);
                expect([401, 403], `POST ${path} for the limited role`).toContain(denied.status);
            }

            if (!open || (!adminList && !userList)) {
                await expect(page.getByText("You do not have access to this page")).toBeVisible();
                return;
            }
            // A URL asking for admin mode shows the user's own keys when admin mode is refused.
            await expect(listHeading(page, !adminList)).toBeVisible();
            const mode = adminList ? "/auth/api-keys" : "/auth/user/api-keys";
            const item = `${mode}/{apiKeyId}`;
            const gated: [string, boolean][] = [
                ["Create API Key", routeAllowed(routes!, "POST", mode)],
                ["Edit", routeAllowed(routes!, "PUT", item)],
                ["Delete", routeAllowed(routes!, "DELETE", item)],
            ];
            for (const [label, allowed] of gated) {
                const button = page.getByRole("button", { name: label, exact: true }).first();
                const reason = await actionDisabledReason(button);
                if (allowed) {
                    expect(reason, `${label} reason when allowed`).toBe("");
                } else {
                    await expect(button).toBeDisabled();
                    expect(reason).toMatch(/Your role does not allow/);
                }
            }
        });
    });
});
