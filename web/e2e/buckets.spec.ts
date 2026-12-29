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
 * - the first run-time row with an action that may be chosen: each such action opens its dialog, named by
 *   its title as written, the Delete dialog asks for the bucket name, and Escape closes it and returns
 *   focus to the row's actions button. Opening a dialog only reads (Validate, Access policy and Enable
 *   read the registration); nothing is confirmed;
 * - the look: light and dark without console errors, no sideways scroll of the page or the table at
 *   the phone, tablet, laptop and desktop widths, the layout the content width chooses, and in it the
 *   measured layout: the compact table's Bucket column takes the room the others leave, a card lays its
 *   values in four columns from 720 px of list width and in two below with each label on one line, and
 *   the stacked toolbar shows its two filters in two equal halves;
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
import {
    BUCKET_CARD_FOUR_COLUMNS_FROM_PX,
    BUCKET_CARD_LAYOUT_BELOW_PX,
    BUCKET_COMPACT_TABLE_BELOW_PX,
    BUCKET_LISTING_PAGE_SIZE,
    DIALOG_TEXT,
} from "../src/features/buckets/constants";

const ROUTE = "/#/buckets/";
const HEADING = "Bucket Management";
const READ_ONLY = "Run-time bucket registration is not turned on for this deployment";
const CONFIGURATION_ROW = "Defined in the deployment configuration";
const EMPTY = "No bucket registration is visible to your role.";

/**
 * The row actions, the per-row permission each needs, the route the page checks for it and the title of
 * the dialog it opens (its accessible name).
 */
const ROW_ACTIONS: {
    label: string;
    permission: string;
    method: string;
    path: string;
    title: (location: string) => string;
}[] = [
    {
        label: "Edit settings",
        permission: "update",
        method: "PUT",
        path: "/buckets/{bucketId}",
        title: DIALOG_TEXT.editTitle,
    },
    {
        label: "Validate",
        permission: "validate",
        method: "POST",
        path: "/buckets/{bucketId}/validate",
        title: DIALOG_TEXT.validateTitle,
    },
    {
        label: "Access policy",
        permission: "accessPolicy",
        method: "GET",
        path: "/buckets/{bucketId}/accessPolicy",
        title: DIALOG_TEXT.policyTitle,
    },
    {
        label: "Enable",
        permission: "update",
        method: "PUT",
        path: "/buckets/{bucketId}",
        title: DIALOG_TEXT.enableTitle,
    },
    {
        label: "Disable",
        permission: "update",
        method: "PUT",
        path: "/buckets/{bucketId}",
        title: DIALOG_TEXT.disableTitle,
    },
    {
        label: "Delete",
        permission: "delete",
        method: "DELETE",
        path: "/buckets/{bucketId}",
        title: DIALOG_TEXT.deleteTitle,
    },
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
    // The page's own page size, so the first page compared is the one the page shows.
    const answer = await api.get(`/buckets?showInactive=true&pageSize=${BUCKET_LISTING_PAGE_SIZE}`);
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

    // The list: every row the API answered (the first 20), or the empty state. The count of the first
    // page follows the title in parentheses, `+` while more pages remain, as on the other list pages;
    // none without rows.
    const counter = page.getByTestId("bucket-counter");
    if (rows.length === 0) {
        await expect(page.getByTestId("bucket-empty")).toContainText(EMPTY);
        await expect(counter).toHaveCount(0);
    } else {
        const list = page.getByTestId("bucket-table");
        for (const row of rows.slice(0, 20)) {
            await expect(list.getByText(row.bucketName, { exact: true }).first()).toBeVisible();
        }
        await expect(counter).toHaveText(new RegExp(`^\\s*\\(${rows.length}\\+?\\)$`));
        await expect(page.getByRole("heading", { level: 1 })).toHaveAccessibleName(
            new RegExp(`^${HEADING} \\(${rows.length}\\+?\\)$`)
        );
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

/**
 * Opens each action of the first run-time row that may be chosen (offered and not greyed), checks its
 * dialog's name and, for Delete, its confirmation, and closes it with Escape (Rule 2: nothing is confirmed).
 * Focus returns to the row's actions button each time.
 */
async function checkDialogs(page: Page, who: string): Promise<void> {
    test.skip(!(await openList(page)), `${who} may not open ${ROUTE}`);
    test.skip(!(await runtimeOn(page)), "Run-time bucket registration is off on this deployment");
    const rows = (await listedRows(page)).filter(isRuntime);
    for (const row of rows.slice(0, 10)) {
        const location = locationOf(row);
        const trigger = page.getByRole("button", { name: `Actions for ${location}`, exact: true });
        if ((await trigger.count()) === 0) continue;
        await trigger.focus();
        await page.keyboard.press("Enter");
        await expect(page.getByRole("menuitem").first()).toBeVisible();
        const choosable: string[] = [];
        for (const item of await page.getByRole("menuitem").all()) {
            if ((await item.getAttribute("aria-disabled")) !== "true") {
                choosable.push(((await item.textContent()) ?? "").trim());
            }
        }
        await page.keyboard.press("Escape");
        await expect(page.getByRole("menuitem")).toHaveCount(0);
        if (choosable.length === 0) continue;

        for (const label of choosable) {
            const action = ROW_ACTIONS.find((candidate) => candidate.label === label);
            expect(action, `${who}: ${label} is a known action`).toBeDefined();
            await trigger.focus();
            await page.keyboard.press("Enter");
            await page.getByRole("menuitem", { name: label, exact: true }).click();
            const dialog = page.getByRole("dialog");
            await expect(dialog, `${who}: ${label}`).toBeVisible();
            await expect(dialog).toHaveAccessibleName(action!.title(location));
            if (label === "Delete") {
                await expect(dialog.getByTestId("delete-bucket-outcome")).toBeVisible();
                await expect(dialog.getByLabel(`Type ${row.bucketName} to confirm`)).toBeVisible();
                await expect(dialog.getByTestId("confirm-delete-bucket-button")).toHaveAttribute(
                    "aria-disabled",
                    "true"
                );
            }
            if (label === "Validate") await checkReportRows(dialog, `${who}: ${location}`);
            await page.keyboard.press("Escape");
            await expect(page.getByRole("dialog")).toHaveCount(0);
            await expect(trigger, `${who}: focus back after ${label}`).toBeFocused();
        }
        return;
    }
    test.skip(true, "No run-time registration with an action this role may choose");
}

/** Where the report shows checks and the dialog is at least `sm` wide: name, pill and reason on one row. */
async function checkReportRows(dialog: ReturnType<Page["getByRole"]>, what: string): Promise<void> {
    const rows = dialog.getByTestId("validation-check");
    if ((await rows.count()) === 0) return;
    const boxes = await rows.first().evaluate((row) => {
        const parts = Array.from(row.children).map((part) => part.getBoundingClientRect());
        return { width: row.getBoundingClientRect().width, parts };
    });
    if (boxes.width < 640) return;
    const [name, pill, reason] = boxes.parts;
    // The three share a row: each starts above where the others end.
    for (const [a, b] of [
        [name, pill],
        [name, reason],
    ]) {
        expect(a.top < b.bottom && b.top < a.bottom, `${what}: one row`).toBe(true);
    }
}

/** The measured layout of the band the page chose (what jsdom cannot show). */
async function checkBandLayout(page: Page, layout: string | null, what: string): Promise<void> {
    if (layout === "compact") {
        const widths = await page.getByRole("table", { name: "Buckets" }).evaluate((table) =>
            Array.from(table.querySelectorAll("thead th")).map((head) => ({
                name: head.textContent?.trim() ?? "",
                width: head.getBoundingClientRect().width,
            }))
        );
        const bucket = widths.find((head) => head.name.startsWith("Bucket"));
        expect(bucket, `${what}: the Bucket column`).toBeDefined();
        for (const head of widths) {
            if (head !== bucket) {
                expect(bucket!.width, `${what}: Bucket wider than ${head.name}`).toBeGreaterThan(
                    head.width
                );
            }
        }
    }
    if (layout === "cards") {
        const card = await page.getByRole("list", { name: "Buckets" }).evaluate((list) => {
            const first = list.querySelector("li");
            const labels = Array.from(first?.querySelectorAll("dt") ?? []).map((label) => {
                const box = label.getBoundingClientRect();
                return {
                    top: Math.round(box.top),
                    height: box.height,
                    lineHeight: parseFloat(getComputedStyle(label).lineHeight) || 16,
                };
            });
            return { listWidth: list.getBoundingClientRect().width, labels };
        });
        expect(card.labels.length, `${what}: four values`).toBe(4);
        const rowsOfValues = new Set(card.labels.map((label) => label.top)).size;
        const expected = card.listWidth >= BUCKET_CARD_FOUR_COLUMNS_FROM_PX ? 1 : 2;
        expect(rowsOfValues, `${what}: rows of values at ${card.listWidth}px`).toBe(expected);
        for (const label of card.labels) {
            expect(label.height, `${what}: a label on one line`).toBeLessThan(
                label.lineHeight * 1.5
            );
        }
        const filters = await page.getByTestId("bucket-filters").evaluate((holder) =>
            Array.from(holder.querySelectorAll("select")).map((select) => {
                const box = select.getBoundingClientRect();
                return { width: box.width, top: Math.round(box.top) };
            })
        );
        expect(filters.length, `${what}: two filters`).toBe(2);
        expect(Math.abs(filters[0].width - filters[1].width), `${what}: equal halves`).toBeLessThan(
            2
        );
        expect(filters[0].top, `${what}: the filters on one row`).toBe(filters[1].top);
    }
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

    test("opens each action's dialog of a run-time row, named by its title, and returns focus", async ({
        page,
    }) => {
        await checkDialogs(page, "the signed-in user");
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
                // The page's bands (features/buckets/constants.ts): cards below 920 px of content,
                // the table without its lower-priority columns below 1440 px, every column above.
                const expected =
                    band.width >= BUCKET_COMPACT_TABLE_BELOW_PX
                        ? "table"
                        : band.width >= BUCKET_CARD_LAYOUT_BELOW_PX
                        ? "compact"
                        : "cards";
                expect(band.layout, `${theme} at ${viewport.width}px`).toBe(expected);
                expect(band.tableOverflow, `${theme} at ${viewport.width}px: table`).toBe(0);
                await checkBandLayout(page, band.layout, `${theme} at ${viewport.width}px`);
            }
            expect(errors).toEqual([]);
        });
    }
});
