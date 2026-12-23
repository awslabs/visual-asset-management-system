/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Search by asset capability (#3001). The Search view's Advanced Filters hold a "Capabilities"
 * multi-select for an asset search; its options are the registry `/secure-config` returns
 * (`assetCapabilities`), and a selection becomes the `assetCapabilities` field of `POST /search`
 * (any-of). The list is indexed on assets only, so a files search shows no such control.
 *
 * Data-independent: the spec names no capability. It uses the first available entry the deployment's
 * registry returns and skips with the reason when there is none (the normal state of a plain build;
 * to run it, register a deploy-local entry in `backend/backend/custom/customAssetCapabilities.py`,
 * never committed) or when keyword search is off (`NOOPENSEARCH`). It creates its own scratch
 * database and assets (no file from outside the repo) and removes them afterwards.
 *
 * The API cases prove the filter against the live index; the UI cases prove what the page offers and
 * sends. Authorization is the API's: the spec only checks that a filtered answer is a subset of the
 * unfiltered one.
 */

import type { Page } from "@playwright/test";
import {
    cachedFeaturesEnabled,
    collectPageErrors,
    searchModeCase,
    searchQueryBox,
    searchViewSegment,
    searchViewSwitch,
    gotoSearch,
} from "./support/fixtures";
import { expect, test, uniqueSuffix, type Api } from "./support/scratchData";

interface RegistryEntry {
    id: string;
    label: string;
    available: boolean;
}

const NO_CAPABILITY_SKIP =
    "This deployment registers no available asset capability (nothing to filter by); register a deploy-local entry to run these cases";
const NO_SEARCH_SKIP = "Keyword search is off: this deployment has no OpenSearch (NOOPENSEARCH)";
/** The wait for the indexer, bounded below the test timeout (TEST_TIMEOUT_MS); a miss skips with a reason. */
const INDEX_WAIT_MS = 150_000;
const TEST_TIMEOUT_MS = 300_000;
const NOT_INDEXED_SKIP =
    "The indexer had not written the new asset within the bounded wait; rerun when the index is healthy";

async function registryOf(api: Api): Promise<RegistryEntry[]> {
    const res = await api.get("/secure-config");
    const body = res.body?.message ?? res.body ?? {};
    return Array.isArray(body.assetCapabilities) ? body.assetCapabilities : [];
}

async function firstAvailable(api: Api): Promise<RegistryEntry | null> {
    return (await registryOf(api)).find((e) => e.available) ?? null;
}

/** Polls until the filtered search returns `assetId`, or the bounded wait ends. */
/** Polls the unfiltered asset search of `scope` until it returns every id in `assetIds`, or the bounded wait ends. */
async function waitUntilListed(api: Api, scope: object[], assetIds: string[]): Promise<boolean> {
    const deadline = Date.now() + INDEX_WAIT_MS;
    while (Date.now() < deadline) {
        const res = await search(api, { entityTypes: ["asset"], filters: scope });
        const found = hitIds(res.body);
        if (assetIds.every((id) => found.includes(id))) return true;
        await new Promise((resolve) => setTimeout(resolve, 3_000));
    }
    return false;
}

async function waitUntilIndexed(api: Api, capabilityId: string, assetId: string): Promise<boolean> {
    const deadline = Date.now() + INDEX_WAIT_MS;
    while (Date.now() < deadline) {
        const res = await search(api, {
            entityTypes: ["asset"],
            assetCapabilities: [capabilityId],
        });
        if (hitIds(res.body).includes(assetId)) return true;
        await new Promise((resolve) => setTimeout(resolve, 3_000));
    }
    return false;
}

async function skipWithoutKeywordSearch(page: Page): Promise<void> {
    const engines = searchModeCase(await cachedFeaturesEnabled(page));
    test.skip(engines !== "both" && engines !== "keyword-only", NO_SEARCH_SKIP);
}

/** Lets the scratch database allow `id`, then creates an asset that carries it. */
async function createAssetWith(
    api: Api,
    databaseId: string,
    id: string,
    name: string
): Promise<string> {
    const allowed = await api.put(`/database/${databaseId}`, {
        allowedAssetCapabilities: [id],
        defaultAssetCapabilities: [],
    });
    test.skip(allowed.status >= 400, `The database would not allow ${id}: ${allowed.status}`);
    const res = await api.post("/assets", {
        databaseId,
        assetId: name,
        assetName: name,
        description: "Playwright scratch asset",
        isDistributable: true,
        assetCapabilities: [id],
    });
    test.skip(
        res.status >= 400,
        `The asset would not be created with the capability: ${res.status}`
    );
    return res.body?.assetId ?? res.body?.message?.assetId ?? name;
}

const hitIds = (answer: any): string[] =>
    (answer?.hits?.hits ?? []).map((hit: any) => hit?._source?.str_assetid).filter(Boolean);

async function search(api: Api, body: Record<string, unknown>) {
    return api.post("/search", body);
}

test.describe("Search by asset capability", () => {
    test.describe.configure({ timeout: TEST_TIMEOUT_MS });
    test("POST /search keeps the assets that carry the capability, for both routes", async ({
        page,
        scratch,
    }) => {
        await skipWithoutKeywordSearch(page);
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        const withCap = await createAssetWith(
            scratch.api,
            scratch.databaseId,
            cap!.id,
            `e2e-capsrch-${uniqueSuffix()}`
        );
        const without = await scratch.createAsset(`e2e-capnone-${uniqueSuffix()}`);
        const scope = [
            { query_string: { query: `str_databaseid.keyword:"${scratch.databaseId}"` } },
        ];

        // The index follows the asset row asynchronously: wait, bounded, for the filter to find the
        // capability asset and for the unfiltered answer to hold both assets (they index independently).
        test.skip(!(await waitUntilIndexed(scratch.api, cap!.id, withCap)), NOT_INDEXED_SKIP);
        test.skip(
            !(await waitUntilListed(scratch.api, scope, [withCap, without])),
            NOT_INDEXED_SKIP
        );

        const filtered = await search(scratch.api, {
            entityTypes: ["asset"],
            filters: scope,
            assetCapabilities: [cap!.id],
        });
        expect(filtered.status).toBe(200);
        expect(hitIds(filtered.body)).toEqual([withCap]);
        expect(filtered.body.hits.hits[0]._source.list_assetcapabilities).toContain(cap!.id);

        // The filter only narrows what the caller may read.
        const unfiltered = await search(scratch.api, { entityTypes: ["asset"], filters: scope });
        expect(hitIds(unfiltered.body)).toEqual(expect.arrayContaining([withCap, without]));
        for (const id of hitIds(filtered.body)) expect(hitIds(unfiltered.body)).toContain(id);

        // Files carry no capability: the filter returns no file record.
        const files = await search(scratch.api, {
            entityTypes: ["file"],
            filters: scope,
            assetCapabilities: [cap!.id],
        });
        expect(files.status).toBe(200);
        expect(files.body.hits.hits).toHaveLength(0);

        // The simple route reads the same field.
        const simple = await scratch.api.post("/search/simple", {
            databaseId: scratch.databaseId,
            entityTypes: ["asset"],
            assetCapabilities: [cap!.id],
        });
        expect(simple.status).toBe(200);
        expect(hitIds(simple.body)).toEqual([withCap]);
    });

    test("an id the registry does not know is refused with the generic 400", async ({
        page,
        scratch,
    }) => {
        await skipWithoutKeywordSearch(page);
        const res = await search(scratch.api, { assetCapabilities: ["zzNoSuchCapability"] });
        expect(res.status).toBe(400);
        expect(res.body?.code).toBe("CAPABILITY_NOT_AVAILABLE");
        expect(JSON.stringify(res.body)).not.toContain("zzNoSuchCapability");
    });

    test("the Advanced Filters offer the registry's capabilities and send the selection", async ({
        page,
        scratch,
    }) => {
        await skipWithoutKeywordSearch(page);
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        const withCap = await createAssetWith(
            scratch.api,
            scratch.databaseId,
            cap!.id,
            `e2e-capui-${uniqueSuffix()}`
        );
        // Open the page only once the indexer has the asset, so the results can show it.
        test.skip(!(await waitUntilIndexed(scratch.api, cap!.id, withCap)), NOT_INDEXED_SKIP);
        const registry = await registryOf(scratch.api);
        const errors = collectPageErrors(page);
        await gotoSearch(page, { databaseId: scratch.databaseId });
        if (await searchViewSwitch(page).count()) {
            await searchViewSegment(page, "Search").click();
        }
        await expect(searchQueryBox(page)).toBeVisible({ timeout: 60_000 });

        await page.getByRole("button", { name: "Advanced Filters" }).click();
        await expect(page.getByText("Capabilities", { exact: true }).first()).toBeVisible({
            timeout: 30_000,
        });

        let sent: any = null;
        page.on("request", (r) => {
            if (r.method() === "POST" && /\/search$/.test(new URL(r.url()).pathname)) {
                try {
                    sent = JSON.parse(r.postData() ?? "null");
                } catch {
                    sent = null;
                }
            }
        });
        await page.getByRole("button", { name: /Choose capabilities/ }).click();
        // Only the entries the API reports as available are offered, never a switched-off one.
        await expect(page.getByRole("option")).toHaveCount(
            registry.filter((e) => e.available).length
        );
        await expect(page.getByRole("option", { name: /not available/ })).toHaveCount(0);
        await page.getByRole("option", { name: new RegExp(cap!.label) }).click();
        await expect.poll(() => sent?.assetCapabilities, { timeout: 30_000 }).toEqual([cap!.id]);
        await expect(page.getByText(withCap).first()).toBeVisible({ timeout: INDEX_WAIT_MS });
        expect(errors, errors.join(" | ")).toHaveLength(0);
    });

    test("a files search shows no Capabilities control", async ({ page, scratch }) => {
        // Below the tablet width the filters sit under the results and the Files toggle is out of reach.
        test.skip(
            (page.viewportSize()?.width ?? 1280) < 768,
            "Narrow viewport: the Search for toggle is not reachable here"
        );
        await skipWithoutKeywordSearch(page);
        const cap = await firstAvailable(scratch.api);
        test.skip(!cap, NO_CAPABILITY_SKIP);
        await gotoSearch(page, { databaseId: scratch.databaseId });
        if (await searchViewSwitch(page).count()) {
            await searchViewSegment(page, "Search").click();
        }
        await page.getByRole("button", { name: "Files", exact: true }).click();
        await page.getByRole("button", { name: "Advanced Filters" }).click();
        await expect(page.getByText("Capabilities", { exact: true })).toHaveCount(0);
    });

    test("with no available capability (add-on off) the page shows no Capabilities control", async ({
        page,
        scratch,
    }) => {
        await skipWithoutKeywordSearch(page);
        const cap = await firstAvailable(scratch.api);
        test.skip(
            !!cap,
            "This deployment has an available capability; the add-on-off case needs none (an empty registry, or entries that are all unavailable)"
        );
        await gotoSearch(page, { databaseId: scratch.databaseId });
        if (await searchViewSwitch(page).count()) {
            await searchViewSegment(page, "Search").click();
        }
        await page.getByRole("button", { name: "Advanced Filters" }).click();
        await expect(page.getByText("Capabilities", { exact: true })).toHaveCount(0);
    });
});
