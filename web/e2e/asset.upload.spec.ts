/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Create and Upload Asset (`/#/upload/<databaseId>`): the wizard creates an asset and uploads a small file
 * through the real upload API, and the page reports the outcome of files the API processes
 * asynchronously.
 *
 * Files over 1 GiB are accepted for asynchronous processing. A spec cannot cheaply upload 1 GiB to every
 * deployment, so the async cases upload a few bytes for real and then change two API answers, as
 * `support/*Mocks.ts` do for other pages: the completion answer (it reports `largeFileAsynchronousHandling`)
 * and `GET /uploads/{uploadId}` (PENDING, then SUCCEEDED or FAILED). They prove what the page shows for each
 * outcome. They do not prove the server's own 1 GiB path; the backend suites cover that threshold.
 *
 * Each case works in its own scratch database (`support/scratchData.ts`) and removes it afterwards.
 */

import { collectPageErrors, gotoFresh } from "./support/fixtures";
import { expect, itemsOf, test, uniqueSuffix } from "./support/scratchData";

/**
 * Makes the API refuse the upload session routes, so the wizard keeps its direct upload. This spec is
 * about that path; `transfers.queue.spec.ts` covers the transfer queue that takes the files on a
 * deployment with upload sessions.
 */
async function useDirectUpload(page: any): Promise<void> {
    await page.route(/\/uploads\/sessions(\?.*)?$/, (route: any) =>
        route.request().method() === "POST"
            ? route.fulfill({ status: 404, json: { message: "e2e: upload sessions off" } })
            : route.fallback()
    );
}

/** Walks the Create Asset wizard to the upload and submits it. */
async function createThroughWizard(
    page: any,
    databaseId: string,
    assetName: string,
    file: { name: string; content: string }
): Promise<void> {
    await useDirectUpload(page);
    await gotoFresh(page, `/#/upload/${databaseId}`);
    await expect(page.getByRole("heading", { level: 1, name: /Create and Upload/ })).toBeVisible({
        timeout: 60_000,
    });
    await page.getByTestId("assetid-input").locator("input").fill(assetName);
    await page
        .getByTestId("asset-description-textarea")
        .locator("textarea")
        .fill("Playwright asset");
    const next = page.getByRole("button", { name: "Next", exact: true });
    // Details -> Metadata -> Relationships -> Select Files. Each step is waited for by something only
    // it shows: the next step's validity settles just after it renders.
    for (const marker of [
        page.getByRole("button", { name: "Add Row" }),
        page.getByText("Related Assets", { exact: true }),
    ]) {
        // The form settles its checks (the database choice, the name) after it renders, so a click
        // that lands too early does not advance; click again until the next step shows.
        await expect(async () => {
            if (!(await marker.isVisible())) await next.click();
            await expect(marker).toBeVisible({ timeout: 5_000 });
        }).toPass({ timeout: 45_000 });
    }
    await expect(next).toBeEnabled({ timeout: 30_000 });
    await next.click();
    await page.getByTestId("upload-files-input").setInputFiles({
        name: file.name,
        mimeType: "text/plain",
        buffer: Buffer.from(file.content, "utf8"),
    });
    await expect(page.getByText(/Total Files to Upload: 1/)).toBeVisible();
    await next.click();
    await page.getByRole("button", { name: "Create and Upload Asset" }).click();
}

async function listedKeys(api: any, databaseId: string, assetId: string): Promise<string[]> {
    const res = await api.get(`/database/${databaseId}/assets/${assetId}/listFiles?basic=true`);
    expect(res.status).toBeLessThan(400);
    return itemsOf(res.body).map((f: any) => f.relativePath);
}

/** Follows View Asset after a finished upload and returns the id the API gave the new asset. */
async function viewCreatedAsset(page: any, databaseId: string): Promise<string> {
    // The heading and a toast can both say it (the queued path shows both): either one will do.
    await expect(page.getByText("Upload Complete").first()).toBeVisible({ timeout: 90_000 });
    await page.getByRole("button", { name: "View Asset" }).click();
    await expect(page).toHaveURL(new RegExp(`/databases/${databaseId}/assets/[^/]+$`), {
        timeout: 30_000,
    });
    return decodeURIComponent(new URL(page.url().replace("/#", "")).pathname.split("/").pop()!);
}

test.describe("Create and upload an asset", () => {
    test("creates the asset and stores the uploaded file", async ({ page, scratch }) => {
        const errors = collectPageErrors(page);
        const name = `e2e-up-${uniqueSuffix()}`;
        await createThroughWizard(page, scratch.databaseId, name, {
            name: "hello.txt",
            content: "hello from playwright",
        });
        await expect(page.getByRole("heading", { name: "Upload Progress" })).toBeVisible({
            timeout: 60_000,
        });
        await expect(page.getByText("Completed").first()).toBeVisible({ timeout: 90_000 });

        const assetId = await viewCreatedAsset(page, scratch.databaseId);
        const asset = await scratch.api.get(`/database/${scratch.databaseId}/assets/${assetId}`);
        expect(asset.status).toBe(200);
        expect(JSON.stringify(asset.body)).toContain(name);
        const keys = await listedKeys(scratch.api, scratch.databaseId, assetId);
        expect(keys.some((k) => k.endsWith("hello.txt"))).toBe(true);
        // The asset page opens on the new asset and lists the file.
        await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible();
        expect(errors, errors.join(" | ")).toHaveLength(0);
    });

    test("a second asset with the same name is a separate asset and the first is unchanged", async ({
        page,
        scratch,
    }) => {
        const name = `e2e-up-${uniqueSuffix()}`;
        await createThroughWizard(page, scratch.databaseId, name, {
            name: "first.txt",
            content: "first",
        });
        const firstId = await viewCreatedAsset(page, scratch.databaseId);
        await createThroughWizard(page, scratch.databaseId, name, {
            name: "second.txt",
            content: "second",
        });
        const secondId = await viewCreatedAsset(page, scratch.databaseId);
        expect(secondId).not.toBe(firstId);
        const first = await listedKeys(scratch.api, scratch.databaseId, firstId);
        const second = await listedKeys(scratch.api, scratch.databaseId, secondId);
        expect(first.some((k) => k.endsWith("first.txt"))).toBe(true);
        expect(first.some((k) => k.endsWith("second.txt"))).toBe(false);
        expect(second.some((k) => k.endsWith("second.txt"))).toBe(true);
    });
});

/** Makes the completion answer report an asynchronous large file, and answers the status polls. */
async function mockAsyncOutcome(
    page: any,
    statuses: Array<{ status: number; body?: any }>
): Promise<{ polls: string[] }> {
    const state = { polls: [] as string[] };
    await page.route(/\/uploads\/[^/?]+\/complete(\?.*)?$/, async (route: any) => {
        const response = await route.fetch();
        const body = await response.json().catch(() => ({}));
        body.largeFileAsynchronousHandling = true;
        for (const f of body.fileResults ?? []) f.largeFileAsynchronousHandling = true;
        await route.fulfill({ response, json: body });
    });
    await page.route(/\/uploads\/[^/?]+(\?.*)?$/, (route: any) => {
        if (route.request().method() !== "GET") return route.fallback();
        // `GET /uploads/sessions?status=OPEN` is the transfer queue's own list of open sessions, not an
        // upload status; it must not use up an answer meant for the page's status poll.
        if (new URL(route.request().url()).pathname.endsWith("/uploads/sessions"))
            return route.fallback();
        const index = Math.min(state.polls.length, statuses.length - 1);
        state.polls.push(route.request().url());
        const answer = statuses[index];
        const url = new URL(route.request().url());
        const uploadId = decodeURIComponent(url.pathname.split("/").pop() ?? "");
        return route.fulfill({
            status: answer.status,
            json:
                answer.status >= 400
                    ? { message: "e2e: no status" }
                    : {
                          uploadId,
                          databaseId: url.searchParams.get("databaseId"),
                          assetId: url.searchParams.get("assetId"),
                          ...answer.body,
                      },
        });
    });
    return state;
}

test.describe("Upload page — files processed asynchronously", () => {
    test("shows the file as processing, then in the asset", async ({ page, scratch }) => {
        const name = `e2e-up-${uniqueSuffix()}`;
        const file = "big.bin";
        const state = await mockAsyncOutcome(page, [
            {
                status: 200,
                body: {
                    status: "processing_async",
                    asyncFiles: [{ relativeKey: file, status: "PENDING" }],
                },
            },
            {
                status: 200,
                body: {
                    status: "completed",
                    asyncFiles: [{ relativeKey: file, status: "SUCCEEDED" }],
                },
            },
        ]);
        await createThroughWizard(page, scratch.databaseId, name, { name: file, content: "tiny" });
        const panel = page.getByTestId("async-upload-outcome");
        await expect(panel).toBeVisible({ timeout: 90_000 });
        await expect(panel.getByText("Large files still processing")).toBeVisible();
        await expect(panel.getByText("Processing", { exact: true })).toBeVisible();
        // The next poll (the page polls every 15 seconds) reports the file in the asset.
        await expect(panel.getByText("In the asset")).toBeVisible({ timeout: 60_000 });
        await expect(panel.getByText("Large files still processing")).toHaveCount(0);
        expect(state.polls.length).toBeGreaterThanOrEqual(2);
    });

    test("names a large file that did not reach the asset and asks for a new upload", async ({
        page,
        scratch,
    }) => {
        const name = `e2e-up-${uniqueSuffix()}`;
        const file = "big.bin";
        await mockAsyncOutcome(page, [
            {
                status: 200,
                body: {
                    status: "completed_with_errors",
                    asyncFiles: [
                        { relativeKey: file, status: "FAILED", error: "e2e: copy failed" },
                    ],
                },
            },
        ]);
        await createThroughWizard(page, scratch.databaseId, name, { name: file, content: "tiny" });
        const panel = page.getByTestId("async-upload-outcome");
        await expect(panel.getByText("Large files that did not reach the asset")).toBeVisible({
            timeout: 90_000,
        });
        await expect(panel.getByText(`${file}: e2e: copy failed`)).toBeVisible();
        await expect(panel.getByText("Upload these files again.")).toBeVisible();
    });

    test("an upload that keeps no status gets a neutral note, not an error", async ({
        page,
        scratch,
    }) => {
        const name = `e2e-up-${uniqueSuffix()}`;
        const state = await mockAsyncOutcome(page, [{ status: 404 }]);
        await createThroughWizard(page, scratch.databaseId, name, {
            name: "big.bin",
            content: "tiny",
        });
        const panel = page.getByTestId("async-upload-outcome");
        await expect(panel.getByText(/status of some large files is not available/i)).toBeVisible({
            timeout: 90_000,
        });
        await expect(panel.getByText("Large files that did not reach the asset")).toHaveCount(0);
        // A 404 is final: polling stops.
        const seen = state.polls.length;
        await page.waitForTimeout(500);
        expect(state.polls.length).toBe(seen);
    });
});
