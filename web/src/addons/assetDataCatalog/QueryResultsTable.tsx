/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { Suspense, useEffect, useRef, useState } from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Link from "@cloudscape-design/components/link";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Table from "@cloudscape-design/components/table";
import { paginationLabels } from "../../common/helpers/labels";
import {
    BUCKET_DISCONNECTED_REASON,
    useBucketDisconnected,
} from "../../context/BucketDisconnectedContext";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";
import {
    getDataCatalogQueryResults,
    type DataCatalogApiFailure,
    type DataCatalogResultsPage,
} from "./api/assetDataCatalogAPIService";
import Synonyms from "../../synonyms";
import { coverageSentence, excludedSentences } from "./assetCoverage";
import type { AssetsExcluded } from "./assetCoverage";
import { DATA_CATALOG_API_ROUTES, assetDataCatalogTabHref } from "./constants";
import { formatCellText, toCsv } from "./csvExport";
import type { DataCatalogQueryRequest } from "./dslTypes";
import { lazyWithRetry } from "../../utils/chunkLoadRecovery";

// The viewer registry is heavy and needed only when files are opened.
const OpenFilesPanel = lazyWithRetry(() => import("./OpenFilesPanel"), { storage: null });
// The chart library is needed only when a result is charted.
const TimeseriesChart = lazyWithRetry(
    () => import("../../visualizerPlugin/viewers/TimeseriesChartViewerPlugin/TimeseriesChart"),
    { storage: null }
);

const PAGE_SIZE = 200;
/** The page size the chart read asks for: the most the results route returns in one page. */
export const CHART_PAGE_SIZE = 1000;
/** The most rows a query can return, which bounds the chart read (10 pages of 1,000). */
const CHART_ROW_CEILING = 10_000;
/** The pause between two page reads of the chart, so the read never runs at full speed. */
export const CHART_PAGE_PAUSE_MS = 250;
/** The longest a throttled (429) chart read waits before its one retry of the page. */
const CHART_THROTTLE_WAIT_MAX_S = 10;

/** Resolves after `ms`, or at once when `signal` aborts. */
const pause = (ms: number, signal: AbortSignal): Promise<void> =>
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
export const OPEN_FILES_DENIED_MESSAGE =
    "You do not have permission to open the files of this query.";

const WARNING_TEXT: Record<string, string> = {
    "catalog:building": "The catalog was still building, so results may be incomplete.",
    "truncated:cells": "Some long values were cut short.",
    "truncated:rows": "Some rows were left out because the result was too large.",
    "truncated:assets":
        "Only some of the assets you may read were queried, because there are too many.",
    "order:perChunk": "The order holds within each part of the result, not across all of it.",
    "approximate:countDistinct": "Distinct counts are approximate.",
    "excluded:quarantined": "Assets in quarantine were left out of the results.",
};

/** A warning code as a sentence; a code this page does not know is shown as it came. */
export function warningText(code: string): string {
    if (WARNING_TEXT[code]) return WARNING_TEXT[code];
    if (code === "ignoredField") return "A field of the request was ignored.";
    if (code.startsWith("ignoredField:"))
        return `The request field "${code.slice("ignoredField:".length)}" was ignored.`;
    return code;
}

const formatBytes = (bytes: number): string => {
    if (bytes < 1024) return `${bytes} bytes`;
    const units = ["KB", "MB", "GB", "TB"];
    let value = bytes;
    let unit = -1;
    while (value >= 1024 && unit < units.length - 1) {
        value /= 1024;
        unit++;
    }
    return `${value.toFixed(1)} ${units[unit]}`;
};

/** What the chart shows, and why it may be less than everything the data holds. */
export function chartCaption(shown: number, limit: number | undefined, warnings: string[]): string {
    const parts = [`Showing ${shown.toLocaleString("en-US")} rows of the query result.`];
    if (limit !== undefined && shown >= limit) {
        parts.push(
            `The result is cut at the limit (${limit.toLocaleString(
                "en-US"
            )} rows). Narrow the time range to see more.`
        );
    }
    if (warnings.includes("truncated:rows")) {
        parts.push("Some rows were left out because the result was too large.");
    }
    return parts.join(" ");
}

interface Props {
    queryId: string;
    mode: string;
    request: DataCatalogQueryRequest;
    scope: { databaseId: string; assetId?: string };
    /** The warnings of the start response (the asset or database query start route). */
    startWarnings?: string[];
    dataScannedInBytes?: number;
    /** A logical-table query: the assets read, the assets the caller may read that hold the table, and what was left out. */
    assetsIncluded?: number;
    assetsHolding?: number;
    assetsExcluded?: AssetsExcluded;
    /** Names of the assets in a database query's rows; an id without a name shows as the id. */
    assetNames?: Record<string, { name?: string }>;
    requestAssetNames?: (assetIds: string[]) => void;
}

export default function QueryResultsTable({
    queryId,
    mode,
    request,
    scope,
    startWarnings,
    dataScannedInBytes,
    assetsIncluded,
    assetsHolding,
    assetsExcluded,
    assetNames,
    requestAssetNames,
}: Props): JSX.Element {
    const bucketDisconnected = useBucketDisconnected();
    const { loading, failed, can } = useAllowedRoutes({
        databaseId: scope.databaseId,
        assetId: scope.assetId,
    });
    const [pageIndex, setPageIndex] = useState(0);
    const [pages, setPages] = useState<DataCatalogResultsPage[]>([]);
    const [tokens, setTokens] = useState<(string | undefined)[]>([undefined]);
    const [failure, setFailure] = useState<DataCatalogApiFailure | undefined>();
    const [reading, setReading] = useState(false);
    const [openFiles, setOpenFiles] = useState(false);
    const [charting, setCharting] = useState(false);
    // The rows the chart plots: the whole result, read page by page when it has more than one page.
    const [chartRows, setChartRows] = useState<unknown[][]>([]);
    const [chartLoading, setChartLoading] = useState(false);
    const [chartStopped, setChartStopped] = useState<"cancelled" | "failed" | null>(null);
    const [chartFailure, setChartFailure] = useState<string | undefined>();
    const chartController = useRef<AbortController | null>(null);
    const controller = useRef<AbortController | null>(null);
    const [readAttempt, setReadAttempt] = useState(0);

    useEffect(() => {
        setPageIndex(0);
        setPages([]);
        setTokens([undefined]);
        setFailure(undefined);
        setCharting(false);
        chartController.current?.abort();
        setChartRows([]);
        setChartLoading(false);
        setChartStopped(null);
        setChartFailure(undefined);
    }, [queryId]);

    // Stop a chart read in flight when the table goes away.
    useEffect(() => () => chartController.current?.abort(), []);

    useEffect(() => {
        if (pages[pageIndex]) return;
        controller.current?.abort();
        const own = new AbortController();
        controller.current = own;
        setReading(true);
        setFailure(undefined);
        void getDataCatalogQueryResults(
            queryId,
            { startingToken: tokens[pageIndex], pageSize: PAGE_SIZE },
            { signal: own.signal }
        ).then(([ok, result]) => {
            if (own.signal.aborted) return;
            setReading(false);
            if (!ok) {
                setFailure(result as DataCatalogApiFailure);
                return;
            }
            const page = result as DataCatalogResultsPage;
            setPages((current) => {
                const next = [...current];
                next[pageIndex] = page;
                return next;
            });
            setTokens((current) => {
                const next = [...current];
                next[pageIndex + 1] = page.NextToken ?? undefined;
                return next;
            });
        });
        return () => own.abort();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [queryId, pageIndex, pages.length, readAttempt]);

    const page = pages[pageIndex];
    const columns = page?.columns ?? [];
    const rows = page?.rows ?? [];
    const warningCodes = Array.from(new Set([...(startWarnings ?? []), ...(page?.warnings ?? [])]));
    const hasNext = Boolean(page?.NextToken);
    // Only a database query that read a logical table has an asset count.
    const coverage = scope.assetId ? undefined : coverageSentence(assetsIncluded, assetsHolding);

    // A database query (no asset in its scope) names each asset beside its id.
    const assetColumn = scope.assetId ? -1 : columns.findIndex((c) => c.name === "asset_id");
    const pageAssetIds =
        assetColumn < 0 ? [] : rows.map((cells) => String(cells[assetColumn] ?? ""));
    const pageAssetKey = pageAssetIds.join("|");
    useEffect(() => {
        if (pageAssetIds.length > 0) requestAssetNames?.(pageAssetIds);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [pageAssetKey]);
    const columnDefinitions = columns.flatMap((column, position) => {
        const plain = {
            id: `c${position}`,
            header: column.name,
            cell: (item: { cells: unknown[] }) => (
                <span style={{ wordBreak: "break-word" }}>
                    {formatCellText(item.cells[position])}
                </span>
            ),
        };
        if (position !== assetColumn) return [plain];
        return [
            plain,
            {
                id: `c${position}-name`,
                header: `${Synonyms.asset} name`,
                cell: (item: { cells: unknown[] }) => {
                    const assetId = String(item.cells[position] ?? "");
                    return assetId ? (
                        <Link href={assetDataCatalogTabHref(scope.databaseId, assetId)}>
                            {assetNames?.[assetId]?.name ?? assetId}
                        </Link>
                    ) : (
                        "-"
                    );
                },
            },
        ];
    });

    /**
     * Reads the whole result for the chart. A one-page result is already loaded. Otherwise the
     * pages come one at a time (1,000 rows each, from the start) until the rows run out, the user
     * cancels, or a read fails; what was read so far is plotted.
     */
    const loadChartRows = async () => {
        chartController.current?.abort();
        const own = new AbortController();
        chartController.current = own;
        setChartStopped(null);
        setChartFailure(undefined);
        const first = pages[0];
        if (first && !first.NextToken) {
            setChartRows(first.rows);
            return;
        }
        setChartLoading(true);
        setChartRows([]);
        let token: string | undefined;
        let collected: unknown[][] = [];
        for (let guard = 0; guard < CHART_ROW_CEILING / CHART_PAGE_SIZE + 2; guard++) {
            const readPage = () =>
                getDataCatalogQueryResults(
                    queryId,
                    { startingToken: token, pageSize: CHART_PAGE_SIZE },
                    { signal: own.signal }
                );
            let [ok, result] = await readPage();
            if (own.signal.aborted) return;
            // A throttled (429) page waits as long as the API says (at most 10 s) and is asked
            // for once more, the way a throttled query start is.
            if (!ok && (result as DataCatalogApiFailure).status === 429) {
                const wait = Math.min(
                    (result as DataCatalogApiFailure).retryAfterSeconds ?? 2,
                    CHART_THROTTLE_WAIT_MAX_S
                );
                await pause(wait * 1000, own.signal);
                if (own.signal.aborted) return;
                [ok, result] = await readPage();
                if (own.signal.aborted) return;
            }
            if (!ok) {
                // A refusal (403), a missing query (404) and a WAF block all stop the read.
                setChartFailure((result as DataCatalogApiFailure).message);
                setChartStopped("failed");
                break;
            }
            const next = result as DataCatalogResultsPage;
            collected = collected.concat(next.rows);
            setChartRows(collected);
            if (!next.NextToken) break;
            token = next.NextToken;
            await pause(CHART_PAGE_PAUSE_MS, own.signal);
            if (own.signal.aborted) return;
        }
        setChartLoading(false);
    };

    const toggleChart = () => {
        if (charting) {
            chartController.current?.abort();
            setChartLoading(false);
            setCharting(false);
            return;
        }
        setCharting(true);
        void loadChartRows();
    };

    const cancelChartRead = () => {
        chartController.current?.abort();
        setChartLoading(false);
        setChartStopped("cancelled");
    };

    const download = () => {
        if (!page) return;
        const blob = new Blob([toCsv(columns, rows)], { type: "text/csv;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.download = `query-${queryId}-page-${pageIndex + 1}.csv`;
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        URL.revokeObjectURL(url);
    };

    const openReason = routeDisabledReason(
        loading,
        failed,
        can("POST", DATA_CATALOG_API_ROUTES.queryResolve),
        OPEN_FILES_DENIED_MESSAGE
    );

    return (
        <SpaceBetween size="s">
            <SpaceBetween size="xs" direction="horizontal">
                <Button onClick={download} disabled={!page || Boolean(failure)}>
                    Download page as CSV
                </Button>
                <Button
                    onClick={toggleChart}
                    disabled={!page || Boolean(failure) || columns.length < 2}
                    iconName="view-vertical"
                    ariaExpanded={charting}
                >
                    Chart results
                </Button>
                {mode === "files" &&
                    (scope.assetId && bucketDisconnected ? (
                        <Box color="text-status-inactive">{BUCKET_DISCONNECTED_REASON}</Box>
                    ) : (
                        <Button
                            onClick={() => setOpenFiles(true)}
                            disabled={openReason !== undefined}
                            disabledReason={openReason}
                        >
                            Open files
                        </Button>
                    ))}
            </SpaceBetween>
            {failure && (
                <SpaceBetween size="xs" direction="horizontal" alignItems="center">
                    <Box color="text-status-error" data-testid="data-catalog-results-error">
                        {failure.message}
                    </Box>
                    <Button onClick={() => setReadAttempt(readAttempt + 1)}>Retry</Button>
                </SpaceBetween>
            )}
            {warningCodes.map((code) => (
                <StatusIndicator key={code} type="warning">
                    {warningText(code)}
                </StatusIndicator>
            ))}
            {page?.truncated && (
                <StatusIndicator type="warning">
                    The result was cut at the limit of the query. Narrow the conditions to see the
                    rest.
                </StatusIndicator>
            )}
            {coverage && (
                <Box color="text-body-secondary" data-testid="data-catalog-asset-coverage">
                    {coverage}
                </Box>
            )}
            {excludedSentences(assetsExcluded).map((text) => (
                <StatusIndicator key={text} type="warning">
                    {text}
                </StatusIndicator>
            ))}
            {dataScannedInBytes !== undefined && (
                <Box color="text-body-secondary">{`Data scanned: ${formatBytes(
                    dataScannedInBytes
                )}`}</Box>
            )}
            {charting && page && (
                <SpaceBetween size="xs">
                    <Box color="text-body-secondary" data-testid="data-catalog-chart-source">
                        {scope.assetId
                            ? `Source: Data Catalog table ${request.table} of this asset.`
                            : `Source: the ${request.table} table of this database's Data Catalog.`}
                    </Box>
                    {chartLoading && (
                        <SpaceBetween size="xs" direction="horizontal" alignItems="center">
                            <StatusIndicator
                                type="loading"
                                data-testid="data-catalog-chart-progress"
                            >
                                {`Loading rows ${chartRows.length.toLocaleString(
                                    "en-US"
                                )} of up to ${(request.limit ?? CHART_ROW_CEILING).toLocaleString(
                                    "en-US"
                                )}`}
                            </StatusIndicator>
                            <Button onClick={cancelChartRead}>Cancel</Button>
                        </SpaceBetween>
                    )}
                    {!chartLoading && (
                        <Box color="text-body-secondary" data-testid="data-catalog-chart-caption">
                            {chartCaption(chartRows.length, request.limit, warningCodes)}
                        </Box>
                    )}
                    {chartStopped === "cancelled" && (
                        <StatusIndicator type="warning">
                            The read was stopped, so the chart shows only the rows read so far.
                        </StatusIndicator>
                    )}
                    {chartStopped === "failed" && (
                        <StatusIndicator type="error">
                            {`The read stopped (${
                                chartFailure ?? "the rows could not be read"
                            }), so the chart shows only the rows read so far.`}
                        </StatusIndicator>
                    )}
                    <div data-testid="data-catalog-results-chart" style={{ height: "360px" }}>
                        <Suspense
                            fallback={<StatusIndicator type="loading">Loading</StatusIndicator>}
                        >
                            <TimeseriesChart columns={columns} rows={chartRows} />
                        </Suspense>
                    </div>
                </SpaceBetween>
            )}
            <Table
                variant="embedded"
                wrapLines
                loading={reading && !page}
                loadingText="Loading results"
                items={rows.map((cells, index) => ({ index, cells }))}
                trackBy="index"
                columnDefinitions={columnDefinitions}
                empty={
                    <Box textAlign="center">
                        {failure ? "No results." : "The query returned no rows."}
                    </Box>
                }
            />
            <SpaceBetween size="xs" direction="horizontal" alignItems="center">
                <Button onClick={() => setPageIndex(pageIndex - 1)} disabled={pageIndex === 0}>
                    {paginationLabels.previousPageLabel}
                </Button>
                <Box>{`Page ${pageIndex + 1}`}</Box>
                <Button onClick={() => setPageIndex(pageIndex + 1)} disabled={!hasNext || reading}>
                    {paginationLabels.nextPageLabel}
                </Button>
            </SpaceBetween>
            {openFiles && (
                <Suspense fallback={<StatusIndicator type="loading">Loading</StatusIndicator>}>
                    <OpenFilesPanel
                        queryId={queryId}
                        request={request}
                        scope={scope}
                        onDismiss={() => setOpenFiles(false)}
                    />
                </Suspense>
            )}
        </SpaceBetween>
    );
}
