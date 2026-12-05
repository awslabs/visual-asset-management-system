/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { Page } from "@playwright/test";

/** One route decision to withdraw from the list the API answers for the signed-in role. */
export interface DeniedRoute {
    method: string;
    /** The route template as the API lists it, e.g. `/database/{databaseId}/assets/{assetId}`. */
    path: string;
}

/**
 * Lets the real `GET /auth/routes/api/allowed` answer, then removes `method` on `path` from it, the
 * way a role without that route would see it. The page reads this list through `useAllowedRoutes`
 * (the only source of a control's enabled state), so a spec checks the control against a route
 * decision without needing a second role. The API still authorizes every call, and nothing here
 * changes what it would answer; call before navigating.
 *
 * A signed-in read-only or database-user role is covered by running the suite as that role: a
 * control then follows the real list and `denyApiRoutes` is not needed.
 */
export async function denyApiRoutes(page: Page, denied: DeniedRoute[]): Promise<void> {
    await page.route(/\/auth\/routes\/api\/allowed(\?.*)?$/, async (route) => {
        if (route.request().method() !== "GET") return route.fallback();
        const response = await route.fetch({ timeout: 45_000 });
        const body = await response.json().catch(() => null);
        const holder = body && typeof body === "object" && body.message ? body.message : body;
        if (!holder || !Array.isArray(holder.routes)) return route.fulfill({ response });
        const routes = holder.routes.map((entry: { path: string; methods: string[] }) => {
            const removed = denied
                .filter((d) => d.path === entry.path)
                .map((d) => d.method.toUpperCase());
            return removed.length
                ? {
                      ...entry,
                      methods: entry.methods.filter((m) => !removed.includes(m.toUpperCase())),
                  }
                : entry;
        });
        const patched = { ...holder, routes };
        await route.fulfill({
            response,
            json: body && body.message ? { ...body, message: patched } : patched,
        });
    });
}
