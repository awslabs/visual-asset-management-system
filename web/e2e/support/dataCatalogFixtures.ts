/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Real-data subjects for the Asset Data Catalog specs (no request mocks, so they also run through an
 * ALB deployment's service worker). The subject comes from the deployment: an asset whose catalog
 * is ready and holds a table with a time column (an integer or a timestamp) and a numeric column.
 * `E2E_DATA_CATALOG_ASSET="<databaseId>/<assetId>"` (optional) confines the search to one asset.
 * Nothing is created; the spec skips with the reason when no subject exists.
 */

import { expect, type Page } from "@playwright/test";
import { apiContext, gotoFresh } from "./fixtures";

export interface PlottableTable {
    databaseId: string;
    assetId: string;
    table: string;
    timeColumn: string;
    valueColumn: string;
}

const INTEGER = /^(tinyint|smallint|int|integer|bigint)$/;
// The view's rule (timeSeriesColumns.ts looksLikeEpochColumn): an integer is a time axis only when
// its name says it holds epoch time. A text column of dates, a date and a plain counter are not.
const EPOCH_NAME =
    /(^|_)(ns|nanos|nanoseconds|us|micros|microseconds|ms|millis|milliseconds|s|sec|secs|seconds|epoch|time|timestamp|ts|stamp)$/;
const isTimeAxis = (c: { name: string; type: string }): boolean =>
    c.type === "timestamp" || (INTEGER.test(c.type) && EPOCH_NAME.test(c.name.toLowerCase()));
const NUMERIC = /^(tinyint|smallint|int|integer|bigint|float|real|double|decimal.*)$/;
const PREFERRED_TIME = [
    "log_time_ns",
    "log_time",
    "publish_time_ns",
    "timestamp",
    "time",
    "ts",
    "stamp",
];
const MAX_DATABASES = 6;
const MAX_ASSETS = 40;

// The scan's subject, kept for the worker: the tests of a run share one subject and the scan's
// status and schema reads are not repeated. The scan starts no query, so it takes no query slot.
let plottable: PlottableTable | undefined;

/** The first asset whose ready catalog holds a plottable table, in a bounded scan. */
export async function findPlottableTable(page: Page): Promise<PlottableTable | null> {
    if (plottable) return plottable;
    const found = await findTable(page, (columns) => {
        const times = columns.filter(isTimeAxis);
        const time =
            PREFERRED_TIME.map((n) => times.find((c) => c.name === n)).find(Boolean) ??
            times.find((c) => c.type === "timestamp") ??
            times[0];
        const value = columns.find((c) => c.name !== time?.name && NUMERIC.test(c.type));
        return time && value ? { timeColumn: time.name, valueColumn: value.name } : null;
    });
    // A miss is not kept: the next test looks again (the sign-in may not have been ready).
    if (found) plottable = found;
    return found;
}

type ColumnPick = (
    columns: { name: string; type: string }[]
) => { timeColumn: string; valueColumn: string } | null;

async function findTable(page: Page, pick: ColumnPick): Promise<PlottableTable | null> {
    const ctx = await apiContext(page);
    if (!ctx) return null;
    const headers = { Authorization: `Bearer ${ctx.token}` };
    const get = async (path: string): Promise<any> => {
        const r = await page.request.get(`${ctx.base}${path}`, { headers });
        if (!r.ok()) return null;
        const b = await r.json().catch(() => null);
        return b?.message ?? b ?? null;
    };
    const itemsOf = (body: any): any[] => {
        const items = body?.Items ?? body?.items ?? body ?? [];
        return Array.isArray(items) ? items : [];
    };

    const targets: { databaseId: string; assetId: string }[] = [];
    const forced = process.env.E2E_DATA_CATALOG_ASSET;
    if (forced) {
        const [databaseId, assetId] = forced.split("/");
        if (databaseId && assetId) targets.push({ databaseId, assetId });
    } else {
        for (const db of itemsOf(await get("/database")).slice(0, MAX_DATABASES)) {
            if (!db?.databaseId) continue;
            for (const a of itemsOf(await get(`/database/${db.databaseId}/assets`)).slice(
                0,
                MAX_ASSETS
            )) {
                if (a?.assetId) targets.push({ databaseId: db.databaseId, assetId: a.assetId });
            }
        }
    }

    for (const { databaseId, assetId } of targets) {
        const base = `/addon/data-catalog/database/${encodeURIComponent(
            databaseId
        )}/assets/${encodeURIComponent(assetId)}`;
        const status = await get(`${base}/status`);
        if (
            status?.catalogStatus !== "ready" ||
            !Array.isArray(status?.tables) ||
            !status.tables.length
        ) {
            continue;
        }
        const schema = await get(`${base}/schema`);
        for (const table of schema?.tables ?? []) {
            if (table?.table === "file_index") continue;
            const columns: { name: string; type: string }[] = table?.columns ?? [];
            const picked = pick(columns);
            if (picked) return { databaseId, assetId, table: table.table, ...picked };
        }
    }
    return null;
}

/**
 * The first ready catalogued table that holds a position struct (`position` or `translation` with
 * numeric x, y and z, as an odometry or pose topic of a ROS 2 bag has) or is a derived transforms
 * table (`tf_transforms`), and a time axis column.
 */
export async function findPositionTable(page: Page): Promise<PlottableTable | null> {
    return findTable(page, (columns) => {
        const holdsPosition = columns.some((c) =>
            /(position|translation):struct<x:(float|double),y:(float|double),z:(float|double)>/.test(
                c.type.replace(/\s/g, "")
            )
        );
        // The derived transforms table of a /tf topic (one row per transform) also holds a path.
        const names = new Set(columns.map((c) => c.name));
        const holdsTransforms = ["parent_frame_id", "child_frame_id", "translation_x"].every((n) =>
            names.has(n)
        );
        const time = columns.find((c) => c.name === "log_time_ns") ?? columns.find(isTimeAxis);
        return (holdsPosition || holdsTransforms) && time
            ? { timeColumn: time.name, valueColumn: "" }
            : null;
    });
}

/**
 * The first ready catalogued table with a numeric column and no time axis column (for example a
 * CSV whose time column is text), in the same bounded scan; null when there is none.
 */
export async function findTableWithoutTimeAxis(page: Page): Promise<PlottableTable | null> {
    return findTable(page, (columns) => {
        if (columns.some(isTimeAxis)) return null;
        const value = columns.find((c) => NUMERIC.test(c.type));
        return value ? { timeColumn: "", valueColumn: value.name } : null;
    });
}

/** Opens the asset's Data Catalog tab on the table's Time series view (the range picker is shown). */
export async function openTimeSeries(page: Page, subject: PlottableTable): Promise<void> {
    await gotoFresh(
        page,
        `/#/databases/${encodeURIComponent(subject.databaseId)}/assets/${encodeURIComponent(
            subject.assetId
        )}?tab=assetDataCatalog`
    );
    const tables = page.getByRole("button", { name: "Tables", exact: true });
    await expect(tables).toBeVisible({ timeout: 60_000 });
    await tables.click();
    const section = page.getByRole("button", { name: new RegExp(`^${subject.table}\\b`) }).first();
    await section.click();
    await page
        .getByTestId("data-catalog-view-tables")
        .getByRole("button", { name: "Query this table" })
        .first()
        .click();
    const open = page.getByRole("button", { name: "Time series" });
    await expect(open).toBeVisible({ timeout: 30_000 });
    await open.click();
    await expect(page.getByRole("button", { name: "Plot" })).toBeVisible({ timeout: 30_000 });
}

/** Picks a range by its label in the view's Range select. */
export async function chooseRange(page: Page, label: string): Promise<void> {
    await page
        .getByRole("button", { name: /^Range/ })
        .first()
        .click();
    await page.getByRole("option", { name: label, exact: true }).click();
}

/** Plots and waits for the plot, the empty line or an error; returns which one came. */
export async function plotAndWait(page: Page): Promise<"plotted" | "empty" | "failed"> {
    for (let attempt = 0; ; attempt++) {
        const outcome = await plotOnce(page);
        if (outcome !== "failed" || attempt >= SLOT_WAITS_MS.length) return outcome;
        if (!(await waitingForSlot(page))) return outcome;
        // Both of this user's query slots are taken, usually by an earlier test's query that is
        // still finishing on the server: wait, then Plot again.
        await page.waitForTimeout(SLOT_WAITS_MS[attempt]);
    }
}

/**
 * The waits before Plot is selected again after "Too many concurrent queries" (the API's limit is
 * two running queries per user): 5, 10, 20 and 30 seconds, about a minute in all.
 */
const SLOT_WAITS_MS = [5_000, 10_000, 20_000, 30_000];
const CONCURRENCY_LIMIT_TEXT = /Too many concurrent queries/;

function outcomes(page: Page) {
    return {
        plotted: page.getByTestId("timeseries-view"),
        empty: page.getByText(/No buckets in this range/),
        failed: page
            .getByTestId("timeseries-query-error")
            .or(page.getByTestId("timeseries-read-error")),
    };
}

async function plotOnce(page: Page): Promise<"plotted" | "empty" | "failed"> {
    await page.getByRole("button", { name: "Plot" }).click();
    const { plotted, empty, failed } = outcomes(page);
    await expect(plotted.or(empty).or(failed).first()).toBeVisible({ timeout: 180_000 });
    if (await plotted.isVisible()) return "plotted";
    if (await empty.isVisible()) return "empty";
    return "failed";
}

/** True when the view's error says the user's concurrent-query limit is reached. */
async function waitingForSlot(page: Page): Promise<boolean> {
    const texts = await outcomes(page)
        .failed.allTextContents()
        .catch(() => [] as string[]);
    return texts.some((text) => CONCURRENCY_LIMIT_TEXT.test(text));
}

/**
 * After a zoom or pan: the new buckets, or the line that the zoomed window holds none (the data can
 * lie on both sides of a gap). A throttled zoom keeps the last plot, so its caption also counts.
 */
export async function waitForZoomedPlot(page: Page): Promise<"plotted" | "emptyWindow"> {
    const caption = page.getByTestId("timeseries-caption");
    const emptyWindow = page.getByTestId("timeseries-zoom-empty");
    // The last plot stays up while the zoom query runs; wait for the query and its read to end.
    await expect(page.getByText("Reading the buckets")).toBeHidden({ timeout: 180_000 });
    await expect(caption.or(emptyWindow).first()).toBeVisible({ timeout: 180_000 });
    return (await emptyWindow.isVisible()) ? "emptyWindow" : "plotted";
}
