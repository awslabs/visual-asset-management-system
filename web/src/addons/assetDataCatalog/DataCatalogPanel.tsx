/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Grid from "@cloudscape-design/components/grid";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import {
    getAssetDataCatalogSchema,
    type DataCatalogSchemaTable,
    type DataCatalogStatus,
} from "./api/assetDataCatalogAPIService";
import type { DataCatalogQueryRequest } from "./dslTypes";
import QueryBuilder from "./QueryBuilder";
import SchemaExplorer from "./SchemaExplorer";

export type DataCatalogScope =
    | { kind: "asset"; databaseId: string; assetId: string; catalogStatus: DataCatalogStatus }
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
    const [, setSubmitted] = useState<DataCatalogQueryRequest | undefined>();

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
                    onSubmit={setSubmitted}
                />
            </SpaceBetween>
        </Grid>
    );
}
