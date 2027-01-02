/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { test, expect } from "@playwright/test";
import {
    collectPageErrors,
    expectTableRendered,
    facet,
    gotoOrchestration,
    tableRows,
} from "./support/fixtures";

/**
 * Workflow execution queue (#3000) on the Executions board. Environment-agnostic: it creates nothing.
 *
 * The status filter always offers Queued. A deployment with queued runs (the queue on and more launches than
 * its cap, for example during the reviewer's cap-5 smoke) also gets the row checks: every row the Queued filter
 * returns shows the Queued badge, and its actions offer Abort when the API allows the abort route. With no
 * queued run in the window those cases skip with the reason.
 */

test.describe("Executions board: queued runs", () => {
    test.beforeEach(async ({ page }) => {
        await gotoOrchestration(page, "executions", /Executions/i);
    });

    test("the status filter offers Queued", async ({ page }) => {
        await expect(facet(page, "Filter by status").locator('option[value="QUEUED"]')).toHaveCount(
            1
        );
    });

    test("a queued run shows the Queued badge and offers Abort", async ({ page }) => {
        const errors = collectPageErrors(page);
        await expectTableRendered(page);
        await facet(page, "Filter by status").selectOption("QUEUED");
        // Count only once the filtered list has loaded: counting at once found no row and skipped the case
        // even with queued runs on the board.
        const rows = tableRows(page);
        await expect(page.getByText("Loading executions")).toHaveCount(0, { timeout: 60_000 });
        await expect(
            rows
                .first()
                .or(page.getByText(/^No executions (found|to show)/))
                .first()
        ).toBeVisible({ timeout: 60_000 });
        const count = await rows.count();
        test.skip(count === 0, "No queued executions in this environment");
        // The badge alone: a bare text match also finds the badge's own label span and any other "Queued" text in
        // the row, which strict mode refuses.
        await expect(rows.first().getByTestId("execution-status-badge")).toHaveText("Queued");
        await rows.first().getByLabel("Execution actions").click();
        const abort = page.getByRole("menuitem", { name: "Abort" });
        // The entry is shown only when the API allowed the abort route for this user.
        if ((await abort.count()) > 0) {
            await expect(abort).not.toHaveAttribute("aria-disabled", "true");
        }
        await page.keyboard.press("Escape");
        expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
    });
});
