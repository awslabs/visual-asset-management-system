/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The ROS 2 jobs view of the asset page's Data Catalog tab, against the deployed API: no request is
 * mocked.
 *
 * Each case makes its own data, a scratch database and asset (`support/scratchData.ts`), and the
 * fixture removes them afterwards. The cases skip with the reason when the deployment does not
 * publish `ASSET_DATA_CATALOG_ROS2_JOBS` (no ROS 2 compute sub-switch is on) or offers no available
 * Data Catalog capability. Each case waits for the new asset's first catalog run to start (up to 10 minutes)
 * before it opens the view. The default cases start no compute: a start on a bag that does not exist
 * is refused by the API before any job is submitted.
 *
 * Opt-in variables:
 * - `E2E_ROS2_BAG_FILE`: the local path of a small MCAP or ROS 2 bag (.mcap, .db3). With
 *   `E2E_ROS2_RUN=1` the full case uploads it to the scratch asset, starts a job of the first enabled
 *   kind (billed batch compute), waits up to 20 minutes for it to end, opens the report and copies
 *   the outputs into a folder of the scratch asset, then reads the copied files back from the
 *   asset's file list. Without both, that case skips with the reason.
 * - `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD`: the role-gating case (the view follows the
 *   role's allowed routes, and a start the role is refused answers 401 or 403).
 */

import { readFileSync } from "fs";
import { basename } from "path";
import { collectPageErrors, featuresEnabled, gotoFresh } from "./support/fixtures";
import {
    expect,
    itemsOf,
    test,
    uniqueSuffix,
    type Api,
    type Scratch,
    LIMITED_ROLE_SKIP,
} from "./support/scratchData";

const ROS2_JOBS = "ASSET_DATA_CATALOG_ROS2_JOBS";
const KIND_SWITCHES: Record<string, string> = {
    camera: "ASSET_DATA_CATALOG_ROS2_CAMERA",
    pointCloud: "ASSET_DATA_CATALOG_ROS2_POINT_CLOUD",
    conversion: "ASSET_DATA_CATALOG_ROS2_CONVERSION",
};
const KIND_LABELS: Record<string, string> = {
    camera: "Camera images",
    pointCloud: "Point clouds",
    conversion: "Convert, split or merge",
};
const NO_SWITCH_SKIP = `This deployment does not publish ${ROS2_JOBS} (no ROS 2 compute sub-switch is on)`;
const NO_CAPABILITY_SKIP =
    "This deployment offers no available Data Catalog capability (the add-on is off or not registered)";

interface RegistryEntry {
    id: string;
    label: string;
    available: boolean;
}

async function dataCatalogCapability(api: Api): Promise<RegistryEntry | null> {
    const res = await api.get("/secure-config");
    const body = res.body?.message ?? res.body ?? {};
    const entries: RegistryEntry[] = Array.isArray(body.assetCapabilities)
        ? body.assetCapabilities
        : [];
    return entries.find((e) => e.available && /data catalog/i.test(e.label)) ?? null;
}

/** A scratch asset that carries the Data Catalog capability; skips the case when it cannot. */
async function catalogAsset(scratch: Scratch): Promise<string> {
    const cap = await dataCatalogCapability(scratch.api);
    test.skip(!cap, NO_CAPABILITY_SKIP);
    const allow = await scratch.api.put(`/database/${scratch.databaseId}`, {
        allowedAssetCapabilities: [cap!.id],
        defaultAssetCapabilities: [],
    });
    test.skip(allow.status >= 400, `The database would not allow the capability: ${allow.status}`);
    const assetId = await scratch.createAsset(`e2e-ros2-${uniqueSuffix()}`);
    const put = await scratch.api.put(`/database/${scratch.databaseId}/assets/${assetId}`, {
        assetCapabilities: [cap!.id],
    });
    test.skip(put.status >= 400, `The capability could not be stored: ${put.status}`);
    return assetId;
}

/** Opens the asset's Data Catalog tab and its ROS 2 jobs view. */
/** How long a new asset's first catalog run may take to start and finish (the add-on batches runs). */
const FIRST_RUN_TIMEOUT_MS = 10 * 60 * 1000;

/**
 * Waits until the status route reports the capability and a catalog record of the asset's own (its first catalog
 * run has started), reading the real API every 10 s. A new asset reads `notEnabled` until then.
 */
async function waitForFirstCatalogRun(api: Api, databaseId: string, assetId: string) {
    let last = "";
    await expect
        .poll(
            async () => {
                const res = await api.get(
                    `/addon/data-catalog/database/${databaseId}/assets/${assetId}/status`
                );
                const body = res.body?.message ?? res.body ?? {};
                last = `${res.status} ${body.capabilityEnabled} ${body.catalogStatus}`;
                return (
                    res.status === 200 &&
                    body.capabilityEnabled === true &&
                    body.catalogStatus !== "notEnabled" &&
                    body.catalogStatus !== "deregistered"
                );
            },
            {
                timeout: FIRST_RUN_TIMEOUT_MS,
                intervals: [10_000],
                message: `the asset's first catalog run did not start (last status: ${last})`,
            }
        )
        .toBe(true);
}

/** Opens the asset's Data Catalog tab and its ROS 2 jobs view, once the asset's first catalog run has started. */
async function openRos2Jobs(page: any, api: Api, databaseId: string, assetId: string) {
    await waitForFirstCatalogRun(api, databaseId, assetId);
    await gotoFresh(page, `/#/databases/${databaseId}/assets/${assetId}`);
    const tab = page.getByRole("tab", { name: "Data Catalog" });
    await expect(tab).toBeVisible({ timeout: 60_000 });
    await tab.click();
    const view = page.getByText("ROS 2 jobs", { exact: true }).first();
    await expect(view).toBeVisible({ timeout: 30_000 });
    // The view is enabled once the status the tab reads reports the asset as set.
    await expect(view.locator("xpath=ancestor-or-self::button[1]")).toBeEnabled({
        timeout: 60_000,
    });
    await view.click();
    await expect(page.getByTestId("data-catalog-view-ros2-jobs")).toBeVisible({ timeout: 30_000 });
}

/** ROS 2 jobs are core jobs: the asset's jobs are `GET /jobs?databaseId&assetId`, a start is `POST /jobs`. */
const jobsPath = (databaseId: string, assetId: string) =>
    `/jobs?databaseId=${encodeURIComponent(databaseId)}&assetId=${encodeURIComponent(assetId)}`;
const ROS2_KIND_PREFIX = "addon.assetDataCatalog.ros2.";
const ros2Jobs = (body: any): any[] =>
    (body?.Items ?? []).filter((j: any) => String(j.kind).startsWith(ROS2_KIND_PREFIX));

const TERMINAL_STATES = ["succeeded", "capped", "failed", "cancelled"];

/** The asset's file paths as the core file list route returns them (`relativePath`, starting with "/"). */
async function assetFilePaths(api: Api, databaseId: string, assetId: string): Promise<string[]> {
    const res = await api.get(`/database/${databaseId}/assets/${assetId}/listFiles?basic=true`);
    return itemsOf(res.body).map((f: any) => String(f.relativePath ?? f.key ?? ""));
}

/** Opens the Start job form. Every control of the form is found by its test id, never by a label or text. */
async function openStartForm(page: any) {
    await page.getByTestId("ros2-start-open").click();
    const form = page.getByTestId("ros2-start-form");
    await expect(form).toBeVisible();
    return form;
}

/**
 * Picks the kind in the Start job form. The form opens on the first kind the deployment runs; another kind is
 * chosen from the select's own options (role option, name starting with the label: an option carries a
 * description too).
 */
async function chooseKind(page: any, form: any, label: string) {
    const kind = form.getByTestId("ros2-start-kind");
    if ((await kind.textContent())?.includes(label)) return;
    await kind.locator("button").first().click();
    await page
        .getByRole("option", {
            name: new RegExp(`^${label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`),
        })
        .click();
    await expect(kind).toContainText(label);
}

/**
 * Fills the bag in the Start job form: a choice from the asset's bags when the form lists them, otherwise the
 * typed path. `path` is the bag's path in the asset, starting with "/".
 */
async function chooseBag(page: any, form: any, path: string) {
    const select = form.getByTestId("ros2-start-bag-select");
    const input = form.getByTestId("ros2-start-bag-input");
    await expect(select.or(input)).toBeVisible({ timeout: 30_000 });
    if (await select.isVisible()) {
        await select.locator("button").first().click();
        await page.getByRole("option", { name: path, exact: true }).click();
        await expect(select).toContainText(path);
    } else {
        await input.locator("input").fill(path);
    }
}

test.describe("Asset Data Catalog ROS 2 jobs", () => {
    test.beforeEach(async ({ page }) => {
        await gotoFresh(page, "/");
        test.skip(!(await featuresEnabled(page)).includes(ROS2_JOBS), NO_SWITCH_SKIP);
    });

    test("the view lists the asset's jobs from the API (none yet) and the page logs no error", async ({
        page,
        scratch,
    }) => {
        const assetId = await catalogAsset(scratch);
        const errors = collectPageErrors(page);
        await openRos2Jobs(page, scratch.api, scratch.databaseId, assetId);
        await expect(page.getByText(/No ROS 2 jobs on this/)).toBeVisible({ timeout: 30_000 });
        const listed = await scratch.api.get(jobsPath(scratch.databaseId, assetId));
        expect(listed.status).toBe(200);
        expect(ros2Jobs(listed.body)).toEqual([]);
        expect(errors).toEqual([]);
    });

    test("a start on a bag that does not exist shows the API's refusal and lists no job", async ({
        page,
        scratch,
    }) => {
        const features = await featuresEnabled(page);
        const kind = Object.keys(KIND_SWITCHES).find((k) => features.includes(KIND_SWITCHES[k]));
        test.skip(!kind, "No ROS 2 job kind is enabled in this deployment");
        const assetId = await catalogAsset(scratch);
        await openRos2Jobs(page, scratch.api, scratch.databaseId, assetId);
        await expect(page.getByTestId("ros2-start-open")).toBeEnabled({ timeout: 30_000 });
        const form = await openStartForm(page);
        // The scratch asset holds no bag, so the form takes a typed path.
        await chooseBag(page, form, `/e2e-missing-${uniqueSuffix()}/none.mcap`);
        const reply = page.waitForResponse(
            (r) => r.request().method() === "POST" && /\/jobs$/.test(new URL(r.url()).pathname)
        );
        await form.getByTestId("ros2-start-submit").click();
        const answer = await reply;
        expect(answer.status()).toBeGreaterThanOrEqual(400);
        expect(answer.status()).toBeLessThan(500);
        const message = (await answer.json())?.message;
        expect(typeof message).toBe("string");
        await expect(page.getByText(message, { exact: false }).first()).toBeVisible();
        const listed = await scratch.api.get(jobsPath(scratch.databaseId, assetId));
        expect(ros2Jobs(listed.body)).toEqual([]);
    });

    test("the view follows the limited role's allowed routes, and the API refuses its start", async ({
        scratch,
        limited,
    }) => {
        test.skip(!limited, LIMITED_ROLE_SKIP);
        const assetId = await catalogAsset(scratch);
        // The role's routes as the API lists them (the list the app's own gate reads).
        const allowed = (method: string, suffix: RegExp) =>
            limited!.routes.some(
                (r) => r.methods.includes(method) && /^\/jobs/.test(r.path) && suffix.test(r.path)
            );
        const mayStart = allowed("POST", /^\/jobs$/);
        test.skip(
            mayStart,
            "The limited role may start ROS 2 jobs, so there is no refusal to check"
        );
        const res = await limited!.api.post("/jobs", {
            kind: `${ROS2_KIND_PREFIX}camera`,
            params: { databaseId: scratch.databaseId, assetId, relativeFileKey: "/none.mcap" },
        });
        expect([401, 403]).toContain(res.status);

        await gotoFresh(limited!.page, `/#/databases/${scratch.databaseId}/assets/${assetId}`);
        const tab = limited!.page.getByRole("tab", { name: "Data Catalog" });
        const tabShown = await tab.isVisible({ timeout: 30_000 }).catch(() => false);
        test.skip(!tabShown, "The limited role is not offered the Data Catalog tab on this asset");
        await tab.click();
        const view = limited!.page.getByText("ROS 2 jobs", { exact: true }).first();
        await view.click();
        if (allowed("GET", /^\/jobs$/)) {
            const button = limited!.page.getByTestId("ros2-start-open");
            await expect(button).toHaveAttribute("aria-disabled", "true");
        } else {
            await expect(
                limited!.page.getByText(/You do not have permission to list the ROS 2 jobs/)
            ).toBeVisible();
        }
    });

    test("a real bag: start, follow, report and copy the outputs into the asset", async ({
        page,
        scratch,
    }) => {
        const bagFile = process.env.E2E_ROS2_BAG_FILE;
        test.skip(
            !bagFile || process.env.E2E_ROS2_RUN !== "1",
            "Set E2E_ROS2_BAG_FILE to a small bag and E2E_ROS2_RUN=1 to start billed batch compute"
        );
        test.setTimeout(30 * 60 * 1000);
        const features = await featuresEnabled(page);
        const kind = Object.keys(KIND_SWITCHES).find((k) => features.includes(KIND_SWITCHES[k]));
        test.skip(!kind, "No ROS 2 job kind is enabled in this deployment");
        const assetId = await catalogAsset(scratch);
        const bagKey = `bags/${basename(bagFile!)}`;
        await scratch.uploadFile(assetId, {
            key: bagKey,
            content: "",
            bytes: readFileSync(bagFile!),
        });

        const bagPath = `/${bagKey}`;
        // The form lists the asset's bags from the file list, which indexes an upload a little later.
        await expect
            .poll(
                async () =>
                    (
                        await assetFilePaths(scratch.api, scratch.databaseId, assetId)
                    ).includes(bagPath),
                {
                    timeout: 5 * 60 * 1000,
                    intervals: [10_000],
                    message: `the uploaded bag ${bagPath} is not in the asset's file list`,
                }
            )
            .toBe(true);

        await openRos2Jobs(page, scratch.api, scratch.databaseId, assetId);
        await expect(page.getByTestId("ros2-start-open")).toBeEnabled({ timeout: 30_000 });
        const form = await openStartForm(page);
        await chooseKind(page, form, KIND_LABELS[kind!]);
        await chooseBag(page, form, bagPath);
        const reply = page.waitForResponse(
            (r: any) => r.request().method() === "POST" && /\/jobs$/.test(new URL(r.url()).pathname)
        );
        await form.getByTestId("ros2-start-submit").click();
        const answer = await reply;
        expect(answer.status(), await answer.text()).toBe(202);
        const started = await answer.json();
        const jobId: string = started.jobId ?? started.message?.jobId;
        expect(jobId).toMatch(/^[0-9a-f]{32}$/);
        const list = page.getByTestId("ros2-job-list");
        await expect(list.getByRole("button", { name: `Open job ${jobId}` })).toBeVisible({
            timeout: 60_000,
        });

        // Follow this job through the API until it ends; the view polls the same route.
        let state = "";
        await expect
            .poll(
                async () => {
                    // The add-on's report of the job (its own states: capped is kept apart).
                    const res = await scratch.api.get(
                        `/addon/data-catalog/database/${scratch.databaseId}/assets/${assetId}/jobs/${jobId}/outputs`
                    );
                    state = (res.body?.state ?? res.body?.message?.state ?? "") as string;
                    return TERMINAL_STATES.includes(state);
                },
                { timeout: 20 * 60 * 1000, intervals: [15_000] }
            )
            .toBe(true);
        expect(["succeeded", "capped"]).toContain(state);

        await page.getByRole("button", { name: "Refresh the ROS 2 jobs" }).click();
        await list.getByRole("button", { name: `Open job ${jobId}` }).click();
        const report = page.getByTestId("ros2-job-report");
        await expect(report).toBeVisible();
        await expect(report.getByText(/Succeeded|Capped/).first()).toBeVisible();

        const folder = `/e2e-ros2-out-${uniqueSuffix()}/`;
        await list.getByRole("button", { name: `Copy the outputs of job ${jobId}` }).click();
        const dialog = page.getByTestId("ros2-promote-dialog");
        await expect(dialog.getByTestId("ros2-promote-folder")).toBeVisible();
        await dialog.getByTestId("ros2-promote-folder").locator("input").fill(folder);
        await dialog.getByTestId("ros2-promote-submit").click();
        await expect(dialog.getByTestId("ros2-promote-done")).toContainText(`to ${folder}`, {
            timeout: 5 * 60 * 1000,
        });
        await expect(dialog.getByTestId("ros2-promote-done")).toContainText(
            /Copied [1-9]\d* files?/
        );

        // The copies are ordinary files of the asset, indexed a little after the copy.
        let paths: string[] = [];
        await expect
            .poll(
                async () => {
                    paths = await assetFilePaths(scratch.api, scratch.databaseId, assetId);
                    return paths.some((path) => path.startsWith(folder));
                },
                { timeout: 5 * 60 * 1000, intervals: [10_000] }
            )
            .toBe(true);
        // Nothing was copied under .vams-catalog/: the job folder stays the job's own.
        expect(paths.filter((path) => path.startsWith(`${folder}.vams-catalog/`))).toEqual([]);
    });
});
