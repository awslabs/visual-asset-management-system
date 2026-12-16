/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { test, expect, type Page } from "@playwright/test";
import {
    allowedApiRoutes,
    expectTableRendered,
    gotoFresh,
    pageAllowed,
    routeAllowed,
    sideNavigation,
    watchConsoleErrors,
} from "./support/fixtures";
import { apiCaller, itemsOf, watchComplianceApi } from "./support/complianceFixtures";

/**
 * Core spec for the compliance pages: Compliance Schemas, Quarantine, Cascade Approvals, Audit Log
 * and a database's Compliance overview.
 *
 * Data-independent (Rule 1) and non-mutating (Rule 2): every page is opened and asserted to show
 * either rows or its own empty state, the create dialog is opened and dismissed, and nothing is
 * saved. The write flows (create a schema, bind, evaluate, quarantine, release, exception) are in
 * `compliance.lifecycle.spec.ts`, which builds and removes its own data.
 *
 * A role the API does not grant a page sees the app's "no access" panel; the case then skips with
 * that reason. Which links and controls a role is offered is read from the API's own answer
 * (`GET /auth/routes/api/allowed`), never assumed.
 */

interface CompliancePage {
    name: string;
    hash: string;
    heading: RegExp;
    /** The GET route the page reads, as the allowed-routes check names it. */
    route: string;
    /** Text of the page's empty state when nothing is listed. */
    empty: RegExp;
    navLink: string;
}

const PAGES: CompliancePage[] = [
    {
        name: "Compliance Schemas",
        hash: "/#/compliance/schemas/",
        heading: /^Compliance Schemas$/,
        route: "/compliance/schemas",
        empty: /No compliance schemas (registered|match)/i,
        navLink: "Compliance Schemas",
    },
    {
        name: "Quarantine",
        hash: "/#/compliance/quarantine/",
        heading: /^Quarantined /,
        route: "/compliance/quarantine",
        empty: /No quarantined/i,
        navLink: "Quarantine",
    },
    {
        name: "Cascade Approvals",
        hash: "/#/compliance/cascades/",
        heading: /^Cascade Approval Queue/,
        route: "/compliance/cascades",
        empty: /No cascades/i,
        navLink: "Cascade Approvals",
    },
    {
        name: "Audit Log",
        hash: "/#/compliance/audit/",
        heading: /^Compliance Audit Log/,
        route: "/compliance/audit",
        empty: /No audit entries/i,
        navLink: "Audit Log",
    },
];

async function openPage(page: Page, target: CompliancePage): Promise<boolean> {
    await gotoFresh(page, target.hash);
    const allowed = await pageAllowed(page, target.heading);
    if (allowed) await page.waitForLoadState("networkidle").catch(() => undefined);
    return allowed;
}

test.describe("Compliance pages", () => {
    for (const target of PAGES) {
        test(`${target.name} renders rows or its empty state without errors`, async ({ page }) => {
            const consoleErrors = watchConsoleErrors(page);
            const apiFailures = watchComplianceApi(page);
            const allowed = await openPage(page, target);
            test.skip(!allowed, `This role may not open ${target.name}`);

            await expect(page.getByRole("heading", { name: target.heading }).first()).toBeVisible();
            await expectTableRendered(page, target.empty);
            // A listing that failed to load shows its own "could not be loaded" state with a Retry.
            await expect(page.getByRole("button", { name: /^Retry$/ })).toHaveCount(0);

            expect(apiFailures, `failed compliance calls: ${apiFailures.join(" | ")}`).toEqual([]);
            expect(consoleErrors, consoleErrors.join("\n")).toEqual([]);
        });
    }

    test("the Admin - Compliance navigation lists exactly the pages the role may read", async ({
        page,
    }) => {
        await gotoFresh(page, "/#/databases/");
        await expect(page.getByRole("button", { name: /^Create / })).toBeVisible({
            timeout: 60_000,
        });
        const routes = await allowedApiRoutes(page);
        test.skip(!routes, "No allowed-routes answer for this role");

        const nav = sideNavigation(page);
        for (const target of PAGES) {
            const link = nav.locator(`a[href="#${target.hash.slice(2)}"]`);
            if (routeAllowed(routes!, "GET", target.route)) {
                // The section can be collapsed; expand it when the link is not yet in the page.
                if ((await link.count()) === 0) {
                    await nav.getByText("Admin - Compliance", { exact: true }).click();
                }
                await expect(link, `${target.navLink} link for an allowed role`).toHaveCount(1);
            } else {
                await expect(link, `${target.navLink} link for a refused role`).toHaveCount(0);
            }
        }
    });

    test("Compliance Schemas: the filter reports no matches and the create dialog opens and closes", async ({
        page,
    }) => {
        const schemas = PAGES[0];
        const allowed = await openPage(page, schemas);
        test.skip(!allowed, "This role may not open Compliance Schemas");

        const find = page
            .getByRole("searchbox", { name: "Find schemas" })
            .or(page.getByPlaceholder("Find schemas"));
        await find.first().fill("zzz-no-schema-has-this-name-zzz");
        await expect(page.getByText("No compliance schemas match the filters.")).toBeVisible();
        await find.first().fill("");

        const create = page.getByRole("button", { name: "Create Schema" });
        const routes = await allowedApiRoutes(page);
        test.skip(!routes, "No allowed-routes answer for this role");
        if (!routeAllowed(routes!, "POST", "/compliance/schemas")) {
            // The control is shown only to a role the API lets create.
            await expect(create).toHaveCount(0);
            return;
        }
        await create.click();
        const dialog = page.getByRole("dialog");
        await expect(dialog.getByText("Create Schema").first()).toBeVisible();
        await expect(dialog.getByText("Schema Name")).toBeVisible();
        // Create is refused client-side for an empty name, and nothing is sent.
        const posts: string[] = [];
        page.on("request", (r) => {
            if (r.method() === "POST" && /\/compliance\/schemas/.test(r.url())) posts.push(r.url());
        });
        await dialog.getByRole("button", { name: "Create", exact: true }).click();
        await expect(dialog.getByRole("alert")).toContainText(/name/i);
        expect(posts).toHaveLength(0);
        await dialog.getByRole("button", { name: "Cancel" }).click();
        await expect(dialog).toBeHidden();
    });

    test("Compliance Schemas: a system schema opens read-only", async ({ page }) => {
        const allowed = await openPage(page, PAGES[0]);
        test.skip(!allowed, "This role may not open Compliance Schemas");
        const systemRow = page.getByRole("row").filter({ hasText: "System" }).first();
        test.skip((await systemRow.count()) === 0, "No system schema is registered here");

        await systemRow.getByRole("button").first().click();
        const dialog = page.getByRole("dialog");
        await expect(dialog.getByText("View Schema")).toBeVisible();
        await expect(
            dialog.getByText("This schema is registered by the system; only the system updates it.")
        ).toBeVisible();
        await expect(dialog.getByRole("button", { name: "Update", exact: true })).toHaveCount(0);
        await dialog.getByRole("button", { name: "Close" }).click();
        await expect(dialog).toBeHidden();
    });

    test("a database's Compliance overview renders its binding area and asset listing", async ({
        page,
    }) => {
        await gotoFresh(page, "/#/databases/");
        await expect(page.getByRole("button", { name: /^Create / })).toBeVisible({
            timeout: 60_000,
        });
        const api = await apiCaller(page);
        test.skip(!api, "No API context");
        const databases = itemsOf((await api!.get("/database")).body);
        test.skip(databases.length === 0, "No database in this environment");
        const databaseId: string = databases[0].databaseId;

        const consoleErrors = watchConsoleErrors(page);
        await gotoFresh(page, `/#/databases/${databaseId}/compliance`);
        const noAccess = page.getByTestId("compliance-no-access");
        const binding = page.getByText(/^(Schema: .+|No compliance schema bound)$/);
        await expect(binding.or(noAccess).first()).toBeVisible({ timeout: 60_000 });
        if (await noAccess.isVisible()) {
            // A role the API refuses the overview sees the explanation, never a partial page. The page
            // reads the listing for its database.
            const routes = await allowedApiRoutes(page, { databaseId });
            if (routes) {
                expect(routeAllowed(routes, "GET", "/compliance/state/{databaseId}")).toBe(false);
            }
            return;
        }
        await expect(page.getByRole("link", { name: "Databases" }).first()).toBeVisible();
        await expectTableRendered(page, /no .*(found|to display|tracked)/i);
        expect(consoleErrors, consoleErrors.join("\n")).toEqual([]);
    });
});
