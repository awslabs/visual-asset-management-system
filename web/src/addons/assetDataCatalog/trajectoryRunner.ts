/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Runs one catalog query to its end and reads its rows: start through the asset query route, poll
 * the status route, read the result pages. Every call goes through the existing authorized routes;
 * the API decides and this file only reports what it answered. The view needs three queries in a
 * row (the frames, the time span, the path), so it uses this runner and not the single-query hook.
 */

import {
    getDataCatalogQuery,
    getDataCatalogQueryResults,
    startAssetDataCatalogQuery,
    type DataCatalogResultsPage,
} from "./api/assetDataCatalogAPIService";
import { nextPollDelayMs } from "./constants";
import { toRequestBody, type DataCatalogQueryRequest } from "./dslTypes";

export interface CatalogRows {
    columns: { name: string; type: string }[];
    rows: unknown[][];
    warnings: string[];
    truncated: boolean;
}

export type CatalogRun = { ok: true; value: CatalogRows } | { ok: false; message: string };

const PAGE_SIZE = 1000;
/** Pages read per query: enough for a path of 5,000 points. */
const MAX_PAGES = 7;
/** The wait for one query, so a stuck one ends the run with a message. */
export const QUERY_WAIT_LIMIT_MS = 5 * 60 * 1000;

const wait = (ms: number, signal: AbortSignal): Promise<void> =>
    new Promise((resolve) => {
        if (signal.aborted) return resolve();
        const timer = setTimeout(resolve, ms);
        signal.addEventListener(
            "abort",
            () => {
                clearTimeout(timer);
                resolve();
            },
            { once: true }
        );
    });

export const RUN_CANCELLED = "The run was cancelled.";

export async function runAssetQuery(
    databaseId: string,
    assetId: string,
    request: DataCatalogQueryRequest,
    signal: AbortSignal,
    sleep: (ms: number, signal: AbortSignal) => Promise<void> = wait
): Promise<CatalogRun> {
    const [started, start] = await startAssetDataCatalogQuery(
        databaseId,
        assetId,
        toRequestBody(request)
    );
    if (signal.aborted) return { ok: false, message: RUN_CANCELLED };
    if (!started) return { ok: false, message: start.message };
    const queryId = start.queryId;

    let waited = 0;
    for (let attempt = 0; ; attempt++) {
        const delay = nextPollDelayMs(attempt);
        await sleep(delay, signal);
        waited += delay;
        if (signal.aborted) return { ok: false, message: RUN_CANCELLED };
        const [ok, status] = await getDataCatalogQuery(queryId, { signal });
        if (signal.aborted) return { ok: false, message: RUN_CANCELLED };
        if (!ok) return { ok: false, message: status.message };
        if (status.status === "SUCCEEDED") break;
        if (status.status === "FAILED") {
            return { ok: false, message: status.message || "The query failed." };
        }
        if (status.status === "CANCELLED")
            return { ok: false, message: "The query was cancelled." };
        if (waited > QUERY_WAIT_LIMIT_MS) {
            return { ok: false, message: "The query took too long. Try again in a moment." };
        }
    }

    let columns: { name: string; type: string }[] = [];
    let rows: unknown[][] = [];
    let token: string | undefined;
    let truncated = false;
    const warnings = new Set<string>(start.warnings ?? []);
    for (let page = 0; page < MAX_PAGES; page++) {
        const [ok, body] = await getDataCatalogQueryResults(
            queryId,
            { startingToken: token, pageSize: PAGE_SIZE },
            { signal }
        );
        if (signal.aborted) return { ok: false, message: RUN_CANCELLED };
        if (!ok) return { ok: false, message: body.message };
        const result = body as DataCatalogResultsPage;
        columns = result.columns;
        rows = rows.concat(result.rows);
        truncated = truncated || result.truncated === true;
        (result.warnings ?? []).forEach((warning) => warnings.add(warning));
        if (!result.NextToken)
            return { ok: true, value: { columns, rows, warnings: [...warnings], truncated } };
        token = result.NextToken;
    }
    return { ok: true, value: { columns, rows, warnings: [...warnings], truncated: true } };
}
