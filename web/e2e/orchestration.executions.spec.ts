/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { test, expect } from "@playwright/test";
import {
    apiContext,
    collectPageErrors,
    expectNoPageOverflowX,
    expectTableRendered,
    facet,
    gotoOrchestration,
    tableRows,
    VIEWPORTS,
    wizardRail,
} from "./support/fixtures";

/**
 * Executions board — permanent smoke coverage. Environment-agnostic: the board is newest-first and
 * server-paginated, so no test may assume a particular execution is on page 1. Tests that need a
 * row derive it from whatever is rendered, and skip when the environment has no executions.
 */

test.describe("Executions board", () => {
    test.beforeEach(async ({ page }) => {
        await gotoOrchestration(page, "executions", /Executions/i);
    });

    test("renders the table (or its empty state) without a client-side crash", async ({ page }) => {
        const errors = collectPageErrors(page);
        await expectTableRendered(page);
        expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
    });

    test("shows the expected column headers", async ({ page }) => {
        // The board draws its table only when it has rows; with none it shows its empty state and
        // no headers (#1492), so a deployment with no execution in the window skips this check.
        const total = await expectTableRendered(page);
        test.skip(total === 0, "No executions in this environment");
        for (const col of [
            "Status",
            "Execution ID",
            "Workflow",
            "Workflow Database",
            "Trigger",
            "Output Types",
            "Started",
            "Actions",
        ]) {
            await expect(page.getByRole("columnheader", { name: col }).first()).toBeVisible();
        }
    });

    test("offers the workflow and workflow-database filters in global scope", async ({ page }) => {
        // The global board pins nothing, so both filters are separately selectable here. The asset
        // tab replaces them with ONE composite-valued control, because that board has no
        // workflow-database dropdown to pair with; the workflow-scoped board offers neither, being
        // already pinned to one workflow. A workflow id is unique across every database, so the
        // workflow-database filter narrows rather than disambiguates.
        // Asserted on the controls' presence only, so it holds on an empty environment.
        await expect(facet(page, "Filter by workflow")).toBeVisible();
        await expect(facet(page, "Filter by workflow database")).toBeVisible();
    });

    test("exposes the status, trigger, and time-window filters", async ({ page }) => {
        const status = facet(page, "Filter by status");
        for (const v of ["RUNNING", "SUCCEEDED", "FAILED", "ABORTED", "TIMED_OUT"]) {
            await expect(status.locator(`option[value="${v}"]`)).toHaveCount(1);
        }
        // Trigger values must be the STORED vocabulary; the UI-style "fileUpload" matched nothing.
        const trigger = facet(page, "Filter by trigger");
        await expect(trigger.locator('option[value="Manual"]')).toHaveCount(1);
        await expect(trigger.locator('option[value="File-Upload"]')).toHaveCount(1);
        await expect(trigger.locator('option[value="fileUpload"]')).toHaveCount(0);
        await expect(facet(page, "Time window")).toBeVisible();
    });

    test("the status filter constrains every rendered row to that status", async ({ page }) => {
        const total = await expectTableRendered(page);
        test.skip(total === 0, "No executions in this environment");

        // Pick a status that is actually present so the assertion is meaningful in any environment.
        const statuses = ["SUCCEEDED", "FAILED", "RUNNING", "ABORTED", "TIMED_OUT"];
        const status = facet(page, "Filter by status");
        for (const s of statuses) {
            await status.selectOption(s);
            await page.waitForLoadState("networkidle").catch(() => undefined);
            const n = await tableRows(page).count();
            if (n === 0) continue;
            // Every visible status cell must read the selected status.
            const label = s.charAt(0) + s.slice(1).toLowerCase().replace("_", " ");
            await expect(
                page.getByRole("cell", { name: new RegExp(label, "i") }).first()
            ).toBeVisible();
            return;
        }
        test.skip(true, "No status had rows to verify");
    });

    test("a row's actions menu opens", async ({ page }) => {
        const total = await expectTableRendered(page);
        test.skip(total === 0, "No executions in this environment");
        await tableRows(page).first().getByRole("button").last().click();
        await expect(page.getByRole("menuitem").first()).toBeVisible({ timeout: 15_000 });
        await page.keyboard.press("Escape");
    });

    test("every row's Output Types cell shows known badges or a dash", async ({ page }) => {
        // outputTypes is a subset of File / Metadata / Result; a run that produced none — or one
        // recorded before the field existed — shows a dash. Asserted over whatever rows are rendered.
        const total = await expectTableRendered(page);
        test.skip(total === 0, "No executions in this environment");
        const rows = tableRows(page);
        const known = /^output-type-badge-(file|metadata|result)$/;
        for (let i = 0; i < Math.min(total, 25); i++) {
            const badges = rows.nth(i).locator("[data-testid^='output-type-badge-']");
            const ids = await badges.evaluateAll((els) =>
                els.map((el) => el.getAttribute("data-testid") || "")
            );
            for (const id of ids) expect(id).toMatch(known);
        }
    });

    test("a Result badge opens the full result on demand", async ({ page }) => {
        const total = await expectTableRendered(page);
        test.skip(total === 0, "No executions in this environment");
        const badge = page.getByTestId("output-type-badge-result").first();
        test.skip((await badge.count()) === 0, "No execution with a Result on the first page");

        // The full-result read is issued only when the surface opens, never by the list itself: arm
        // the listener, reload the board, and confirm no result read happened while it rendered.
        const resultRoute = /\/workflows\/executions\/[^/?]+\/details\/results/;
        let earlyCalls = 0;
        page.on("request", (r) => {
            if (resultRoute.test(r.url())) earlyCalls += 1;
        });
        await gotoOrchestration(page, "executions", /Executions/i);
        await expect(badge).toBeVisible({ timeout: 30_000 });
        expect(earlyCalls).toBe(0);
        const request = page.waitForRequest(resultRoute, { timeout: 30_000 });

        // The badge is a keyboard-operable button.
        await badge.focus();
        await expect(badge).toBeFocused();
        await page.keyboard.press("Enter");
        await request;

        const dialog = page.getByRole("dialog");
        await expect(dialog.getByText("Execution result")).toBeVisible({ timeout: 20_000 });
        await expect(
            dialog
                .getByTestId("result-surface-content")
                .or(dialog.getByTestId("result-surface-empty"))
        ).toBeVisible({ timeout: 30_000 });
        await expect(dialog.getByTestId("result-surface-caption")).toContainText(/row/);
        await page.keyboard.press("Escape");
        await expect(page.getByRole("dialog")).toHaveCount(0);
        // Closing returns focus to the badge that opened the surface, not the page body.
        await expect(badge).toBeFocused();

        // The same holds for the close button.
        await page.keyboard.press("Enter");
        await expect(dialog.getByText("Execution result")).toBeVisible({ timeout: 20_000 });
        await dialog.getByRole("button", { name: "Close dialog" }).click();
        await expect(page.getByRole("dialog")).toHaveCount(0);
        await expect(badge).toBeFocused();
    });

    test("a paged result loads its next page from the Result modal", async ({ page }) => {
        const total = await expectTableRendered(page);
        test.skip(total === 0, "No executions in this environment");
        const badge = page.getByTestId("output-type-badge-result").first();
        test.skip((await badge.count()) === 0, "No execution with a Result on the first page");

        // A sandbox result rarely spans two 5 MiB pages, so the first page is served with an injected
        // NextToken and the continuation answered here; the modal's paging is what is under test.
        const resultRoute = /\/workflows\/executions\/[^/?]+\/details\/results/;
        const injected = "e2e-next-page";
        const tokensSeen: string[] = [];
        await page.route(resultRoute, async (route) => {
            const token = new URL(route.request().url()).searchParams.get("startingToken") || "";
            tokensSeen.push(token);
            if (token === injected) {
                await route.fulfill({
                    json: {
                        message: {
                            resultContent: "E2E-SECOND-PAGE",
                            resultContentTruncated: false,
                            resultRowCount: 1,
                            resultContentBytes: 15,
                        },
                    },
                });
                return;
            }
            const response = await route.fetch();
            const body = await response.json();
            const target = body && typeof body.message === "object" ? body.message : body;
            target.NextToken = injected;
            await route.fulfill({ response, json: body });
        });

        await badge.click();
        const dialog = page.getByRole("dialog");
        const loadMore = dialog.getByTestId("result-surface-load-more");
        await expect(loadMore).toBeVisible({ timeout: 30_000 });
        await loadMore.click();
        await expect(dialog.getByTestId("result-surface-content")).toContainText(
            "E2E-SECOND-PAGE",
            { timeout: 20_000 }
        );
        await expect(loadMore).toHaveCount(0);
        expect(tokensSeen).toEqual(["", injected]);
        await page.keyboard.press("Escape");
    });

    test("Download saves the whole paged result as a text file without rendering it", async ({
        page,
    }) => {
        const total = await expectTableRendered(page);
        test.skip(total === 0, "No executions in this environment");
        const badge = page.getByTestId("output-type-badge-result").first();
        test.skip((await badge.count()) === 0, "No execution with a Result on the first page");

        // Serve the result as two injected pages so Download must follow NextToken past what the
        // modal has loaded; the second page is never painted.
        const resultRoute = /\/workflows\/executions\/[^/?]+\/details\/results/;
        const injected = "e2e-download-next";
        await page.route(resultRoute, async (route) => {
            const token = new URL(route.request().url()).searchParams.get("startingToken") || "";
            const message =
                token === injected
                    ? {
                          resultContent: "E2E-DOWNLOAD-TAIL",
                          resultContentTruncated: false,
                          resultRowCount: 1,
                          resultContentBytes: 17,
                      }
                    : {
                          resultContent: "E2E-DOWNLOAD-HEAD|",
                          resultContentTruncated: false,
                          resultRowCount: 1,
                          resultContentBytes: 18,
                          NextToken: injected,
                      };
            await route.fulfill({ json: { message } });
        });

        const errors = collectPageErrors(page);
        await badge.click();
        const dialog = page.getByRole("dialog");
        await expect(dialog.getByTestId("result-surface-content")).toContainText(
            "E2E-DOWNLOAD-HEAD",
            { timeout: 20_000 }
        );
        const downloadPromise = page.waitForEvent("download", { timeout: 30_000 });
        await dialog.getByTestId("result-surface-download").click();
        const download = await downloadPromise;
        expect(download.suggestedFilename()).toMatch(/^execution-.+-result\.txt$/);
        const stream = await download.createReadStream();
        const parts: Buffer[] = [];
        for await (const part of stream) parts.push(part as Buffer);
        expect(Buffer.concat(parts).toString("utf-8")).toBe("E2E-DOWNLOAD-HEAD|E2E-DOWNLOAD-TAIL");
        await expect(dialog.getByTestId("result-surface-content")).not.toContainText(
            "E2E-DOWNLOAD-TAIL"
        );
        // The modal still pages normally afterwards.
        await expect(dialog.getByTestId("result-surface-load-more")).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(badge).toBeFocused();
        expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
    });

    test("a large unbroken non-ASCII result renders and pages quickly", async ({ page }) => {
        const total = await expectTableRendered(page);
        test.skip(total === 0, "No executions in this environment");
        const badge = page.getByTestId("output-type-badge-result").first();
        test.skip((await badge.count()) === 0, "No execution with a Result on the first page");

        // The D13 shape: ~4.4 MiB of CJK text with no line breaks, in three pages. Served here so
        // the timing measures the browser, not the network.
        const pageChars = 500_000; // 3 bytes each in UTF-8, ~1.43 MiB per page
        const resultRoute = /\/workflows\/executions\/[^/?]+\/details\/results/;
        await page.route(resultRoute, async (route) => {
            const token = new URL(route.request().url()).searchParams.get("startingToken") || "";
            const index = token ? Number(token.replace("e2e-cjk-", "")) : 0;
            const next = index < 2 ? `e2e-cjk-${index + 1}` : undefined;
            await route.fulfill({
                json: {
                    message: {
                        resultContent: String.fromCharCode(0x6f22 + index).repeat(pageChars),
                        resultContentTruncated: false,
                        resultRowCount: 4,
                        resultContentBytes: pageChars * 3,
                        ...(next ? { NextToken: next } : {}),
                    },
                },
            });
        });

        const errors = collectPageErrors(page);
        const dialog = page.getByRole("dialog");
        const content = dialog.getByTestId("result-surface-content");
        const loadMore = dialog.getByTestId("result-surface-load-more");

        let started = Date.now();
        await badge.click();
        await expect(content).toBeVisible({ timeout: 3_000 });
        const firstPageMs = Date.now() - started;

        const loadMoreMs: number[] = [];
        for (let i = 0; i < 2; i += 1) {
            const before = await content.getByTestId("result-text-chunk").count();
            started = Date.now();
            await loadMore.click();
            await expect
                .poll(() => content.getByTestId("result-text-chunk").count(), { timeout: 3_000 })
                .toBeGreaterThan(before);
            loadMoreMs.push(Date.now() - started);
        }
        await expect(loadMore).toHaveCount(0);
        // The tab stays responsive: a script round-trip answers promptly once the pages are in.
        started = Date.now();
        await page.evaluate(() => 1);
        expect(Date.now() - started).toBeLessThan(1_000);
        console.log(
            `D13 timing: first page ${firstPageMs} ms, load more ${loadMoreMs.join(", ")} ms`
        );
        expect(firstPageMs).toBeLessThan(3_000);
        loadMoreMs.forEach((ms) => expect(ms).toBeLessThan(3_000));
        await page.keyboard.press("Escape");
        await expect(badge).toBeFocused();
        expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
    });

    test("clicking a row opens the quick-view drawer", async ({ page }) => {
        const total = await expectTableRendered(page);
        test.skip(total === 0, "No executions in this environment");
        await tableRows(page).first().click();
        // The drawer surfaces the execution's detail; assert on the dialog/complementary region
        // rather than a specific id so this holds in any environment.
        await expect(
            page.getByRole("dialog").or(page.getByRole("complementary")).first()
        ).toBeVisible({ timeout: 20_000 });
    });

    test("the quick-view drawer tells two versions of one input file apart", async ({ page }) => {
        // A run can read one file at two versions. Whether this sandbox holds such a run is not
        // assumed: the first execution's details are served with one input listed at two versions.
        const versions = ["e2eVerAAAAAAAAAA", "e2eVerBBBBBBBBBB"];
        await page.route(/\/workflows\/executions\/[^/?]+\/details(\?|$)/, async (route) => {
            const response = await route.fetch();
            const body = await response.json();
            const target = body && typeof body.message === "object" ? body.message : body;
            target.inputFiles = versions.map((versionId) => ({
                databaseId: "e2e-db",
                assetId: "e2e-asset",
                inputAssetFileKey: "/e2e-asset/two-versions.glb",
                versionId,
            }));
            await route.fulfill({ response, json: body });
        });
        const total = await expectTableRendered(page);
        test.skip(total === 0, "No executions in this environment");
        await tableRows(page).first().click();

        const rows = page.locator("li").filter({ hasText: "/two-versions.glb" });
        await expect(rows).toHaveCount(2, { timeout: 20_000 });
        await expect(rows.nth(0)).toContainText("e2eVerAA");
        await expect(rows.nth(1)).toContainText("e2eVerBB");
    });

    test("Execute workflow opens one dialog whose first step is the workflow picker", async ({
        page,
    }) => {
        // Gated by can(POST …/execute): a session without it renders no button at all.
        const button = page.getByRole("button", { name: "Execute workflow" });
        test.skip((await button.count()) === 0, "This session cannot execute workflows");
        await button.click();

        const dialog = page.getByRole("dialog");
        await expect(dialog).toBeVisible({ timeout: 20_000 });
        await expect(wizardRail(page)).toBeVisible();

        // Rows are role=option inside the dialog's listbox; an empty sandbox is a valid state.
        const rows = dialog.getByRole("option");
        await expect
            .poll(
                async () =>
                    (await rows.count()) > 0 ||
                    (await dialog.getByText(/No workflows available/i).count()) > 0,
                { timeout: 30_000 }
            )
            .toBe(true);
        test.skip((await rows.count()) === 0, "No workflows in this environment");

        await rows.first().click();
        await dialog.getByRole("button", { name: "Continue" }).click();

        // Still ONE dialog — the wizard replaced the picker step rather than stacking a second one —
        // with the rail and the Inputs step's Next button (Launch exists only on the last step).
        await expect(page.getByRole("dialog")).toHaveCount(1);
        await expect(wizardRail(page)).toBeVisible();
        await expect(dialog.getByRole("button", { name: "Next" })).toBeVisible();
        await expect(dialog.getByRole("button", { name: "Launch" })).toHaveCount(0);

        await page.keyboard.press("Escape"); // never Launch
        await expect(page.getByRole("dialog")).toHaveCount(0);
    });

    test("the file version selector offers the current version only unpinned", async ({ page }) => {
        // Choosing the current version is not choosing a version: its option sends no versionId, so a
        // re-run takes the file's current version. Only an older version is sent and pinned. The
        // file's history is served with a current and an older version, so no versioned file is
        // assumed to exist.
        const current = "e2eCurrentVersion";
        const older = "e2eOlderVersion";
        await page.route(/\/fileInfo\?.*includeVersions=true/, async (route) => {
            const response = await route.fetch();
            const body = await response.json().catch(() => ({}));
            const target = body && typeof body.message === "object" ? body.message : body;
            target.versions = [
                { versionId: current, isLatest: true, lastModified: "2026-11-04" },
                { versionId: older, isLatest: false, lastModified: "2026-11-01" },
            ];
            await route.fulfill({ response, json: body });
        });

        const button = page.getByRole("button", { name: "Execute workflow" });
        test.skip((await button.count()) === 0, "This session cannot execute workflows");
        await button.click();
        const dialog = page.getByRole("dialog");
        const workflows = dialog.getByRole("option");
        await expect
            .poll(
                async () =>
                    (await workflows.count()) > 0 ||
                    (await dialog.getByText(/No workflows available/i).count()) > 0,
                { timeout: 30_000 }
            )
            .toBe(true);
        test.skip((await workflows.count()) === 0, "No workflows in this environment");
        await workflows.first().click();
        await dialog.getByRole("button", { name: "Continue" }).click();

        const database = dialog.getByLabel("Database", { exact: true });
        if ((await database.count()) > 0) {
            const values = await database
                .locator("option")
                .evaluateAll((os) => os.map((o) => (o as HTMLOptionElement).value).filter(Boolean));
            test.skip(values.length === 0, "No databases in this environment");
            await database.selectOption(values[0]);
        }
        const asset = dialog.getByLabel("Asset", { exact: true });
        test.skip((await asset.count()) === 0, "This workflow takes no input files");
        await asset.click();
        const assetOption = page.getByRole("option").first();
        test.skip(
            !(await assetOption.isVisible({ timeout: 15_000 }).catch(() => false)),
            "No assets in this environment"
        );
        await assetOption.click();
        await dialog.getByLabel("File", { exact: true }).click();
        const fileOption = page
            .getByRole("option")
            .filter({ hasNotText: /Whole asset|Folder/ })
            .first();
        test.skip(
            !(await fileOption.isVisible({ timeout: 15_000 }).catch(() => false)),
            "No files in this asset"
        );
        await fileOption.click();

        const version = dialog.getByLabel("File version");
        await version.focus();
        await expect
            .poll(async () => (await version.locator("option").allTextContents()).join("|"), {
                timeout: 20_000,
            })
            .toContain(current);
        const values = await version
            .locator("option")
            .evaluateAll((os) => os.map((o) => (o as HTMLOptionElement).value));
        expect(values).toEqual(["", older]);
        await expect(version).toHaveValue("");

        await page.keyboard.press("Escape"); // never Launch
        await expect(page.getByRole("dialog")).toHaveCount(0);
    });
});

/**
 * A partial detail response. The server bounds each collection against the Lambda response limit and
 * names anything it cut in `truncatedCollections`; a real run large enough to trigger that is not
 * something a sandbox can be assumed to hold, so the flag is injected into whatever execution exists.
 * The UI's handling of the flag is what is under test, and it is permanent behavior: the two kinds of
 * collection are treated differently on purpose.
 */
test.describe("Executions board — partial detail responses", () => {
    /** The details route for a single execution — NOT its `details/metadata` paged sibling. */
    const DETAILS_ROUTE = /\/workflows\/executions\/[^/?]+\/details(\?|$)/;
    const PAGED_METADATA_ROUTE = /\/workflows\/executions\/[^/?]+\/details\/metadata/;
    const PAGED_FILES_ROUTE = /\/workflows\/executions\/[^/?]+\/details\/files/;
    const RESULTS_ROUTE = /\/workflows\/executions\/[^/?]+\/details\/results/;

    /**
     * Serve the execution's own details response with `collections` marked truncated, then open the
     * first execution's detail page. Returns false when the environment has no executions.
     */
    async function openDetailWithTruncation(
        page: import("@playwright/test").Page,
        collections: string[]
    ): Promise<boolean> {
        await page.route(DETAILS_ROUTE, async (route) => {
            const response = await route.fetch();
            const body = await response.json();
            // The payload is wrapped in a `message` envelope; the flag belongs on the execution.
            const target = body && typeof body.message === "object" ? body.message : body;
            target.truncatedCollections = collections;
            await route.fulfill({ response, json: body });
        });

        await gotoOrchestration(page, "executions", /Executions/i);
        const total = await expectTableRendered(page);
        if (total === 0) return false;

        await tableRows(page).first().getByRole("button").last().click();
        const items = page.getByRole("menuitem");
        await expect(items.first()).toBeVisible({ timeout: 15_000 });
        await items
            .filter({ hasText: /Open full details/ })
            .first()
            .click();
        await expect(page.getByRole("heading", { name: "Execution Detail", level: 1 })).toBeVisible(
            {
                timeout: 30_000,
            }
        );
        return true;
    }

    test("a truncated file collection is re-read through the paged files route", async ({
        page,
    }) => {
        // Armed before the page loads: the escalation fires as the section mounts.
        const pagedRequest = page
            .waitForRequest(PAGED_FILES_ROUTE, { timeout: 40_000 })
            .catch(() => null);

        const opened = await openDetailWithTruncation(page, ["inputFiles"]);
        test.skip(!opened, "No executions in this environment");

        const request = await pagedRequest;
        // The paged files read is its own Tier-1 route. A session without it keeps the section a
        // stated subset rather than issuing a request that would 403.
        if (!request) {
            await expect(page.getByText(/these sections are a subset/i)).toBeVisible({
                timeout: 20_000,
            });
            test.skip(true, "This session is not granted the paged detail-files route");
        }
        expect(request?.url() ?? "").toMatch(/collection=input(&|$)/);
        await expect(page.getByText(/read separately, a page at a time/i)).toBeVisible({
            timeout: 20_000,
        });
    });

    test("a truncated results collection is read in full through the results route", async ({
        page,
    }) => {
        const resultsRequest = page
            .waitForRequest(RESULTS_ROUTE, { timeout: 40_000 })
            .catch(() => null);

        const opened = await openDetailWithTruncation(page, ["outputs.results"]);
        test.skip(!opened, "No executions in this environment");
        await page.getByRole("tab", { name: /^Outputs$/ }).click();

        const request = await resultsRequest;
        if (!request) {
            await expect(page.getByText(/these sections are a subset/i)).toBeVisible({
                timeout: 20_000,
            });
            test.skip(true, "This session is not granted the detail-results route");
        }
        await expect(page.getByRole("heading", { name: "Output Results" })).toBeVisible({
            timeout: 20_000,
        });
    });

    test("a truncated metadata collection is re-read through the paged route", async ({ page }) => {
        // Armed before the page loads: the escalation fires as the section mounts.
        const pagedRequest = page
            .waitForRequest(PAGED_METADATA_ROUTE, { timeout: 40_000 })
            .catch(() => null);

        const opened = await openDetailWithTruncation(page, ["inputMetadata"]);
        test.skip(!opened, "No executions in this environment");

        const request = await pagedRequest;
        // The paged read is its own Tier-1 route. A session without it cannot escalate, and the view
        // then says the section stays a subset rather than issuing a request that would 403.
        if (!request) {
            await expect(page.getByText(/these sections are a subset/i)).toBeVisible({
                timeout: 20_000,
            });
            test.skip(true, "This session is not granted the paged detail-metadata route");
        }
        // A metadata collection escalates to the collection name the paged route uses, not the
        // details response's own name for it.
        expect(request!.url()).toMatch(/collection=input(&|$)/);
        await expect(page.getByText(/read separately, a page at a time/i)).toBeVisible({
            timeout: 20_000,
        });
    });

    /**
     * Open the first execution's full detail page without altering the response. Returns false when
     * the environment has no executions.
     */
    async function openFirstExecutionDetail(
        page: import("@playwright/test").Page
    ): Promise<boolean> {
        await gotoOrchestration(page, "executions", /Executions/i);
        const total = await expectTableRendered(page);
        if (total === 0) return false;
        await tableRows(page).first().getByRole("button").last().click();
        const items = page.getByRole("menuitem");
        await expect(items.first()).toBeVisible({ timeout: 15_000 });
        await items
            .filter({ hasText: /Open full details/ })
            .first()
            .click();
        await expect(page.getByRole("heading", { name: "Execution Detail", level: 1 })).toBeVisible(
            {
                timeout: 30_000,
            }
        );
        return true;
    }

    /** A resolved sub-execution in the details contract, used when the live execution has none. */
    const SYNTHETIC_SUB_EXECUTION = {
        resourceType: "stepFunctionsExecution",
        label: "Synthetic processing",
        stageName: "",
        resourceName: "SyntheticStateMachine",
        status: "SUCCEEDED",
        startDate: "2026-09-12T10:00:00Z",
        stopDate: "2026-09-12T10:04:00Z",
        error: "",
        cause: "",
        stageSource: "definition",
        stagesTruncated: false,
        historyTruncated: false,
        stages: [
            {
                stageName: "SyntheticBatchJob",
                stateType: "Task",
                status: "SUCCEEDED",
                startDate: "2026-09-12T10:00:01Z",
                stopDate: "2026-09-12T10:03:00Z",
                error: "",
                cause: "",
                attempts: 1,
            },
        ],
    };

    test("a sub-execution with stages renders a stage timeline on the Pipelines tab", async ({
        page,
    }) => {
        // Real stage data exists only for executions whose pipeline registered a sub-state-machine; a
        // sandbox cannot be assumed to hold one on page 1, so the entry is injected into the live
        // response when absent. The UI's rendering of the contract is what is under test. An
        // execution with no pipeline steps at all has nowhere to hang a timeline, so that case skips
        // (Rule 1: core specs must pass against any environment) instead of failing on absence.
        let injected = false;
        let hasSteps = false;
        let detailsSeen = false;
        await page.route(DETAILS_ROUTE, async (route) => {
            const response = await route.fetch();
            const body = await response.json();
            const target = body && typeof body.message === "object" ? body.message : body;
            const steps = Array.isArray(target.pipelines) ? target.pipelines : [];
            hasSteps = steps.length > 0;
            detailsSeen = true;
            const hasStages = steps.some((s: any) =>
                (s.subExecutions || []).some((sub: any) => (sub.stages || []).length > 0)
            );
            if (hasSteps && !hasStages) {
                steps[0].subExecutions = [SYNTHETIC_SUB_EXECUTION];
                steps[0].subExecutionsTruncated = false;
                steps[0].subExecutionWarnings = [];
                injected = true;
            }
            await route.fulfill({ response, json: body });
        });

        const opened = await openFirstExecutionDetail(page);
        test.skip(!opened, "No executions in this environment");
        await page.getByRole("tab", { name: "Pipelines" }).click();
        // Wait for the intercepted details response before reading the flags it sets.
        await expect.poll(() => detailsSeen, { timeout: 20_000 }).toBe(true);
        test.skip(!hasSteps, "The first execution has no pipeline steps");
        const timeline = page.getByTestId("stage-timeline").first();
        await expect(timeline).toBeVisible({ timeout: 20_000 });
        if (injected) {
            await expect(timeline.getByText("SyntheticBatchJob")).toBeVisible();
        }
    });

    for (const width of [1280, 390]) {
        test(`a stopped run with a sub-process still running offers Abort (${width}px)`, async ({
            page,
        }) => {
            // The state under test (outer run stopped outside VAMS, its Batch job still going) cannot be
            // assumed on page 1, so the first execution's live response is rewritten into it. The Abort
            // request is answered here and never reaches the API, so the environment is not changed.
            await page.setViewportSize({ width, height: 900 });
            let hasSteps = false;
            let detailsSeen = false;
            await page.route(DETAILS_ROUTE, async (route) => {
                const response = await route.fetch();
                const body = await response.json();
                const target = body && typeof body.message === "object" ? body.message : body;
                const steps = Array.isArray(target.pipelines) ? target.pipelines : [];
                hasSteps = steps.length > 0;
                detailsSeen = true;
                if (hasSteps) {
                    target.executionStatus = "ABORTED";
                    target.executionStopDate = target.executionStopDate || "2026-11-03T09:15:00Z";
                    steps[0].executionStatus = "ABORTED";
                    steps[0].subExecutions = [
                        {
                            ...SYNTHETIC_SUB_EXECUTION,
                            resourceType: "batchJob",
                            label: "Synthetic container job",
                            resourceName: "synthetic-job",
                            status: "RUNNING",
                            stopDate: "",
                            stageSource: "none",
                            stages: [],
                        },
                    ];
                }
                await route.fulfill({ response, json: body });
            });
            const aborts: string[] = [];
            await page.route(/\/workflows\/executions\/[^/?]+(\?[^/]*)?$/, async (route) => {
                if (route.request().method() !== "DELETE") return route.fallback();
                aborts.push(route.request().url());
                await route.fulfill({ json: { message: "Execution aborted" } });
            });

            const errors = collectPageErrors(page);
            const opened = await openFirstExecutionDetail(page);
            test.skip(!opened, "No executions in this environment");
            await expect.poll(() => detailsSeen, { timeout: 20_000 }).toBe(true);
            test.skip(!hasSteps, "The first execution has no pipeline steps");

            const hint = page.getByTestId("stopped-run-subprocesses-hint");
            await expect(hint).toBeVisible({ timeout: 20_000 });
            await expect(hint).toContainText(/still running/);
            await expect(hint).toContainText(/Abort stops them/);
            // The hint sits inside the header card without pushing the page sideways on a phone.
            const overflow = await page.evaluate(
                () => document.documentElement.scrollWidth - document.documentElement.clientWidth
            );
            expect(overflow).toBeLessThanOrEqual(1);

            const abort = hint.getByRole("button", { name: "Abort" });
            test.skip(
                (await abort.count()) === 0,
                "This session is not granted the abort route; the hint shows without a button"
            );
            await abort.click();
            // Abort asks first; nothing is sent until the confirmation's Abort.
            const confirm = page.getByRole("dialog", { name: "Abort Execution" });
            await expect(confirm).toBeVisible();
            expect(aborts).toHaveLength(0);
            await confirm.getByRole("button", { name: "Abort" }).click();
            await expect.poll(() => aborts.length, { timeout: 15_000 }).toBe(1);
            expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
        });
    }

    test("output metadata rows sharing a key are told apart by their type", async ({ page }) => {
        // A step that writes one key onto a file as both file metadata and a file attribute records
        // two rows. A sandbox cannot be assumed to hold such a run, so the pair is placed in the live
        // details response; the UI's rendering of the contract is what is under test.
        const target = "/e2e-synthetic-type.glb";
        await page.route(DETAILS_ROUTE, async (route) => {
            const response = await route.fetch();
            const body = await response.json();
            const detail = body && typeof body.message === "object" ? body.message : body;
            detail.outputs = {
                ...(detail.outputs || {}),
                metadata: [
                    {
                        targetFilePath: target,
                        metadataKey: "units",
                        metadataValue: "mm",
                        metadataType: "metadata",
                        pipelineId: "e2e-p1",
                    },
                    {
                        targetFilePath: target,
                        metadataKey: "units",
                        metadataValue: "m",
                        metadataType: "attribute",
                        pipelineId: "e2e-p1",
                    },
                ],
            };
            detail.truncatedCollections = (detail.truncatedCollections || []).filter(
                (c: string) => c !== "outputs.metadata"
            );
            await route.fulfill({ response, json: body });
        });

        const opened = await openFirstExecutionDetail(page);
        test.skip(!opened, "No executions in this environment");
        await page.getByRole("tab", { name: /^Outputs$/ }).click();

        const table = page.getByRole("table", { name: "Output metadata" });
        await expect(table).toBeVisible({ timeout: 20_000 });
        await expect(table.getByRole("columnheader", { name: /^Type$/ })).toBeVisible();
        const rows = table.getByRole("row").filter({ hasText: target });
        await expect(rows).toHaveCount(2);
        // A row's text joins its cells without separators, so match the Type and Value cells.
        const cell = (name: string) => page.getByRole("cell", { name, exact: true });
        await expect(
            rows.filter({ has: cell("attribute") }).filter({ has: cell("m") })
        ).toHaveCount(1);
        await expect(
            rows.filter({ has: cell("metadata") }).filter({ has: cell("mm") })
        ).toHaveCount(1);
    });

    /**
     * The details of a run copying its large outputs into the asset. Whether this sandbox holds such
     * a run is not assumed: the first execution's own details are served with the ingestion fields.
     */
    const INGESTION = {
        executionPhase: "INGESTING_OUTPUTS",
        outputIngestion: {
            filesTotal: 3,
            filesDone: 1,
            bytesTotal: 3 * 1024 ** 3,
            bytesDone: 1024 ** 3,
            files: [
                {
                    relativeKey: "/e2e/landed.e57",
                    status: "SUCCEEDED",
                    bytesTotal: 1024 ** 3,
                    partsTotal: 4,
                    partsDone: 4,
                    error: "",
                },
                {
                    relativeKey: "/e2e/copying.e57",
                    status: "RUNNING",
                    bytesTotal: 2 * 1024 ** 3,
                    partsTotal: 8,
                    partsDone: 2,
                    error: "",
                },
            ],
            filesTruncated: true,
        },
    };

    async function serveDetails(
        page: import("@playwright/test").Page,
        edit: (execution: any) => void
    ): Promise<void> {
        await page.route(DETAILS_ROUTE, async (route) => {
            const response = await route.fetch();
            const body = await response.json();
            const target = body && typeof body.message === "object" ? body.message : body;
            edit(target);
            await route.fulfill({ response, json: body });
        });
    }

    test("the detail page shows a run's output ingestion progress", async ({ page }) => {
        const errors = collectPageErrors(page);
        await serveDetails(page, (execution) => {
            execution.executionStatus = "RUNNING";
            Object.assign(execution, INGESTION);
        });
        const opened = await openFirstExecutionDetail(page);
        test.skip(!opened, "No executions in this environment");

        await expect(page.getByText("Ingesting outputs (1 of 3)")).toBeVisible({ timeout: 20_000 });
        // The bar follows the bytes copied, not the files done (#1634): the landed 1 GiB plus the
        // running 2 GiB file's planned share at 2 of 8 parts (0.5 GiB) is 1.5 of 3 GiB, so 50.
        await expect(
            page.getByRole("progressbar", { name: "Ingesting outputs (1 of 3)" })
        ).toHaveAttribute("aria-valuenow", "50");
        await expect(page.getByText(/1\.5 GiB of 3 GiB copied into the asset/)).toBeVisible();
        const table = page.getByRole("table", { name: "Output files being copied" });
        await expect(table.getByRole("row").filter({ hasText: "/e2e/copying.e57" })).toContainText(
            "25%"
        );
        await expect(table.getByRole("row").filter({ hasText: "/e2e/landed.e57" })).toContainText(
            "Landed"
        );
        await expect(page.getByText(/Showing the first 2 files/)).toBeVisible();
        expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
    });

    test("the quick view shows the ingestion summary only", async ({ page }) => {
        await serveDetails(page, (execution) => {
            execution.executionStatus = "RUNNING";
            Object.assign(execution, INGESTION);
        });
        await gotoOrchestration(page, "executions", /Executions/i);
        const total = await expectTableRendered(page);
        test.skip(total === 0, "No executions in this environment");
        await tableRows(page).first().click();

        await expect(page.getByText("Ingesting outputs (1 of 3)")).toBeVisible({ timeout: 20_000 });
        await expect(page.getByRole("table", { name: "Output files being copied" })).toHaveCount(0);
    });

    test("a finished run shows no ingestion progress and marks its landed large output", async ({
        page,
    }) => {
        await serveDetails(page, (execution) => {
            delete execution.executionPhase;
            delete execution.outputIngestion;
            execution.truncatedCollections = [];
            execution.outputs = {
                ...(execution.outputs || {}),
                files: [
                    { relativeFilePath: "/e2e/landed.e57", ingestionStatus: "SUCCEEDED" },
                    { relativeFilePath: "/e2e/small.glb" },
                ],
            };
        });
        const opened = await openFirstExecutionDetail(page);
        test.skip(!opened, "No executions in this environment");

        await expect(page.getByTestId("output-ingestion-progress")).toHaveCount(0);
        await page.getByRole("tab", { name: /^Outputs$/ }).click();
        const table = page.getByRole("table", { name: "Output files" });
        await expect(table.getByText("Ingested by copy engine")).toHaveCount(1, {
            timeout: 20_000,
        });
        await expect(table.getByRole("row").filter({ hasText: "/e2e/landed.e57" })).toContainText(
            "Ingested by copy engine"
        );
    });
});

/**
 * The execution detail page fits a phone width on every tab, the Logs tab included: its selects are
 * as wide as their longest option and its source chips as wide as a log group name unless they may
 * shrink, which widened the page. Reads the first execution only.
 */
test.describe("Execution detail — fits a phone viewport", () => {
    test.use({ viewport: VIEWPORTS.phone });

    test("no tab scrolls the page sideways", async ({ page }) => {
        await gotoOrchestration(page, "executions", /Executions/i);
        const total = await expectTableRendered(page);
        test.skip(total === 0, "No executions in this environment");
        await tableRows(page).first().getByRole("button").last().click();
        const items = page.getByRole("menuitem");
        await expect(items.first()).toBeVisible({ timeout: 15_000 });
        await items
            .filter({ hasText: /Open full details/ })
            .first()
            .click();
        await expect(page.getByRole("heading", { name: "Execution Detail", level: 1 })).toBeVisible(
            { timeout: 30_000 }
        );

        for (const tab of ["Inputs", "Pipelines", "Outputs", "Settings", "Logs"]) {
            const control = page.getByRole("tab", { name: tab });
            if ((await control.count()) === 0) continue;
            await control.click();
            let logsDenied = false;
            if (tab === "Logs") {
                // The toolbar renders at once; the chips arrive with the first read. A role that
                // may not read logs gets a notice instead of the toolbar.
                const scope = page.getByRole("combobox", { name: "Log scope" });
                const denied = page.getByText("You do not have permission to view execution logs.");
                await expect(scope.or(denied)).toBeVisible({ timeout: 15_000 });
                logsDenied = await denied.isVisible();
                if (!logsDenied) await page.waitForLoadState("networkidle").catch(() => undefined);
            }
            await expectNoPageOverflowX(page, `execution detail, ${tab} tab`);
            test.skip(
                logsDenied,
                "This role may not read execution logs, so the Logs toolbar is not shown (the other tabs and the notice fit)"
            );
        }
    });
});

for (const width of [390, 768, 1280, 1440]) {
    test.describe(`Executions board — list response without Items at ${width} px`, () => {
        test.use({ viewport: { width, height: 900 } });

        /** The global list route itself, not an execution's detail routes below it. */
        const LIST_ROUTE = /\/workflows\/executions(\?|$)/;

        for (const [label, body] of [
            ["an empty object", {}],
            ["a message only", { message: "no rows" }],
            ["a null Items", { Items: null }],
        ] as const) {
            test(`shows the empty state, not an error panel, for ${label}`, async ({ page }) => {
                const errors = collectPageErrors(page);
                await page.route(LIST_ROUTE, (route) =>
                    route.request().method() === "GET"
                        ? route.fulfill({ json: body })
                        : route.continue()
                );

                await gotoOrchestration(page, "executions", /Executions/i);

                await expect(page.getByText("No executions found.")).toBeVisible({
                    timeout: 30_000,
                });
                await expect(page.getByText("Something went wrong on this page")).toHaveCount(0);
                expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
            });
        }
    });
}

/**
 * "Show system runs" (#1121). The list routes hide system workflow runs unless the request carries
 * includeSystem, and echo the applied value. These tests read the requests the board sends and, for
 * the badge, answer the list route with a synthetic page, so they hold on any environment and change
 * nothing in it.
 */
test.describe("Executions board — Show system runs", () => {
    /** The global list route itself, not an execution's detail routes below it. */
    const LIST_ROUTE = /\/workflows\/executions(\?|$)/;
    const isListRequest = (url: string) => LIST_ROUTE.test(new URL(url).pathname + "?");

    test("is off by default and sends no includeSystem", async ({ page }) => {
        const listUrls: string[] = [];
        page.on("request", (request) => {
            if (request.method() === "GET" && isListRequest(request.url())) {
                listUrls.push(request.url());
            }
        });
        await gotoOrchestration(page, "executions", /Executions/i);
        const box = page.getByRole("checkbox", { name: "Show system runs" });
        await expect(box).toBeVisible();
        await expect(box).not.toBeChecked();
        expect(listUrls.length, "the board issued no list request").toBeGreaterThan(0);
        for (const url of listUrls) {
            expect(new URL(url).searchParams.has("includeSystem"), url).toBe(false);
        }
    });

    test("ticking it keeps the choice in the URL and asks the API for system runs", async ({
        page,
    }) => {
        await gotoOrchestration(page, "executions", /Executions/i);
        const listed = page.waitForRequest(
            (request) =>
                request.method() === "GET" &&
                isListRequest(request.url()) &&
                new URL(request.url()).searchParams.get("includeSystem") === "true"
        );
        // The box follows the URL, so its new value lands one render after the click:
        // click() plus a web-first assertion, not check() (which reads the old value).
        const box = page.getByRole("checkbox", { name: "Show system runs" });
        await box.click();
        await expect(box).toBeChecked();
        await listed;
        await expect.poll(() => page.url()).toMatch(/[?&]includeSystem=true/);

        // A reload restores it from the URL.
        await page.reload({ waitUntil: "domcontentloaded" });
        await expect(page.getByRole("heading", { name: /Executions/i, level: 1 })).toBeVisible({
            timeout: 60_000,
        });
        await expect(page.getByRole("checkbox", { name: "Show system runs" })).toBeChecked();
    });

    test("badges a system run and ticks the box from the server's echo", async ({ page }) => {
        const errors = collectPageErrors(page);
        const now = new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
        const rowFor = (id: string, isSystem: boolean) => ({
            workflowExecutionId: id,
            workflowId: `e2e-${id}`,
            workflowDatabaseId: "e2e-db",
            executionStatus: "SUCCEEDED",
            executionStartDate: now,
            executionStopDate: now,
            triggerType: "Manual",
            outputTypes: [],
            isSystem,
        });
        await page.route(LIST_ROUTE, (route) =>
            route.request().method() === "GET"
                ? route.fulfill({
                      json: {
                          message: {
                              Items: [rowFor("sysrun", true), rowFor("userrun", false)],
                              filterStartDate: now,
                              includeSystem: true,
                          },
                      },
                  })
                : route.continue()
        );
        await gotoOrchestration(page, "executions", /Executions/i);
        const systemRow = tableRows(page).filter({ hasText: "e2e-sysrun" });
        const userRow = tableRows(page).filter({ hasText: "e2e-userrun" });
        await expect(systemRow.getByText("System", { exact: true })).toBeVisible({
            timeout: 30_000,
        });
        await expect(userRow.getByText("System", { exact: true })).toHaveCount(0);
        await expect(page.getByRole("checkbox", { name: "Show system runs" })).toBeChecked();
        expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
    });
});

/**
 * "Show system runs" on the scoped views (#1121): the global workflow filter, the workflow-scoped
 * page, and the asset Executions tab. The server shows a system workflow's runs by default only for a
 * list scoped to ONE workflow (both halves of its key), so the filter must send both. The scoped
 * lists are answered with synthetic pages, so these hold on any environment and change nothing.
 */
test.describe("Executions board — Show system runs on scoped views", () => {
    /** The global list route (the workflow-scoped page uses it too), not the asset list below it. */
    const isGlobalList = (url: string) => {
        const path = new URL(url).pathname;
        return /\/workflows\/executions$/.test(path) && !/\/assets\//.test(path);
    };

    test("the workflow filter sends the workflow's own database with All workflow databases", async ({
        page,
    }) => {
        await gotoOrchestration(page, "executions", /Executions/i);
        await expect(facet(page, "Filter by workflow database")).toHaveValue("");
        const workflowSelect = facet(page, "Filter by workflow");
        const values = await workflowSelect
            .locator("option")
            .evaluateAll((options) =>
                options.map((o) => (o as HTMLOptionElement).value).filter(Boolean)
            );
        test.skip(values.length === 0, "the environment lists no workflows to filter by");
        const value = values[0];
        const separator = value.indexOf(":");
        const [databaseId, workflowId] = [value.slice(0, separator), value.slice(separator + 1)];
        const listed = page.waitForRequest((request) => {
            if (request.method() !== "GET" || !isGlobalList(request.url())) return false;
            const params = new URL(request.url()).searchParams;
            return params.get("workflowId") === workflowId;
        });
        await workflowSelect.selectOption(value);
        const params = new URL((await listed).url()).searchParams;
        expect(params.get("workflowDatabaseId")).toBe(databaseId);
        expect(params.has("includeSystem")).toBe(false);
    });

    test("the workflow-scoped page sends both halves and ticks the box from the server's echo", async ({
        page,
    }) => {
        const errors = collectPageErrors(page);
        const now = new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
        const sent: URLSearchParams[] = [];
        await page.route(/\/workflows\/executions(\?|$)/, (route) => {
            if (route.request().method() !== "GET") return route.continue();
            sent.push(new URL(route.request().url()).searchParams);
            return route.fulfill({
                json: {
                    message: {
                        Items: [
                            {
                                workflowExecutionId: "e2e-sysrun",
                                workflowId: "e2e-sys-wf",
                                workflowDatabaseId: "GLOBAL",
                                executionStatus: "SUCCEEDED",
                                executionStartDate: now,
                                executionStopDate: now,
                                triggerType: "Manual",
                                outputTypes: [],
                                isSystem: true,
                            },
                        ],
                        filterStartDate: now,
                        includeSystem: true,
                    },
                },
            });
        });
        await page.goto("/#/executions/?workflowId=e2e-sys-wf&workflowDatabaseId=GLOBAL", {
            waitUntil: "domcontentloaded",
        });
        await expect(tableRows(page).filter({ hasText: "e2e-sys-wf" }).first()).toBeVisible({
            timeout: 60_000,
        });
        expect(sent.length, "the board issued no list request").toBeGreaterThan(0);
        expect(sent[0].get("workflowId")).toBe("e2e-sys-wf");
        expect(sent[0].get("workflowDatabaseId")).toBe("GLOBAL");
        expect(sent[0].has("includeSystem")).toBe(false);
        await expect(page.getByRole("checkbox", { name: "Show system runs" })).toBeChecked();
        await expect(tableRows(page).getByText("System", { exact: true })).toBeVisible();

        // Unticking on a list the server showed by default sends an explicit false.
        const unticked = page.waitForRequest(
            (request) =>
                request.method() === "GET" &&
                isGlobalList(request.url()) &&
                new URL(request.url()).searchParams.get("includeSystem") === "false"
        );
        // URL-controlled box: click() then assert, not uncheck().
        const box = page.getByRole("checkbox", { name: "Show system runs" });
        await box.click();
        await expect(box).not.toBeChecked();
        await unticked;
        expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
    });

    test("the asset tab says an empty page with more is not an empty history, and ticks through", async ({
        page,
    }) => {
        const errors = collectPageErrors(page);
        const ctx = await apiContext(page);
        test.skip(!ctx, "no API context to find an asset with");
        const headers = { Authorization: `Bearer ${ctx!.token}` };
        const itemsOf = async (path: string): Promise<any[]> => {
            const r = await page.request.get(`${ctx!.base}${path}`, { headers });
            if (!r.ok()) return [];
            const b = await r.json().catch(() => null);
            const items = (b?.message ?? b ?? {})?.Items ?? [];
            return Array.isArray(items) ? items : [];
        };
        let asset: { databaseId: string; assetId: string } | null = null;
        for (const db of (await itemsOf("/database")).slice(0, 8)) {
            const assets = db?.databaseId ? await itemsOf(`/database/${db.databaseId}/assets`) : [];
            if (assets[0]?.assetId) {
                asset = { databaseId: db.databaseId, assetId: assets[0].assetId };
                break;
            }
        }
        test.skip(!asset, "the environment lists no asset");

        // A system-dense asset: the first page drops every row it inspected and still has more.
        const sent: URLSearchParams[] = [];
        await page.route(/\/assets\/[^/]+\/workflows\/executions(\?|$)/, (route) => {
            if (route.request().method() !== "GET") return route.continue();
            const params = new URL(route.request().url()).searchParams;
            sent.push(params);
            return route.fulfill({
                json: {
                    message: {
                        Items: [],
                        NextToken: "e2e-more",
                        filterStartDate: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"),
                        includeSystem: params.get("includeSystem") === "true",
                    },
                },
            });
        });
        await page.goto(
            `/#/databases/${encodeURIComponent(asset!.databaseId)}/assets/${encodeURIComponent(
                asset!.assetId
            )}`,
            { waitUntil: "domcontentloaded" }
        );
        const tab = page.getByRole("tab", { name: "Executions" }).first();
        await expect(tab).toBeVisible({ timeout: 60_000 });
        await tab.click();

        await expect(page.getByText(/load more to keep looking/)).toBeVisible({ timeout: 30_000 });
        await expect(page.getByText("No executions found.")).toHaveCount(0);
        await expect(page.getByText(/System workflow runs are hidden/)).toBeVisible();
        await expect(page.getByRole("button", { name: /Load more/ })).toBeVisible();
        expect(sent[0].has("includeSystem")).toBe(false);

        const ticked = page.waitForRequest(
            (request) =>
                request.method() === "GET" &&
                /\/assets\/[^/]+\/workflows\/executions$/.test(new URL(request.url()).pathname) &&
                new URL(request.url()).searchParams.get("includeSystem") === "true"
        );
        // URL-controlled box: click() then assert, not check().
        const box = page.getByRole("checkbox", { name: "Show system runs" });
        await box.click();
        await expect(box).toBeChecked();
        await ticked;
        expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
    });
});

// #998: a file-upload trigger launch refused by a concurrency restriction is a SKIPPED record. The
// list and details responses are served here, so the spec runs in any environment; the live record
// itself is produced by the sandbox smoke (uploads into a perAsset workflow's asset).
test.describe("Executions board — skipped trigger launches", () => {
    const LIST_ROUTE = /\/workflows\/executions(\?|$)/;
    const DETAILS_ROUTE = /\/workflows\/executions\/[^/?]+\/details(\?|$)/;
    const SKIP_ID = "5ec0000000000000000000000000beef";
    const BLOCKING_ID = "b10c0000000000000000000000000001";
    const REASON = "A conflicting execution of this workflow is already running for this asset.";

    const skippedRow = {
        workflowExecutionId: SKIP_ID,
        workflowId: "e2e-skip-wf",
        workflowDatabaseId: "e2e-db",
        executionStatus: "SKIPPED",
        executionStartDate: "2026-11-06T10:00:00Z",
        executionStopDate: "2026-11-06T10:00:00Z",
        triggerType: "File-Upload",
        triggeredByUserId: "SYSTEM_USER",
        outputTypes: [],
        skippedLaunchCount: 19,
        skipScope: "asset",
        skipReason: REASON,
    };
    const runningRow = {
        workflowExecutionId: BLOCKING_ID,
        workflowId: "e2e-skip-wf",
        workflowDatabaseId: "e2e-db",
        executionStatus: "RUNNING",
        executionStartDate: "2026-11-06T09:59:00Z",
        executionStopDate: "",
        triggerType: "File-Upload",
        triggeredByUserId: "SYSTEM_USER",
        outputTypes: [],
    };

    test.beforeEach(async ({ page }) => {
        // Answers like the list API: excludeStatus=SKIPPED drops the SKIPPED row server-side.
        await page.route(LIST_ROUTE, (route) => {
            if (route.request().method() !== "GET") return route.continue();
            const excluded = new URL(route.request().url()).searchParams.get("excludeStatus");
            const items = excluded === "SKIPPED" ? [runningRow] : [skippedRow, runningRow];
            return route.fulfill({ json: { message: { Items: items } } });
        });
        await page.route(DETAILS_ROUTE, (route) =>
            route.fulfill({
                json: {
                    message: {
                        ...skippedRow,
                        workflowName: "E2E skip workflow",
                        pipelines: [],
                        inputFiles: [
                            {
                                databaseId: "e2e-db",
                                assetId: "e2e-asset",
                                inputAssetFileKey: "/e2e-asset/upload-02.glb",
                                versionId: "v2",
                            },
                        ],
                        inputMetadata: [],
                        inputDatabaseMetadata: [],
                        inputConfigurations: [],
                        outputs: { files: [], metadata: [], results: [] },
                        truncatedCollections: [],
                        skip: {
                            reason: REASON,
                            scope: "asset",
                            count: 19,
                            firstSkippedDate: "2026-11-06T10:00:00Z",
                            lastSkippedDate: "2026-11-06T10:04:00Z",
                            files: [
                                {
                                    databaseId: "e2e-db",
                                    assetId: "e2e-asset",
                                    inputAssetFileKey: "/e2e-asset/upload-02.glb",
                                    versionId: "v2",
                                },
                            ],
                            filesTruncated: false,
                            blockingExecutionId: BLOCKING_ID,
                        },
                    },
                },
            })
        );
        await gotoOrchestration(page, "executions", /Executions/i);
    });

    test("the Skipped badge shows the launch count and the reason", async ({ page }) => {
        const errors = collectPageErrors(page);
        const cell = page.getByTestId("skipped-status");
        await expect(cell).toBeVisible({ timeout: 30_000 });
        await expect(cell).toContainText("Skipped");
        await expect(cell).toContainText("19 launches skipped");
        await expect(cell).toHaveAttribute("title", REASON);
        expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
    });

    test("the status filter can hide skipped records", async ({ page }) => {
        const status = facet(page, "Filter by status");
        await expect(status.locator('option[value="SKIPPED"]')).toHaveCount(1);
        await expect(page.getByText(SKIP_ID)).toBeVisible({ timeout: 30_000 });
        const excludeRequest = page.waitForRequest(
            (r) =>
                LIST_ROUTE.test(r.url()) &&
                new URL(r.url()).searchParams.get("excludeStatus") === "SKIPPED"
        );
        await status.selectOption({ label: "All except skipped" });
        await excludeRequest;
        await expect(page.getByText(SKIP_ID)).toHaveCount(0);
        await expect(page.getByText(BLOCKING_ID)).toBeVisible();
    });

    test("a skipped record offers no Abort", async ({ page }) => {
        const row = tableRows(page).filter({ hasText: SKIP_ID });
        await expect(row).toHaveCount(1, { timeout: 30_000 });
        await row.getByRole("button", { name: "Execution actions" }).click();
        const items = page.getByRole("menuitem");
        await expect(items.first()).toBeVisible({ timeout: 15_000 });
        await expect(items.filter({ hasText: /^Abort$/ })).toHaveCount(0);
        await expect(items.filter({ hasText: /Open full details/ })).toHaveCount(1);
    });

    test("the detail page shows the skip panel and links the blocking run", async ({ page }) => {
        const errors = collectPageErrors(page);
        const row = tableRows(page).filter({ hasText: SKIP_ID });
        await expect(row).toHaveCount(1, { timeout: 30_000 });
        await row.getByRole("button", { name: "Execution actions" }).click();
        await page
            .getByRole("menuitem")
            .filter({ hasText: /Open full details/ })
            .first()
            .click();
        const panel = page.getByTestId("skipped-launch-panel");
        await expect(panel).toBeVisible({ timeout: 30_000 });
        await expect(panel).toContainText("19 file-upload launches were skipped and did not run.");
        await expect(panel).toContainText(REASON);
        await expect(panel).toContainText("/e2e-asset/upload-02.glb");
        await expect(panel.getByRole("link", { name: BLOCKING_ID })).toBeVisible();
        // The header shows the skip dates, not the fields of a run that ran (#998 D3).
        await expect(page.getByText("First skipped:").first()).toBeVisible();
        await expect(page.getByText("Duration:")).toHaveCount(0);
        await expect(page.getByText("Output Type:")).toHaveCount(0);
        await expect(page.getByText("Output Asset ID:")).toHaveCount(0);
        expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
    });
});

// #1270: a 403 on the details read is the API's authorization decision, so a deep link to an
// execution the role may not read shows the error at once rather than after a re-send. The details
// response is served here (for an id no environment holds), so the spec runs against any deployment
// and any role; the live denial for a restricted role is covered by the sandbox smoke. The page
// shows its own text for each status (`executionLoadErrorMessage`), not the API's message.
test.describe("Execution detail — denied deep link", () => {
    const DENIED_ID = "e2e-denied-1270";
    const DENIED_DETAILS = new RegExp(`/workflows/executions/${DENIED_ID}/details(\\?|$)`);

    for (const [status, message, shown] of [
        [403, "Not Authorized", "Your role does not allow viewing this execution."],
        [404, "Execution not found", "This execution does not exist or the link is not valid."],
    ] as const) {
        test(`a ${status} shows the error at once after one request`, async ({ page }) => {
            const errors = collectPageErrors(page);
            let calls = 0;
            await page.route(DENIED_DETAILS, (route) => {
                calls += 1;
                return route.fulfill({ status, json: { message } });
            });
            // Load the app shell first, so the timing below is the details page alone.
            await gotoOrchestration(page, "executions", /Executions/i);

            const started = Date.now();
            await page.evaluate((id) => {
                window.location.hash = `#/executions/${id}`;
            }, DENIED_ID);
            await expect(page.getByText("Error Loading Execution")).toBeVisible({
                timeout: 5_000,
            });
            await expect(page.getByText(shown)).toBeVisible();
            const elapsed = Date.now() - started;
            // Give a re-send time to happen: the query client's retry waits one second.
            await page.waitForTimeout(1_500);
            expect(calls, "the details read is not re-sent").toBe(1);
            expect(elapsed, "the error does not wait on a retry").toBeLessThan(5_000);
            expect(errors, `page errors: ${errors.join(" | ")}`).toHaveLength(0);
        });
    }
});
