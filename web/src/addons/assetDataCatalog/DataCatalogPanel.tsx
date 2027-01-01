/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ButtonDropdown from "@cloudscape-design/components/button-dropdown";
import Grid from "@cloudscape-design/components/grid";
import SpaceBetween from "@cloudscape-design/components/space-between";
import LiveRegion from "@cloudscape-design/components/live-region";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";
import {
    getAssetDataCatalogSchema,
    type DataCatalogSchemaTable,
    type DataCatalogStatus,
} from "./api/assetDataCatalogAPIService";
import { holdingTotal } from "./assetCoverage";
import { DATA_CATALOG_API_ROUTES } from "./constants";
import { parseQueryJson, withFileIndex } from "./dslTypes";
import type { DataCatalogQueryRequest } from "./dslTypes";
import { lazyWithRetry } from "../../utils/chunkLoadRecovery";
import QueryBuilder from "./QueryBuilder";
import QueryResultsTable from "./QueryResultsTable";
import RefreshFailedLine from "./RefreshFailedLine";
import SchemaExplorer from "./SchemaExplorer";
import { canPlotTimeSeries } from "./timeSeriesColumns";
import { stateFromHash } from "./timeSeriesState";
import { listTransformTables, trajectoryTables } from "./trajectoryColumns";
import {
    CANCEL_DENIED_MESSAGE,
    readQueryHistory,
    useDataCatalogQuery,
} from "./useDataCatalogQuery";

// The time-series view and its chart library load only when it is opened.
const TimeSeriesView = lazyWithRetry(() => import("./TimeSeriesView"), { storage: null });
const TrajectoryView = lazyWithRetry(() => import("./TrajectoryView"), { storage: null });

export type DataCatalogScope =
    | {
          kind: "asset";
          databaseId: string;
          assetId: string;
          catalogStatus: DataCatalogStatus;
          /**
           * The flag of the asset record the API returned. `false` greys Run with the reason; the
           * API still refuses the query, so this only saves the round trip. Unknown (`undefined`)
           * leaves Run to the API.
           */
          isDistributable?: boolean;
      }
    | { kind: "database"; databaseId: string };

/**
 * The schema explorer beside the query builder for a scope. An asset scope reads its columns from
 * the schema route; a database scope takes the tables the page read. It adds no outer
 * padding: the page and the tab both host it.
 */
export default function DataCatalogPanel({
    scope,
    tables,
    view,
    onViewChange,
    schemaVersion,
    queryHeader,
    transformRequest,
    onRestoreRequest,
    runBlockedReason,
    assetNames,
    requestAssetNames,
}: {
    scope: DataCatalogScope;
    tables: DataCatalogSchemaTable[];
    /**
     * The asset tab shows one of two views at a time: `tables` or `query`. The query view, once
     * opened, stays mounted (hidden) so its form and results survive a switch. Without `view`
     * (the database page) the tables and the query sit side by side.
     */
    view?: "tables" | "query";
    /** Asks the host to show another view (the explorer's "Query this table"). */
    onViewChange?: (view: "tables" | "query") => void;
    /**
     * The generation of the catalog build the asset schema belongs to. An asset scope reads its
     * schema again only when this changes (a rebuild), not on every render of the host.
     */
    schemaVersion?: string | number | null;
    /** Shown above the query form (the database page's Assets filter). */
    queryHeader?: React.ReactNode;
    /** Changes the request just before it starts (the Assets filter adds its condition). */
    transformRequest?: (request: DataCatalogQueryRequest) => DataCatalogQueryRequest;
    /**
     * Takes a recent query before it is loaded into the form and returns what the form gets (the
     * database page takes back its Assets filter, the reverse of `transformRequest`).
     */
    onRestoreRequest?: (request: DataCatalogQueryRequest) => DataCatalogQueryRequest;
    /** A reason that greys Run. */
    runBlockedReason?: string;
    /** Asset names for the result rows of a database query (the page resolves them). */
    assetNames?: Record<string, { name?: string }>;
    requestAssetNames?: (assetIds: string[]) => void;
}): JSX.Element {
    const assetId = scope.kind === "asset" ? scope.assetId : undefined;
    const [schemaTables, setSchemaTables] = useState<DataCatalogSchemaTable[] | undefined>(
        scope.kind === "database" ? tables : undefined
    );
    const [schemaError, setSchemaError] = useState<string | undefined>();
    // Set once the query view was shown: from then on it stays mounted, hidden.
    const queryOpened = useRef(false);
    const [table, setTable] = useState("file_index");
    const [restore, setRestore] = useState<
        { key: number; request: DataCatalogQueryRequest } | undefined
    >();
    const [timeSeriesOpen, setTimeSeriesOpen] = useState(false);
    // A link to a time-series view carries its state in the page address; it is read once.
    const linkState = useMemo(() => stateFromHash(window.location.hash), []);
    const linkApplied = useRef(false);
    const [trajectoryOpen, setTrajectoryOpen] = useState(false);
    const queryScope = { databaseId: scope.databaseId, assetId };
    const { state, start, cancel, retry, refresh } = useDataCatalogQuery(queryScope);
    const { loading, failed, can, userId } = useAllowedRoutes({
        databaseId: scope.databaseId,
        assetId,
    });
    const active = state.phase === "starting" || state.phase === "running";
    const cancelReason = routeDisabledReason(
        loading,
        failed,
        can("POST", DATA_CATALOG_API_ROUTES.jobCancel),
        CANCEL_DENIED_MESSAGE
    );
    const history = useMemo(
        () =>
            readQueryHistory(userId).filter(
                (entry) =>
                    entry.scope.databaseId === scope.databaseId && entry.scope.assetId === assetId
            ),
        // The list changes when a query starts: its id enters the history then.
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [state.queryId, scope.databaseId, assetId, userId]
    );
    const restoreEntry = (requestJson: string) => {
        const parsed = parseQueryJson(requestJson);
        if (!parsed.request) return;
        const request = onRestoreRequest ? onRestoreRequest(parsed.request) : parsed.request;
        setRestore({ key: (restore?.key ?? 0) + 1, request });
    };

    const loadSchema = useCallback(async () => {
        if (scope.kind !== "asset") return;
        setSchemaError(undefined);
        const [ok, result] = await getAssetDataCatalogSchema(scope.databaseId, scope.assetId);
        if (ok) setSchemaTables(result.tables);
        else setSchemaError(result.message);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [scope.kind, scope.databaseId, assetId]);

    useEffect(() => {
        if (scope.kind === "database") setSchemaTables(tables);
        else void loadSchema();
        // The asset schema is read on mount and when the build generation changes; the `tables`
        // prop of an asset scope only names the tables and is a new array on every host render.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [scope.kind, scope.kind === "database" ? tables : schemaVersion, loadSchema]);

    // The link names a table: open that table's time-series view, filled in, once the tables are in.
    useEffect(() => {
        if (!linkState || linkApplied.current || !schemaTables) return;
        const named = schemaTables.find((t) => t.table === linkState.table);
        if (!named) return;
        linkApplied.current = true;
        if (!canPlotTimeSeries(named)) return;
        setTable(named.table);
        setTimeSeriesOpen(true);
        if (view) onViewChange?.("query");
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [schemaTables]);

    if (schemaError) {
        return (
            <Alert
                type="error"
                statusIconAriaLabel="Error"
                action={<Button onClick={() => void loadSchema()}>Retry</Button>}
            >
                {schemaError}
            </Alert>
        );
    }
    if (!schemaTables) return <StatusIndicator type="loading">Loading the tables</StatusIndicator>;

    if (view === "query") queryOpened.current = true;
    const timeSeriesTable = schemaTables.find((t) => t.table === table && canPlotTimeSeries(t));
    // A path is one recording's, so only an asset's tab offers it.
    const showTrajectory =
        scope.kind === "asset" &&
        (trajectoryTables(schemaTables).length > 0 || listTransformTables(schemaTables).length > 0);

    const tablesNode = (
        <SchemaExplorer
            tables={schemaTables}
            selectedTable={table}
            // An asset has several tables. A database has file_index, which the form already
            // shows, and the logical tables its assets share; a button on file_index would do nothing.
            onSelectTable={(name) => {
                setTable(name);
                if (view) onViewChange?.("query");
            }}
            canSelect={(name) => scope.kind === "asset" || name !== "file_index"}
        />
    );

    const recentNode = (
        <ButtonDropdown
            items={history.map((entry) => ({
                id: entry.queryId,
                text: `${new Date(entry.startedAt).toLocaleTimeString()} ${
                    parseQueryJson(entry.requestJson).request?.table ?? entry.queryId
                }`,
            }))}
            onItemClick={({ detail }) => {
                const entry = history.find((e) => e.queryId === detail.id);
                if (entry) restoreEntry(entry.requestJson);
            }}
            disabled={history.length === 0}
            data-testid="data-catalog-recent-queries"
        >
            Recent queries (this session)
        </ButtonDropdown>
    );

    const queryNode = (
        <SpaceBetween size="m">
            {queryHeader}
            <QueryBuilder
                scope={scope}
                tables={schemaTables}
                table={table}
                onTableChange={setTable}
                catalogStatus={scope.kind === "asset" ? scope.catalogStatus : undefined}
                running={active}
                restore={restore}
                onSubmit={(request) =>
                    start(transformRequest ? transformRequest(request) : request)
                }
                runBlockedReason={runBlockedReason}
                headerActions={recentNode}
            />
            {timeSeriesTable && (
                <SpaceBetween size="s">
                    <div>
                        <Button
                            onClick={() => setTimeSeriesOpen((open) => !open)}
                            ariaExpanded={timeSeriesOpen}
                            iconName={timeSeriesOpen ? "angle-up" : "angle-down"}
                        >
                            Time series
                        </Button>
                    </div>
                    {timeSeriesOpen && (
                        <Suspense
                            fallback={
                                <StatusIndicator type="loading">Loading the chart</StatusIndicator>
                            }
                        >
                            <TimeSeriesView
                                scope={scope}
                                table={timeSeriesTable}
                                transformRequest={transformRequest}
                                initial={linkState?.table === table ? linkState : undefined}
                                assetNames={assetNames}
                                requestAssetNames={requestAssetNames}
                            />
                        </Suspense>
                    )}
                </SpaceBetween>
            )}
            {showTrajectory && (
                <SpaceBetween size="s">
                    <div>
                        <Button
                            onClick={() => setTrajectoryOpen((open) => !open)}
                            ariaExpanded={trajectoryOpen}
                            iconName={trajectoryOpen ? "angle-up" : "angle-down"}
                            data-testid="trajectory-open"
                        >
                            Trajectory
                        </Button>
                    </div>
                    {trajectoryOpen && (
                        <Suspense
                            fallback={
                                <StatusIndicator type="loading">Loading the path</StatusIndicator>
                            }
                        >
                            <TrajectoryView scope={scope} tables={schemaTables} />
                        </Suspense>
                    )}
                </SpaceBetween>
            )}
            {state.phase !== "idle" && (
                <SpaceBetween size="s">
                    <Box variant="h3">Results</Box>
                    <SpaceBetween size="xs" direction="horizontal" alignItems="center">
                        {state.phase === "starting" && (
                            <StatusIndicator type="loading">Starting the query</StatusIndicator>
                        )}
                        {state.phase === "running" && (
                            <StatusIndicator type="in-progress">Running</StatusIndicator>
                        )}
                        {state.phase === "succeeded" && (
                            <StatusIndicator type="success">Finished</StatusIndicator>
                        )}
                        {state.phase === "cancelled" && (
                            <StatusIndicator type="stopped">Cancelled</StatusIndicator>
                        )}
                        {state.phase === "running" && (
                            <Button
                                onClick={cancel}
                                disabled={cancelReason !== undefined}
                                disabledReason={cancelReason}
                            >
                                Cancel
                            </Button>
                        )}
                    </SpaceBetween>
                    <LiveRegion assertive>
                        {state.error && (
                            <Box
                                color={
                                    state.phase === "throttled"
                                        ? "text-status-warning"
                                        : "text-status-error"
                                }
                                data-testid="data-catalog-query-state"
                            >
                                {state.error}
                            </Box>
                        )}
                    </LiveRegion>
                    {state.phase === "throttled" && (
                        <div>
                            <Button onClick={retry} disabled={!state.canRetry}>
                                Retry
                            </Button>
                        </div>
                    )}
                    {state.pollStopped && (
                        <div>
                            <Button onClick={refresh} iconName="refresh">
                                Refresh
                            </Button>
                        </div>
                    )}
                    {state.refreshError && <RefreshFailedLine message={state.refreshError} />}
                    {state.phase === "succeeded" && state.queryId && state.request && (
                        <QueryResultsTable
                            key={state.queryId}
                            queryId={state.queryId}
                            mode={state.mode ?? state.request.mode ?? "rows"}
                            request={state.request}
                            scope={queryScope}
                            startWarnings={state.warnings}
                            dataScannedInBytes={state.dataScannedInBytes}
                            assetsIncluded={state.assetsIncluded}
                            assetsHolding={
                                scope.kind === "database"
                                    ? holdingTotal(
                                          state.assetsIncluded,
                                          state.assetsExcluded,
                                          state.assetsReadable,
                                          schemaTables.find((t) => t.table === state.request?.table)
                                              ?.assetCount
                                      )
                                    : undefined
                            }
                            assetsExcluded={state.assetsExcluded}
                            assetNames={assetNames}
                            requestAssetNames={requestAssetNames}
                        />
                    )}
                </SpaceBetween>
            )}
        </SpaceBetween>
    );

    if (view) {
        return (
            <>
                <div hidden={view !== "tables"} data-testid="data-catalog-view-tables">
                    <SpaceBetween size="xs">
                        <Box variant="h3">{`Tables (${withFileIndex(schemaTables).length})`}</Box>
                        {tablesNode}
                    </SpaceBetween>
                </div>
                {(view === "query" || queryOpened.current) && (
                    <div hidden={view !== "query"} data-testid="data-catalog-view-query">
                        {queryNode}
                    </div>
                )}
            </>
        );
    }

    return (
        <SpaceBetween size="l">
            <Grid
                gridDefinition={[
                    { colspan: { default: 12, l: 5 } },
                    { colspan: { default: 12, l: 7 } },
                ]}
            >
                <SpaceBetween size="xs">
                    <Box variant="h3">Tables</Box>
                    {tablesNode}
                </SpaceBetween>
                <SpaceBetween size="xs">
                    <Box variant="h3">Query</Box>
                    {queryNode}
                </SpaceBetween>
            </Grid>
        </SpaceBetween>
    );
}
