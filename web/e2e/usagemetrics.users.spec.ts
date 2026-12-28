/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Role cases for usage metrics and favorites (#3103), driven through the UI as other users: what the
 * star and the usage block show for each role, and the real 409 at the favorites cap.
 *
 * Users come from a JSON file (`E2E_USER_CREDS`, an object of user name to password, never printed);
 * the user for each case is named by `E2E_USER_*` variables, so the spec hardcodes no account. A case
 * skips with the reason when its user is not in the file or the seed is absent. The cap case needs a
 * user whose favorites counter already stands at the cap (`E2E_CAP_USER`).
 */

import { expect, test, type Page } from "@playwright/test";
import fs from "fs";
import { apiContext, signInAs, viewerSamples } from "./support/fixtures";

function creds(): Record<string, string> {
    const path = process.env.E2E_USER_CREDS;
    if (!path) return {};
    try {
        return JSON.parse(fs.readFileSync(path, "utf8"));
    } catch {
        return {};
    }
}

const ROLE_CASES: { env: string; label: string }[] = [
    { env: "E2E_USER_READONLY", label: "global read-only template" },
    { env: "E2E_USER_DBUSER", label: "database user template" },
    { env: "E2E_USER_NEW_DBRO", label: "current database read-only template" },
    { env: "E2E_USER_NEW_GLOBALRO", label: "current global read-only template" },
];

async function observe(page: Page, databaseId: string, assetId: string) {
    const calls: Record<string, number[]> = {};
    page.on("response", (r) => {
        const m = r.url().match(/\/(metrics|favorite|listFiles)(\?|$)/);
        if (m) (calls[m[1]] ??= []).push(r.status());
    });
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(String(e.message).slice(0, 120)));
    await page.goto(`/#/databases/${databaseId}/assets/${assetId}`, {
        waitUntil: "domcontentloaded",
    });
    await page
        .getByRole("heading", { level: 2 })
        .first()
        .waitFor({ timeout: 45_000 })
        .catch(() => undefined);
    await page.waitForLoadState("networkidle").catch(() => undefined);
    await page.waitForTimeout(2_500);
    const star = page.getByTestId("favorite-star");
    return {
        calls,
        errors,
        star: (await star.count())
            ? (await star.isDisabled())
                ? "disabled"
                : "enabled"
            : "absent",
        usagePanel: (await page.getByTestId("asset-usage-panel").count()) > 0,
        usageUnavailable: (await page.getByTestId("usage-unavailable").count()) > 0,
        apiError: (await page.getByText(/API Error|Asset Information Unavailable/i).count()) > 0,
        zeroAsUnknown: (await page.getByTestId("favorite-count").allInnerTexts()).join("|"),
    };
}

test.describe("Usage metrics: other roles through the UI", () => {
    const seed = viewerSamples();
    test.skip(!seed, "E2E_VIEWER_SAMPLES is not set");

    for (const c of ROLE_CASES) {
        test(`${c.label}: star and usage follow the API's answer`, async ({ browser, baseURL }) => {
            const name = process.env[c.env];
            const password = name ? creds()[name] : undefined;
            test.skip(!name || !password, `${c.env} names no user in E2E_USER_CREDS`);
            const context = await browser.newContext({
                baseURL,
                storageState: { cookies: [], origins: [] },
            });
            const page = await context.newPage();
            try {
                await signInAs(page, name!, password!);
                const seen = await observe(page, seed!.databaseId, seed!.assetId);
                test.info().annotations.push({
                    type: "observed",
                    description: JSON.stringify(seen),
                });
                fs.appendFileSync(
                    process.env.E2E_USERS_OUT ?? "/dev/null",
                    JSON.stringify({ case: c.label, ...seen }) + "\n"
                );
                // The UI shows what the API allowed: a star only when the favorite routes answered,
                // never a made-up zero when metrics were refused.
                if (seen.calls.metrics?.some((s) => s >= 400)) {
                    expect(seen.usagePanel).toBe(false);
                    expect(seen.zeroAsUnknown).not.toMatch(/(^|\|)0(\||$)/);
                }
                if (seen.star !== "absent")
                    expect(seen.usagePanel || seen.usageUnavailable).toBe(true);
                expect(seen.errors).toEqual([]);
            } finally {
                await context.close();
            }
        });
    }

    test("a user at the favorites cap gets the API's refusal in a toast and the star rolls back", async ({
        browser,
        baseURL,
    }) => {
        const name = process.env.E2E_CAP_USER;
        const password = name ? creds()[name] : undefined;
        test.skip(!name || !password, "E2E_CAP_USER names no user in E2E_USER_CREDS");
        const context = await browser.newContext({
            baseURL,
            storageState: { cookies: [], origins: [] },
        });
        const page = await context.newPage();
        try {
            await signInAs(page, name!, password!);
            await page.goto(`/#/databases/${seed!.databaseId}/assets/${seed!.assetId}`, {
                waitUntil: "domcontentloaded",
            });
            const star = page.getByTestId("favorite-star");
            await expect(star).toBeEnabled({ timeout: 45_000 });
            await expect(star).toHaveAttribute("aria-pressed", "false");
            const res = page.waitForResponse((r) => /\/favorite$/.test(r.url()));
            await star.click();
            expect((await res).status()).toBe(409);
            await expect(page.getByText("Favorite update failed")).toBeVisible();
            await expect(page.getByText(/limit of .* favorites/i)).toBeVisible();
            await expect(star).toHaveAttribute("aria-pressed", "false");
            await page.screenshot({
                path: process.env.E2E_CAP_SHOT ?? "/dev/null",
            });
            expect(await apiContext(page)).not.toBeNull();
        } finally {
            await context.close();
        }
    });
});
