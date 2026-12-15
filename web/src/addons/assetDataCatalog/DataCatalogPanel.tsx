/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Table from "@cloudscape-design/components/table";
import type { DataCatalogSchemaTable, DataCatalogStatus } from "./api/assetDataCatalogAPIService";

export type DataCatalogScope =
    | { kind: "asset"; databaseId: string; assetId: string; catalogStatus: DataCatalogStatus }
    | { kind: "database"; databaseId: string };

/**
 * The tables the scope can be queried through. Task 56a replaces this body with the schema
 * explorer and the query builder. It adds no outer padding: the page and the tab both host it.
 */
export default function DataCatalogPanel({
    tables,
}: {
    scope: DataCatalogScope;
    tables: DataCatalogSchemaTable[];
}): JSX.Element {
    return (
        <SpaceBetween size="s">
            <Table
                variant="embedded"
                items={tables}
                trackBy="table"
                columnDefinitions={[
                    {
                        id: "table",
                        header: "Table",
                        cell: (item: DataCatalogSchemaTable) => item.table,
                    },
                    {
                        id: "columns",
                        header: "Columns",
                        cell: (item: DataCatalogSchemaTable) => item.columns.length || "-",
                    },
                ]}
                empty={<Box textAlign="center">No tables.</Box>}
            />
        </SpaceBetween>
    );
}
