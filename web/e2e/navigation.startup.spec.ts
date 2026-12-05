/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Core spec: a route set while the app starts renders that route (#1640).
 *
 * The probe loads `/`, sets the hash about 300 ms later (while the shell is still starting) and
 * expects the route's page, never Home. It repeats, because the defect was a race and one pass
 * proves little. Data-independent and non-mutating: it only opens the Databases list.
 */

import { test, expect } from "@playwright/test";

const REPEATS = 20;

test.describe("Hash route set during start-up", () => {
    test(`renders the route in ${REPEATS} of ${REPEATS} cold loads`, async ({ page }) => {
        test.setTimeout(REPEATS * 60_000);
        const missed: number[] = [];
        for (let attempt = 1; attempt <= REPEATS; attempt++) {
            await page.goto("about:blank");
            await page.goto("/", { waitUntil: "commit" });
            await page.waitForTimeout(300);
            await page.evaluate(() => {
                window.location.hash = "#/databases/";
            });
            const heading = page.getByRole("heading", { level: 1, name: /Databases|Projects/i });
            try {
                await expect(heading.first()).toBeVisible({ timeout: 60_000 });
            } catch {
                missed.push(attempt);
            }
        }
        expect(missed, `cold loads that stayed off the route: ${missed.join(", ")}`).toEqual([]);
    });
});
