/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
    getDataCatalogQueryResults,
    type DataCatalogResultsPage,
} from "./api/assetDataCatalogAPIService";
import {
    buildTableFilesRequest,
    INCLUDED_ASSETS_ROW_LIMIT,
    buildIncludedAssets,
    buildTotalsRequest,
    type IncludedAsset,
    type ResultSet,
} from "./includedAssets";
import { useDataCatalogQuery } from "./useDataCatalogQuery";

export type IncludedAssetsPhase = "idle" | "loading" | "ready" | "failed";

/** The most pages one list read follows (1,000 rows each, so the 10,000-row query limit). */
const MAX_PAGES = 11;
const READ_PAGE_SIZE = 1000;

/** Reads every page of a finished query; `undefined` when a page failed or `signal` aborted. */
async function readAll(queryId: string, signal: AbortSignal): Promise<ResultSet | undefined> {
    let columns: { name: string }[] = [];
    let rows: unknown[][] = [];
    let token: string | undefined;
    for (let page = 0; page < MAX_PAGES; page++) {
        const [ok, result] = await getDataCatalogQueryResults(
            queryId,
            { startingToken: token, pageSize: READ_PAGE_SIZE },
            { signal }
        );
        if (signal.aborted || !ok) return undefined;
        const body = result as DataCatalogResultsPage;
        columns = body.columns;
        rows = rows.concat(body.rows);
        if (!body.NextToken) return { columns, rows };
        token = body.NextToken;
    }
    return { columns, rows };
}

/**
 * The assets with indexed files that a database query searches, read from the file index with two
 * queries: an aggregate of the files per asset, then the files' asset, format and table_names (a
 * file forms a data table when table_names is not empty). It runs only when `load` is
 * called, through the same query routes, throttling and cancel rules as a user's query, and it
 * leaves the user's recent queries alone. A failed per-file query still gives the list.
 */
export function useIncludedAssets(databaseId: string): {
    phase: IncludedAssetsPhase;
    assets: IncludedAsset[];
    error?: string;
    /** The per-file read failed: the data table columns are unknown. */
    formatsMissing: boolean;
    /** The per-file read stopped at the row limit: data table counts are a lower bound. */
    tableFilesPartial: boolean;
    load(): void;
    cancel(): void;
} {
    const totals = useDataCatalogQuery({ databaseId }, { recordHistory: false });
    const formats = useDataCatalogQuery({ databaseId }, { recordHistory: false });
    const [phase, setPhase] = useState<IncludedAssetsPhase>("idle");
    const [assets, setAssets] = useState<IncludedAsset[]>([]);
    const [error, setError] = useState<string | undefined>();
    const [formatsMissing, setFormatsMissing] = useState(false);
    const [tableFilesPartial, setTableFilesPartial] = useState(false);
    const totalsRows = useRef<ResultSet | undefined>(undefined);
    const run = useRef(0);
    const controller = useRef<AbortController | null>(null);

    useEffect(() => () => controller.current?.abort(), []);

    const load = useCallback(() => {
        run.current += 1;
        controller.current?.abort();
        totalsRows.current = undefined;
        setError(undefined);
        setFormatsMissing(false);
        setTableFilesPartial(false);
        setPhase("loading");
        totals.start(buildTotalsRequest());
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    const cancel = useCallback(() => {
        run.current += 1;
        controller.current?.abort();
        totals.cancel();
        formats.cancel();
        setPhase("idle");
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    // The first query finished: read its rows, then start the formats query.
    useEffect(() => {
        if (phase !== "loading") return;
        const own = run.current;
        if (totals.state.phase === "succeeded" && totals.state.queryId && !totalsRows.current) {
            const abort = new AbortController();
            controller.current = abort;
            void readAll(totals.state.queryId, abort.signal).then((result) => {
                if (own !== run.current || abort.signal.aborted) return;
                if (!result) {
                    setError("The list of assets could not be read.");
                    setPhase("failed");
                    return;
                }
                totalsRows.current = result;
                formats.start(buildTableFilesRequest());
            });
        } else if (
            totals.state.phase === "failed" ||
            totals.state.phase === "blocked" ||
            totals.state.phase === "throttled" ||
            totals.state.phase === "cancelled"
        ) {
            setError(totals.state.error ?? "The list of assets could not be read.");
            setPhase("failed");
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [phase, totals.state.phase, totals.state.queryId]);

    // The formats query finished (or failed): the list is ready either way.
    useEffect(() => {
        if (phase !== "loading" || !totalsRows.current) return;
        const own = run.current;
        const done = (rows?: ResultSet) => {
            if (own !== run.current || !totalsRows.current) return;
            setFormatsMissing(!rows);
            setTableFilesPartial(Boolean(rows && rows.rows.length >= INCLUDED_ASSETS_ROW_LIMIT));
            setAssets(buildIncludedAssets(totalsRows.current, rows));
            setPhase("ready");
        };
        if (formats.state.phase === "succeeded" && formats.state.queryId) {
            const abort = new AbortController();
            controller.current = abort;
            void readAll(formats.state.queryId, abort.signal).then((rows) => {
                if (!abort.signal.aborted) done(rows);
            });
        } else if (
            formats.state.phase === "failed" ||
            formats.state.phase === "blocked" ||
            formats.state.phase === "throttled" ||
            formats.state.phase === "cancelled"
        ) {
            done(undefined);
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [phase, formats.state.phase, formats.state.queryId, totalsRows.current]);

    return { phase, assets, error, formatsMissing, tableFilesPartial, load, cancel };
}
