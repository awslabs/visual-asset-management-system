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

import { collectPageErrors } from "./support/fixtures";
import { expect, itemsOf, test, uniqueSuffix } from "./support/scratchData";

/** Walks the Create Asset wizard to the upload and submits it. */
async function createThroughWizard(
    page: any,
    databaseId: string,
    assetName: string,
    file: { name: string; content: string }
): Promise<void> {
    await page.goto(`/#/upload/${databaseId}`, { waitUntil: "domcontentloaded" });
    await expect(page.getByRole("heading", { level: 1, name: /Create and Upload/ })).toBeVisible({
        timeout: 60_000,
    });
    await page.getByTestId("assetid-input").locator("input").fill(assetName);
    await page
        .getByTestId("asset-description-textarea")
        .locator("textarea")
        .fill("Playwright asset");
    const next = page.getByRole("button", { name: "Next", exact: true });
    // Details -> Metadata -> Relationships -> Select Files
    for (let i = 0; i < 3; i++) {
        await expect(next).toBeEnabled({ timeout: 30_000 });
        await next.click();
    }
    await page.getByTestId("upload-files-input").setInputFiles({
        name: file.name,
        mimeType: "text/plain",
        buffer: Buffer.from(file.content, "utf8"),
    });
    await expect(page.getByText(/Total Files to Upload: 1/)).toBeVisible();
    await next.click();
    await page.getByRole("button", { name: "Upload Object" }).click();
}

async function listedKeys(api: any, databaseId: string, assetId: string): Promise<string[]> {
    const res = await api.get(`/database/${databaseId}/assets/${assetId}/listFiles?basic=true`);
    expect(res.status).toBeLessThan(400);
    return itemsOf(res.body).map((f: any) => f.relativePath);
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

        const asset = await scratch.api.get(`/database/${scratch.databaseId}/assets/${name}`);
        expect(asset.status).toBe(200);
        const keys = await listedKeys(scratch.api, scratch.databaseId, name);
        expect(keys.some((k) => k.endsWith("hello.txt"))).toBe(true);
        expect(errors, errors.join(" | ")).toHaveLength(0);
    });

    test("a name that is already taken is refused and the existing asset is unchanged", async ({
        page,
        scratch,
    }) => {
        const name = await scratch.createAsset(`e2e-up-${uniqueSuffix()}`, {
            files: [{ key: "keep.txt", content: "original" }],
        });
        await createThroughWizard(page, scratch.databaseId, name, {
            name: "other.txt",
            content: "must not land",
        });
        await expect(page.getByText(/already exists|exists/i).first()).toBeVisible({
            timeout: 60_000,
        });
        const keys = await listedKeys(scratch.api, scratch.databaseId, name);
        expect(keys.some((k) => k.endsWith("keep.txt"))).toBe(true);
        expect(keys.some((k) => k.endsWith("other.txt"))).toBe(false);
    });
});

/** Makes the completion answer report an asynchronous large file, and answers the status polls. */
async function mockAsyncOutcome(
    page: any,
    statuses: Array<{ status: number; body?: any }>,
    fileName: string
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
    void fileName;
    return state;
}

test.describe("Upload page — files processed asynchronously", () => {
    test("shows the file as processing, then in the asset", async ({ page, scratch }) => {
        const name = `e2e-up-${uniqueSuffix()}`;
        const file = "big.bin";
        const state = await mockAsyncOutcome(
            page,
            [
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
            ],
            file
        );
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
        await mockAsyncOutcome(
            page,
            [
                {
                    status: 200,
                    body: {
                        status: "completed_with_errors",
                        asyncFiles: [
                            { relativeKey: file, status: "FAILED", error: "e2e: copy failed" },
                        ],
                    },
                },
            ],
            file
        );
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
        const state = await mockAsyncOutcome(page, [{ status: 404 }], "big.bin");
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
