/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { expect, type Browser, type Locator, type Page } from "@playwright/test";
import { apiContext, pageAllowed, signInAs, gotoFresh } from "./fixtures";

/**
 * Shared helpers of the Admin - Auth specs (`auth.apikeys`, `auth.roles`, `auth.constraints`,
 * `auth.cognitousers`): authenticated API calls for set-up, clean-up and "the API still denies"
 * checks, a limited-role sign-in from the environment, and the list-page locators.
 *
 * Nothing here names a deployment, an account or a credential: the limited role's user comes from
 * `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` and the specs skip, with the reason, without it.
 */

/** A short unique suffix for data a spec creates (lower case, letters and digits only). */
export function uniqueSuffix(): string {
    return `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
}

/** One API answer: the status and the parsed JSON body (null when the body is not JSON). */
export interface ApiResult {
    status: number;
    body: any;
}

export interface ApiCaller {
    get(path: string): Promise<ApiResult>;
    post(path: string, data?: unknown): Promise<ApiResult>;
    put(path: string, data?: unknown): Promise<ApiResult>;
    del(path: string): Promise<ApiResult>;
}

/** Authenticated calls to the deployment's API as the page's signed-in user, or null without a session. */
export async function apiCaller(page: Page): Promise<ApiCaller | null> {
    const ctx = await apiContext(page);
    if (!ctx) return null;
    const headers = { Authorization: `Bearer ${ctx.token}` };
    const wrap = async (r: any): Promise<ApiResult> => ({
        status: r.status(),
        body: await r.json().catch(() => null),
    });
    return {
        get: async (path) => wrap(await page.request.get(`${ctx.base}${path}`, { headers })),
        post: async (path, data) =>
            wrap(await page.request.post(`${ctx.base}${path}`, { headers, data: data ?? {} })),
        put: async (path, data) =>
            wrap(await page.request.put(`${ctx.base}${path}`, { headers, data: data ?? {} })),
        del: async (path) => wrap(await page.request.delete(`${ctx.base}${path}`, { headers })),
    };
}

/** The items of a list answer, whichever envelope the route uses (`message.Items`, `Items`, `users`, a bare array). */
export function itemsOf(body: any): any[] {
    const b = body?.message ?? body ?? {};
    const items = b?.Items ?? b?.items ?? b?.users ?? b;
    return Array.isArray(items) ? items : [];
}

/** The limited role's credentials from the environment, or null when they are not set. */
export function readonlyCredentials(): { username: string; password: string } | null {
    const username = process.env.E2E_READONLY_USERNAME;
    const password = process.env.E2E_READONLY_PASSWORD;
    return username && password ? { username, password } : null;
}

/**
 * Run `body` with a page signed in as the limited role, in its own browser context (closed after).
 * `baseURL` is the deployment the admin page is on.
 */
export async function asLimitedRole<T>(
    browser: Browser,
    baseURL: string,
    creds: { username: string; password: string },
    body: (page: Page) => Promise<T>
): Promise<T> {
    const context = await browser.newContext({
        baseURL,
        storageState: { cookies: [], origins: [] },
    });
    try {
        const page = await context.newPage();
        await signInAs(page, creds.username, creds.password);
        return await body(page);
    } finally {
        await context.close();
    }
}

/**
 * Open an Admin - Auth route as a new document and say whether the role may open it (false when the
 * app shows its "You do not have access to this page" panel).
 */
export async function openAuthPage(
    page: Page,
    route: string,
    heading: RegExp | string
): Promise<boolean> {
    await gotoFresh(page, route);
    return pageAllowed(page, heading);
}

/** A list row (table row) containing `text`. */
export function rowWith(page: Page, text: string): Locator {
    return page.getByRole("row").filter({ hasText: text });
}

/** Select the row containing `text` through its selection control (checkbox or radio). */
export async function selectRow(page: Page, text: string): Promise<void> {
    const row = rowWith(page, text).first();
    await expect(row).toBeVisible({ timeout: 45_000 });
    await row.getByRole("checkbox").or(row.getByRole("radio")).first().check();
}

/** The Cloudscape input inside a `data-testid` wrapper (the attribute lands on the wrapping element). */
export function field(scope: Page | Locator, testId: string): Locator {
    return scope.getByTestId(testId).locator("input, textarea").first();
}

/**
 * Collect API answers of status 400 or more whose URL no `expected` pattern matches. A spec that
 * provokes a denial on purpose lists it in `expected`; any other failed call fails the case.
 */
export function watchApiFailures(page: Page, expected: RegExp[] = []): string[] {
    const failures: string[] = [];
    page.on("response", (response) => {
        const status = response.status();
        if (status < 400) return;
        const url = response.url();
        if (!/\/(auth|roles|user|user-roles|database|buckets|api)\b/.test(new URL(url).pathname)) {
            return;
        }
        if (expected.some((re) => re.test(`${response.request().method()} ${url}`))) return;
        failures.push(`${status} ${response.request().method()} ${new URL(url).pathname}`);
    });
    return failures;
}

/** Tomorrow as YYYY/MM/DD (UTC), a date every API key mode accepts as an expiry. */
export function tomorrowSlash(): string {
    const d = new Date(Date.now() + 36 * 3600 * 1000);
    const pad = (n: number) => String(n).padStart(2, "0");
    return `${d.getUTCFullYear()}/${pad(d.getUTCMonth() + 1)}/${pad(d.getUTCDate())}`;
}
