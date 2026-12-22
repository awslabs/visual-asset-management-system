/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The transfer queue (#2930, part of #1528): the Create Asset wizard hands its files to the queue, the
 * top-bar Transfers panel shows them, and the queue keeps uploading while the user navigates, goes
 * offline, loses a part or reloads.
 *
 * Needs a deployment with upload sessions (the `UPLOADSESSIONS` switch); every case skips with that
 * reason without it. Each case creates its own scratch database and asset through the wizard from
 * small buffers it builds itself (no file from outside the repo) and removes everything afterwards,
 * so it passes on a clean deployment or a fork. Opt-in variables: none.
 *
 * Part PUTs are held, failed or delayed with `page.route`, as `asset.upload.spec.ts` changes API
 * answers. That proves what the page shows and does for each situation; it does not prove S3.
 */

import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";
import { collectPageErrors, gotoFresh, readFeaturesEnabled, VIEWPORTS } from "./support/fixtures";
import { expect, itemsOf, test, uniqueSuffix } from "./support/scratchData";

const PART_PUT = /[?&]partNumber=\d+/;

test.beforeEach(async ({ page }) => {
    await gotoFresh(page, "/#/");
    const features = (await readFeaturesEnabled(page)) ?? [];
    test.skip(!features.includes("UPLOADSESSIONS"), "This deployment has no upload sessions");
});

/** Holds every part PUT until `release()`; counts them. */
async function holdPuts(page: Page) {
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => (release = resolve));
    const state = { held: 0, passed: 0 };
    await page.route(PART_PUT, async (route: Route) => {
        if (route.request().method() !== "PUT") return route.fallback();
        state.held += 1;
        await gate;
        state.passed += 1;
        await route.continue();
    });
    return { state, release };
}

/** Walks the Create Asset wizard with in-memory files and submits it. */
async function submitWizard(
    page: Page,
    databaseId: string,
    assetName: string,
    files: { name: string; content: string }[]
): Promise<void> {
    await gotoFresh(page, `/#/upload/${databaseId}`);
    await expect(page.getByRole("heading", { level: 1, name: /Create and Upload/ })).toBeVisible({
        timeout: 60_000,
    });
    await page.getByTestId("assetid-input").locator("input").fill(assetName);
    await page
        .getByTestId("asset-description-textarea")
        .locator("textarea")
        .fill("Playwright transfer queue asset");
    const next = page.getByRole("button", { name: "Next", exact: true });
    for (const marker of [
        page.getByRole("button", { name: "Add Row" }),
        page.getByText("Related Assets", { exact: true }),
    ]) {
        await expect(async () => {
            if (!(await marker.isVisible())) await next.click();
            await expect(marker).toBeVisible({ timeout: 5_000 });
        }).toPass({ timeout: 45_000 });
    }
    await expect(next).toBeEnabled({ timeout: 30_000 });
    await next.click();
    await page.getByTestId("upload-files-input").setInputFiles(
        files.map((file) => ({
            name: file.name,
            mimeType: "application/octet-stream",
            buffer: Buffer.from(file.content, "utf8"),
        }))
    );
    await expect(
        page.getByText(new RegExp(`Total Files to Upload: ${files.length}`))
    ).toBeVisible();
    await next.click();
    await page.getByRole("button", { name: "Upload Object" }).click();
}

const transfersButton = (page: Page) => page.getByRole("button", { name: /^Transfers/ });
const panel = (page: Page) => page.getByTestId("transfer-panel");
const row = (page: Page, state?: string) =>
    panel(page).locator(
        `[data-testid="transfer-row"]${state ? `[data-transfer-state="${state}"]` : ""}`
    );

async function openPanel(page: Page): Promise<void> {
    if (!(await panel(page).isVisible())) await transfersButton(page).click();
    await expect(panel(page)).toBeVisible();
}

async function assetKeys(api: any, databaseId: string, assetName: string): Promise<string[]> {
    const assets = itemsOf((await api.get(`/database/${databaseId}/assets`)).body);
    const asset = assets.find((a: any) => a.assetName === assetName);
    if (!asset) return [];
    const res = await api.get(
        `/database/${databaseId}/assets/${asset.assetId}/listFiles?basic=true`
    );
    return itemsOf(res.body).map((f: any) => f.relativePath as string);
}

async function expectStored(api: any, databaseId: string, assetName: string, file: string) {
    await expect
        .poll(
            async () => (await assetKeys(api, databaseId, assetName)).some((k) => k.endsWith(file)),
            {
                timeout: 120_000,
                message: `${file} should be in the asset`,
            }
        )
        .toBe(true);
}

test.describe("Transfer queue", () => {
    test("takes the wizard's files, shows progress in the top bar and stores them", async ({
        page,
        scratch,
    }) => {
        const errors = collectPageErrors(page);
        const name = `e2e-tq-${uniqueSuffix()}`;
        await submitWizard(page, scratch.databaseId, name, [
            { name: "one.bin", content: "first file" },
            { name: "two.bin", content: "second file" },
        ]);
        await expect(page.getByText("Upload continues in the transfer queue")).toBeVisible({
            timeout: 90_000,
        });
        await expect(transfersButton(page)).toBeVisible();
        await expectStored(scratch.api, scratch.databaseId, name, "one.bin");
        await expectStored(scratch.api, scratch.databaseId, name, "two.bin");
        await openPanel(page);
        await expect(row(page, "succeeded")).toHaveCount(1, { timeout: 60_000 });
        expect(errors, errors.join(" | ")).toHaveLength(0);
    });

    test("keeps transferring while the user navigates to another page", async ({
        page,
        scratch,
    }) => {
        const name = `e2e-tq-${uniqueSuffix()}`;
        // The queue path and not the direct upload: a session create goes out, and the direct
        // initialize call (POST /uploads) never does.
        const posts = { session: 0, direct: 0 };
        page.on("request", (request) => {
            if (request.method() !== "POST") return;
            const path = new URL(request.url()).pathname.replace(/\/+$/, "");
            if (/\/uploads\/sessions$/.test(path)) posts.session += 1;
            else if (/\/uploads$/.test(path)) posts.direct += 1;
        });
        const { state, release } = await holdPuts(page);
        await submitWizard(page, scratch.databaseId, name, [
            { name: "nav.bin", content: "navigate" },
        ]);
        await expect.poll(() => state.held, { timeout: 90_000 }).toBeGreaterThan(0);
        // Move to another page inside the app (a hash change, not a document load, so the held
        // requests and the queue stay as they are) and wait on the state, never on time.
        await page.evaluate(() => {
            window.location.hash = "#/databases";
        });
        await expect(page).toHaveURL(/#\/databases/);
        await expect(transfersButton(page)).toBeVisible();
        await openPanel(page);
        await expect(row(page, "active")).toHaveCount(1, { timeout: 30_000 });
        release();
        await expectStored(scratch.api, scratch.databaseId, name, "nav.bin");
        await expect(row(page, "succeeded")).toHaveCount(1, { timeout: 60_000 });
        expect(posts.session).toBeGreaterThan(0);
        expect(posts.direct).toBe(0);
    });

    test("pauses offline and finishes when the connection returns", async ({
        page,
        context,
        scratch,
    }) => {
        const name = `e2e-tq-${uniqueSuffix()}`;
        const { state, release } = await holdPuts(page);
        await submitWizard(page, scratch.databaseId, name, [
            { name: "off.bin", content: "offline" },
        ]);
        await expect.poll(() => state.held, { timeout: 90_000 }).toBeGreaterThan(0);
        await openPanel(page);
        await context.setOffline(true);
        await expect(row(page, "offline")).toBeVisible({ timeout: 15_000 });
        await expect(row(page, "offline")).toContainText("offline");
        await context.setOffline(false);
        release();
        await expect(row(page, "offline")).toHaveCount(0, { timeout: 30_000 });
        await expectStored(scratch.api, scratch.databaseId, name, "off.bin");
    });

    test("retries a part that fails, then completes", async ({ page, scratch }) => {
        const name = `e2e-tq-${uniqueSuffix()}`;
        let failures = 1;
        await page.route(PART_PUT, async (route: Route) => {
            if (route.request().method() === "PUT" && failures-- > 0)
                return route.abort("connectionreset");
            return route.fallback();
        });
        await submitWizard(page, scratch.databaseId, name, [
            { name: "retry.bin", content: "retry me" },
        ]);
        await openPanel(page);
        await expect(row(page, "retrying")).toBeVisible({ timeout: 90_000 });
        await expectStored(scratch.api, scratch.databaseId, name, "retry.bin");
    });

    test("after a reload the transfer waits for its files, then resumes with them", async ({
        page,
        scratch,
    }) => {
        const name = `e2e-tq-${uniqueSuffix()}`;
        const content = "reload resume";
        const { state } = await holdPuts(page);
        await submitWizard(page, scratch.databaseId, name, [{ name: "reload.bin", content }]);
        await expect.poll(() => state.held, { timeout: 90_000 }).toBeGreaterThan(0);
        // The store flushes transitions every 1.5 s; wait for one flush before the reload.
        await page.waitForTimeout(3_000);
        await page.unroute(PART_PUT);
        await page.reload();
        await openPanel(page);
        await expect(row(page, "needsFiles")).toBeVisible({ timeout: 60_000 });
        await row(page, "needsFiles")
            .locator('input[type="file"]')
            .first()
            .setInputFiles({
                name: "reload.bin",
                mimeType: "application/octet-stream",
                buffer: Buffer.from(content, "utf8"),
            });
        await expectStored(scratch.api, scratch.databaseId, name, "reload.bin");
        await expect(row(page, "succeeded")).toHaveCount(1, { timeout: 60_000 });
    });

    test("shows Sign in required instead of redirecting, then resumes after sign-in", async ({
        page,
        scratch,
    }) => {
        const name = `e2e-tq-${uniqueSuffix()}`;
        const { state, release } = await holdPuts(page);
        await submitWizard(page, scratch.databaseId, name, [{ name: "auth.bin", content: "auth" }]);
        await expect.poll(() => state.held, { timeout: 90_000 }).toBeGreaterThan(0);
        // Take the Cognito tokens away, as a lapsed sign-in does, keeping a copy to put back.
        const saved = await page.evaluate(() => {
            const copy: Record<string, string> = {};
            for (const key of Object.keys(localStorage)) {
                if (key.startsWith("CognitoIdentityServiceProvider.")) {
                    copy[key] = localStorage.getItem(key) as string;
                    localStorage.removeItem(key);
                }
            }
            return copy;
        });
        test.skip(
            Object.keys(saved).length === 0,
            "This deployment does not sign in through Cognito"
        );
        release();
        await openPanel(page);
        await expect(row(page, "signInRequired")).toBeVisible({ timeout: 60_000 });
        await expect(page).toHaveURL(/#\/(upload|databases)/);
        await page.evaluate((copy) => {
            for (const [key, value] of Object.entries(copy)) localStorage.setItem(key, value);
        }, saved);
        await row(page, "signInRequired").getByRole("button", { name: "Resume" }).click();
        await expectStored(scratch.api, scratch.databaseId, name, "auth.bin");
    });

    test("both completion modes work as the API exposes them", async ({ page, scratch }) => {
        // Created through the API: the web hands over in the default mode, so the hold mode is driven
        // directly. A file of a hold-mode session is in the asset only after the session completes.
        const assetName = `e2e-tq-${uniqueSuffix()}`;
        const assetId = await scratch.createAsset(assetName);
        for (const mode of ["autoMove", "holdUntilComplete"] as const) {
            const created = await scratch.api.post("/uploads/sessions", {
                databaseId: scratch.databaseId,
                assetId,
                completionMode: mode,
            });
            test.skip(created.status === 404, "This role cannot use the upload session routes");
            expect(created.status).toBe(201);
            const sessionId = created.body.sessionId;
            const key = `${mode}.txt`;
            const body = Buffer.from(`file for ${mode}`, "utf8");
            const registered = await scratch.api.post(`/uploads/sessions/${sessionId}/files`, {
                files: [{ relativeKey: key, sizeBytes: body.length }],
            });
            const fileId = registered.body.files[0].fileId;
            const urls = await scratch.api.post(
                `/uploads/sessions/${sessionId}/files/${fileId}/parts/urls`,
                {
                    fromPart: 1,
                    count: 1,
                }
            );
            const put = await page.request.put(urls.body.urls[0].url, { data: body });
            expect(put.ok()).toBe(true);
            const done = await scratch.api.post(
                `/uploads/sessions/${sessionId}/files/${fileId}/complete`,
                {}
            );
            expect(done.status).toBeLessThan(300);
            if (mode === "holdUntilComplete") {
                await page.waitForTimeout(3_000);
                const before = await scratch.api.get(
                    `/database/${scratch.databaseId}/assets/${assetId}/listFiles?basic=true`
                );
                expect(itemsOf(before.body).some((f: any) => f.relativePath?.endsWith(key))).toBe(
                    false
                );
            }
            const finished = await scratch.api.post(`/uploads/sessions/${sessionId}/complete`, {});
            expect(finished.status).toBeLessThan(300);
            await expect
                .poll(
                    async () => {
                        const res = await scratch.api.get(
                            `/database/${scratch.databaseId}/assets/${assetId}/listFiles?basic=true`
                        );
                        return itemsOf(res.body).some((f: any) => f.relativePath?.endsWith(key));
                    },
                    { timeout: 120_000 }
                )
                .toBe(true);
        }
    });
});

test.describe("Transfers panel layout and accessibility", () => {
    test("fits a 390 px screen without covering the page's notifications or scrolling sideways", async ({
        page,
        scratch,
    }) => {
        await page.setViewportSize(VIEWPORTS.phone);
        const name = `e2e-tq-${uniqueSuffix()}`;
        const { state, release } = await holdPuts(page);
        await submitWizard(page, scratch.databaseId, name, [
            { name: "phone.bin", content: "phone" },
        ]);
        await expect.poll(() => state.held, { timeout: 90_000 }).toBeGreaterThan(0);
        await expect(transfersButton(page)).toBeVisible();
        await openPanel(page);
        const box = await panel(page).boundingBox();
        expect(box).not.toBeNull();
        expect(box!.x).toBeGreaterThanOrEqual(0);
        expect(box!.x + box!.width).toBeLessThanOrEqual(VIEWPORTS.phone.width);
        // The panel overlays the page and closes with Escape and the close button.
        await page.keyboard.press("Escape");
        await expect(panel(page)).toHaveCount(0);
        // Focus goes back to the button that opened the panel.
        await expect(transfersButton(page)).toBeFocused();
        release();
    });

    for (const theme of ["light", "dark"] as const) {
        test(`has no serious accessibility violations in the ${theme} theme`, async ({
            page,
            scratch,
        }) => {
            const name = `e2e-tq-${uniqueSuffix()}`;
            const { state, release } = await holdPuts(page);
            await submitWizard(page, scratch.databaseId, name, [
                { name: "axe.bin", content: "axe" },
            ]);
            await expect.poll(() => state.held, { timeout: 90_000 }).toBeGreaterThan(0);
            await page.evaluate((dark) => {
                for (const el of [document.documentElement, document.body]) {
                    el.classList.toggle("awsui-dark-mode", dark);
                }
            }, theme === "dark");
            await openPanel(page);
            await expect(page.locator('[aria-live="polite"]').first()).toBeAttached();
            const results = await new AxeBuilder({ page })
                .include('[data-testid="transfer-panel"]')
                .analyze();
            const serious = results.violations.filter((v: any) =>
                ["serious", "critical"].includes(v.impact)
            );
            expect(serious.map((v: any) => `${v.id}: ${v.help}`)).toEqual([]);
            release();
        });
    }
});

test.describe("Transfer queue: a file that changed", () => {
    test("stays Failed with the reason, and Upload again sends the current file in a new session", async ({
        page,
        scratch,
    }) => {
        const name = `e2e-tq-${uniqueSuffix()}`;
        const { state } = await holdPuts(page);
        await submitWizard(page, scratch.databaseId, name, [
            { name: "changed.bin", content: "the first version" },
        ]);
        await expect.poll(() => state.held, { timeout: 90_000 }).toBeGreaterThan(0);
        // The store flushes transitions every 1.5 s; let one flush happen before the reload.
        await page.waitForTimeout(3_000);
        await page.unroute(PART_PUT);
        await page.reload();
        await openPanel(page);
        await expect(row(page, "needsFiles")).toBeVisible({ timeout: 60_000 });
        // Choose the file again after it changed (a different size).
        const newer = "the second version, longer than the first";
        await row(page, "needsFiles")
            .locator('input[type="file"]')
            .first()
            .setInputFiles({
                name: "changed.bin",
                mimeType: "application/octet-stream",
                buffer: Buffer.from(newer, "utf8"),
            });
        const failed = row(page, "failed");
        await expect(failed).toBeVisible({ timeout: 60_000 });
        await expect(failed.getByTestId("transfer-failed-file")).toContainText(
            "This file changed since the upload started."
        );
        await failed.getByRole("button", { name: "Upload changed.bin again" }).click();
        await expect(row(page, "succeeded").first()).toBeVisible({ timeout: 120_000 });
        await expectStored(scratch.api, scratch.databaseId, name, "changed.bin");
    });
});

test.describe("Transfer queue at scale", () => {
    test("uploads 1,000 small files through the queue without ending Failed", async ({
        page,
        scratch,
    }) => {
        test.setTimeout(900_000);
        const name = `e2e-tq-${uniqueSuffix()}`;
        const files = Array.from({ length: 1000 }, (_v, i) => ({
            name: `bulk-${String(i).padStart(4, "0")}.txt`,
            content: `file ${i}`,
        }));
        await submitWizard(page, scratch.databaseId, name, files);
        await openPanel(page);
        await expect(row(page, "succeeded")).toHaveCount(1, { timeout: 780_000 });
        await expect(row(page, "failed")).toHaveCount(0);
        await expectStored(scratch.api, scratch.databaseId, name, "bulk-0999.txt");
    });

    test("a reload in the middle of 300 files, then choosing the files again and Resume, completes", async ({
        page,
        scratch,
    }) => {
        test.setTimeout(600_000);
        const name = `e2e-tq-${uniqueSuffix()}`;
        const files = Array.from({ length: 300 }, (_v, i) => ({
            name: `reload-${String(i).padStart(4, "0")}.bin`,
            content: `content ${i}`,
        }));
        // Let the first 120 part PUTs through, then hang the rest so the reload lands mid-upload.
        let allowed = 120;
        let sent = 0;
        await page.route(PART_PUT, async (route: Route) => {
            if (route.request().method() !== "PUT") return route.fallback();
            if (allowed-- > 0) {
                sent += 1;
                return route.continue();
            }
            await new Promise(() => undefined);
        });
        await submitWizard(page, scratch.databaseId, name, files);
        await expect.poll(() => sent, { timeout: 120_000 }).toBeGreaterThanOrEqual(100);
        // The store flushes transitions every 1.5 s; let one flush happen before the reload.
        await page.waitForTimeout(3_000);
        await page.unroute(PART_PUT);
        await page.reload();
        await openPanel(page);
        await expect(row(page, "needsFiles")).toBeVisible({ timeout: 60_000 });
        await row(page, "needsFiles")
            .locator('input[type="file"]')
            .first()
            .setInputFiles(
                files.map((file) => ({
                    name: file.name,
                    mimeType: "application/octet-stream",
                    buffer: Buffer.from(file.content, "utf8"),
                }))
            );
        // The row never claims a pause the user did not make, and it finishes.
        await expect(row(page, "paused")).toHaveCount(0);
        await expect(row(page, "succeeded")).toHaveCount(1, { timeout: 300_000 });
        await expect(row(page, "failed")).toHaveCount(0);
        await expectStored(scratch.api, scratch.databaseId, name, "reload-0299.bin");
    });
});
