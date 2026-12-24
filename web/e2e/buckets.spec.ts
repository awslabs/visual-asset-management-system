/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Core spec for the Bucket Management page (`#/buckets/`, Admin - Data). Read-only: it opens the page,
 * reads `GET /buckets?showInactive=true` and `GET /auth/routes/api/allowed` with the signed-in user's
 * token, opens row menus and dismisses them, and never registers, changes or deletes a registration.
 * It needs no particular bucket: a deployment with run-time registration on or off, with or without
 * run-time registrations, passes, and a role the web-route check refuses skips with the reason.
 *
 * Cases:
 * - the page opens from Admin - Data and lists every registration the API answers, or its empty state;
 * - without RUNTIMEBUCKETS it is read-only (the notice, no Register, no row action); with it, rows of
 *   the deployment configuration say so and offer no action, and Register is greyed with a reason
 *   exactly when the role's route listing refuses `POST /buckets/register`;
 * - each run-time row offers exactly the actions its `permissions` answer allows (the page decides no
 *   permission), and an offered action is greyed when the route listing refuses its route;
 * - the look: light and dark without console errors, no sideways scroll of the page or the table at
 *   the phone, tablet, laptop and desktop widths, and the layout the content width chooses;
 * - with `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD`, the same checks for that role (it may be
 *   refused the page).
 *
 * The mocked cases of every state, action and refusal stay in per-change specs; this file reads the
 * deployment as it is.
 */

import { test, expect, type Page } from "@playwright/test";
import {
    allowedApiRoutes,
    cachedFeaturesEnabled,
    expectNoPageOverflowX,
    routeAllowed,
    VIEWPORTS,
    watchConsoleErrors,
    type AllowedApiRoute,
} from "./support/fixtures";
import {
    apiCaller,
    asLimitedRole,
    itemsOf,
    openAuthPage,
    readonlyCredentials,
} from "./support/authAdminFixtures";

const ROUTE = "/#/buckets/";
const HEADING = "Bucket Management";
const READ_ONLY = "Run-time bucket registration is not turned on for this deployment";
const CONFIGURATION_ROW = "Defined in the deployment configuration";
const EMPTY = "No bucket registration is visible to your role.";

/** The row actions, the per-row permission each needs and the route the page checks for it. */
const ROW_ACTIONS: { label: string; permission: string; method: string; path: string }[] = [
    { label: "Edit settings", permission: "update", method: "PUT", path: "/buckets/{bucketId}" },
    {
        label: "Validate",
        permission: "validate",
        method: "POST",
        path: "/buckets/{bucketId}/validate",
    },
    {
        label: "Access policy",
        permission: "accessPolicy",
        method: "GET",
        path: "/buckets/{bucketId}/accessPolicy",
    },
    { label: "Enable", permission: "update", method: "PUT", path: "/buckets/{bucketId}" },
    { label: "Disable", permission: "update", method: "PUT", path: "/buckets/{bucketId}" },
    { label: "Delete", permission: "delete", method: "DELETE", path: "/buckets/{bucketId}" },
];

interface ListedRow {
    bucketId: string;
    bucketName: string;
    baseAssetsPrefix?: string;
    source?: string;
    status?: string;
    permissions?: Record<string, unknown> | null;
}

/** The location the page names a row by (`Actions for <bucket>/<prefix>`). */
const locationOf = (row: ListedRow) =>
    `${row.bucketName}/${
        row.baseAssetsPrefix && row.baseAssetsPrefix !== "/" ? row.baseAssetsPrefix : ""
    }`;

const isRuntime = (row: ListedRow) => row.source === "runtime";

/** The page's first page of rows, as the API answers them for this role (read-only). */
async function listedRows(page: Page): Promise<ListedRow[]> {
    const api = await apiCaller(page);
    if (!api) return [];
    const answer = await api.get("/buckets?showInactive=true&pageSize=100");
    expect(answer.status, "GET /buckets?showInactive=true").toBe(200);
    return itemsOf(answer.body) as ListedRow[];
}

async function runtimeOn(page: Page): Promise<boolean> {
    return (await cachedFeaturesEnabled(page)).includes("RUNTIMEBUCKETS");
}

/** Opens the page and waits for its list (rows, the empty state or the load error). */
async function openList(page: Page): Promise<boolean> {
    if (!(await openAuthPage(page, ROUTE, HEADING))) return false;
    await expect(
        page
            .getByTestId("bucket-table")
            .or(page.getByTestId("bucket-empty"))
            .or(page.getByTestId("bucket-load-error"))
    ).toBeVisible({ timeout: 60_000 });
    return true;
}

/** The checks every role gets: the list, the switch state, Register and each row's actions. */
async function checkPage(page: Page, who: string): Promise<void> {
    const errors = watchConsoleErrors(page);
    test.skip(!(await openList(page)), `${who} may not open ${ROUTE}`);
    await expect(page.getByTestId("bucket-load-error")).toHaveCount(0);
    const rows = await listedRows(page);
    const routes: AllowedApiRoute[] = (await allowedApiRoutes(page)) ?? [];

    // The list: every row the API answered (the first 20), or the empty state.
    if (rows.length === 0) {
        await expect(page.getByTestId("bucket-empty")).toContainText(EMPTY);
    } else {
        const list = page.getByTestId("bucket-table");
        for (const row of rows.slice(0, 20)) {
            await expect(list.getByText(row.bucketName, { exact: true }).first()).toBeVisible();
        }
    }

    // The switch state.
    if (!(await runtimeOn(page))) {
        await expect(page.getByTestId("bucket-read-only")).toContainText(READ_ONLY);
        await expect(page.getByTestId("register-bucket-button")).toHaveCount(0);
        await expect(page.getByRole("button", { name: /^Actions for / })).toHaveCount(0);
        expect(errors, `${who}: console`).toEqual([]);
        return;
    }
    await expect(page.getByTestId("bucket-read-only")).toHaveCount(0);
    const register = page.getByTestId("register-bucket-button");
    await expect(register).toBeVisible();
    const mayRegister = routeAllowed(routes, "POST", "/buckets/register");
    if (mayRegister) await expect(register).not.toHaveAttribute("aria-disabled", "true");
    else await expect(register).toHaveAttribute("aria-disabled", "true");

    // Configuration rows: read-only, said so.
    if (rows.some((row) => !isRuntime(row))) {
        await expect(page.getByText(CONFIGURATION_ROW).first()).toBeVisible();
    }

    // Run-time rows: exactly the actions the row's permissions allow; greyed where the route is refused.
    for (const row of rows.filter(isRuntime).slice(0, 10)) {
        const label = `Actions for ${locationOf(row)}`;
        const expected = ROW_ACTIONS.filter(
            (action) => row.permissions?.[action.permission] === true
        );
        const trigger = page.getByRole("button", { name: label, exact: true });
        if (expected.length === 0) {
            await expect(trigger, `${who}: ${label} offers no action`).toHaveCount(0);
            continue;
        }
        await trigger.focus();
        await page.keyboard.press("Enter");
        const items = page.getByRole("menuitem");
        await expect(items.first()).toBeVisible();
        expect(await items.allTextContents(), `${who}: ${label}`).toEqual(
            expected.map((action) => action.label)
        );
        for (const action of expected) {
            const item = page.getByRole("menuitem", { name: action.label, exact: true });
            if (!routeAllowed(routes, action.method, action.path)) {
                await expect(item, `${who}: ${label} ${action.label}`).toHaveAttribute(
                    "aria-disabled",
                    "true"
                );
            }
        }
        await page.keyboard.press("Escape");
        await expect(page.getByRole("menuitem")).toHaveCount(0);
    }
    expect(errors, `${who}: console`).toEqual([]);
}

test.describe("Bucket Management", () => {
    test("opens from Admin - Data", async ({ page }) => {
        test.skip(!(await openList(page)), `The role may not open ${ROUTE}`);
        await expect(page.getByRole("link", { name: HEADING })).toBeVisible();
        await expect(page.getByRole("heading", { level: 1, name: HEADING })).toBeVisible();
    });

    test("lists what the API answers and offers only what the API allows", async ({ page }) => {
        await checkPage(page, "the signed-in user");
    });

    test("the limited role: the same checks for its own answers", async ({ browser, baseURL }) => {
        const creds = readonlyCredentials();
        test.skip(!creds, "Set E2E_READONLY_USERNAME / E2E_READONLY_PASSWORD");
        await asLimitedRole(browser, baseURL!, creds!, (page) =>
            checkPage(page, "the limited role")
        );
    });
});

test.describe("Bucket Management: look", () => {
    for (const theme of ["light", "dark"] as const) {
        test(`fits every width without a sideways scroll: ${theme}`, async ({ page }) => {
            const errors = watchConsoleErrors(page);
            await page.addInitScript((value) => {
                try {
                    localStorage.setItem("vams-theme-preference", value);
                } catch {
                    // about:blank, opened first by the page helper, has no storage.
                }
            }, theme);
            for (const viewport of [
                VIEWPORTS.desktop,
                VIEWPORTS.laptop,
                VIEWPORTS.tablet,
                VIEWPORTS.phone,
            ]) {
                await page.setViewportSize(viewport);
                test.skip(!(await openList(page)), `The role may not open ${ROUTE}`);
                await expectNoPageOverflowX(page, `${theme} at ${viewport.width}px`);
                const list = page.getByTestId("bucket-table");
                if ((await list.count()) === 0) continue;
                const band = await list.evaluate((holder) => {
                    const scroller = holder.querySelector<HTMLElement>(".overflow-x-auto");
                    return {
                        layout: holder.getAttribute("data-layout"),
                        width: holder.getBoundingClientRect().width,
                        tableOverflow: scroller ? scroller.scrollWidth - scroller.clientWidth : 0,
                    };
                });
                // The page's bands (features/buckets/constants.ts): cards below 960 px of content,
                // the table without its lower-priority columns below 1440 px, every column above.
                const expected =
                    band.width >= 1440 ? "table" : band.width >= 960 ? "compact" : "cards";
                expect(band.layout, `${theme} at ${viewport.width}px`).toBe(expected);
                expect(band.tableOverflow, `${theme} at ${viewport.width}px: table`).toBe(0);
            }
            expect(errors).toEqual([]);
        });
    }
});
