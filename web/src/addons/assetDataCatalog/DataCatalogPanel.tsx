/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Grid from "@cloudscape-design/components/grid";
import SpaceBetween from "@cloudscape-design/components/space-between";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import LiveRegion from "@cloudscape-design/components/live-region";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";
import {
    getAssetDataCatalogSchema,
    type DataCatalogSchemaTable,
    type DataCatalogStatus,
} from "./api/assetDataCatalogAPIService";
import { DATA_CATALOG_API_ROUTES } from "./constants";
import { parseQueryJson } from "./dslTypes";
import type { DataCatalogQueryRequest } from "./dslTypes";
import QueryBuilder from "./QueryBuilder";
import QueryResultsTable from "./QueryResultsTable";
import RefreshFailedLine from "./RefreshFailedLine";
import SchemaExplorer from "./SchemaExplorer";
import {
    CANCEL_DENIED_MESSAGE,
    readQueryHistory,
    useDataCatalogQuery,
} from "./useDataCatalogQuery";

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
 * the schema route (A2); a database scope takes the tables the page read (A5). It adds no outer
 * padding: the page and the tab both host it.
 */
export default function DataCatalogPanel({
    scope,
    tables,
}: {
    scope: DataCatalogScope;
    tables: DataCatalogSchemaTable[];
}): JSX.Element {
    const assetId = scope.kind === "asset" ? scope.assetId : undefined;
    const [schemaTables, setSchemaTables] = useState<DataCatalogSchemaTable[] | undefined>(
        scope.kind === "database" ? tables : undefined
    );
    const [schemaError, setSchemaError] = useState<string | undefined>();
    const [table, setTable] = useState("file_index");
    const [restore, setRestore] = useState<
        { key: number; request: DataCatalogQueryRequest } | undefined
    >();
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
        can("DELETE", DATA_CATALOG_API_ROUTES.query),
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
        if (parsed.request) setRestore({ key: (restore?.key ?? 0) + 1, request: parsed.request });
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
    }, [scope.kind, tables, loadSchema]);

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
                    <SchemaExplorer
                        tables={schemaTables}
                        selectedTable={table}
                        onSelectTable={setTable}
                    />
                </SpaceBetween>
                <SpaceBetween size="xs">
                    <Box variant="h3">Query</Box>
                    <QueryBuilder
                        scope={scope}
                        tables={schemaTables}
                        table={table}
                        onTableChange={setTable}
                        catalogStatus={scope.kind === "asset" ? scope.catalogStatus : undefined}
                        running={active}
                        restore={restore}
                        onSubmit={start}
                    />
                </SpaceBetween>
            </Grid>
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
                        />
                    )}
                </SpaceBetween>
            )}
            {history.length > 0 && (
                <ExpandableSection headerText="Recent queries (this session)">
                    <SpaceBetween size="xxs">
                        {history.map((entry) => (
                            <Button
                                key={entry.queryId}
                                variant="link"
                                onClick={() => restoreEntry(entry.requestJson)}
                            >
                                {`${new Date(entry.startedAt).toLocaleTimeString()} ${
                                    parseQueryJson(entry.requestJson).request?.table ??
                                    entry.queryId
                                }`}
                            </Button>
                        ))}
                    </SpaceBetween>
                </ExpandableSection>
            )}
        </SpaceBetween>
    );
}
