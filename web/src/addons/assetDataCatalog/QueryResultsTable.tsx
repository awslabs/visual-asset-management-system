/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { Suspense, useEffect, useRef, useState } from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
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
import { DATA_CATALOG_API_ROUTES } from "./constants";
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

interface Props {
    queryId: string;
    mode: string;
    request: DataCatalogQueryRequest;
    scope: { databaseId: string; assetId?: string };
    /** The warnings of the start response (the asset or database query start route). */
    startWarnings?: string[];
    dataScannedInBytes?: number;
}

export default function QueryResultsTable({
    queryId,
    mode,
    request,
    scope,
    startWarnings,
    dataScannedInBytes,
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
    const controller = useRef<AbortController | null>(null);
    const [readAttempt, setReadAttempt] = useState(0);

    useEffect(() => {
        setPageIndex(0);
        setPages([]);
        setTokens([undefined]);
        setFailure(undefined);
        setCharting(false);
    }, [queryId]);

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
                    onClick={() => setCharting((shown) => !shown)}
                    disabled={!page || Boolean(failure) || columns.length < 2}
                    iconName="view-vertical"
                    ariaExpanded={charting}
                >
                    Chart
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
            {dataScannedInBytes !== undefined && (
                <Box color="text-body-secondary">{`Data scanned: ${formatBytes(
                    dataScannedInBytes
                )}`}</Box>
            )}
            {charting && page && (
                <div data-testid="data-catalog-results-chart" style={{ height: "360px" }}>
                    <Suspense fallback={<StatusIndicator type="loading">Loading</StatusIndicator>}>
                        <TimeseriesChart columns={columns} rows={rows} />
                    </Suspense>
                </div>
            )}
            <Table
                variant="embedded"
                wrapLines
                loading={reading && !page}
                loadingText="Loading results"
                items={rows.map((cells, index) => ({ index, cells }))}
                trackBy="index"
                columnDefinitions={columns.map((column, position) => ({
                    id: `c${position}`,
                    header: column.name,
                    cell: (item: { cells: unknown[] }) => (
                        <span style={{ wordBreak: "break-word" }}>
                            {formatCellText(item.cells[position])}
                        </span>
                    ),
                }))}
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
