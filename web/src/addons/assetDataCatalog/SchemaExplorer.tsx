/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Table from "@cloudscape-design/components/table";
import type { DataCatalogSchemaTable } from "./api/assetDataCatalogAPIService";
import { columnPaths, withFileIndex } from "./dslTypes";

interface ExplorerRow {
    name: string;
    depth: number;
    type: string;
    nullable?: boolean;
    description?: string | null;
}

/**
 * A type string that wraps only after `<` or `,`. Each piece stays on one line, so a closing `>`
 * never ends up alone: `array<string>` is never split, and `map<string,array<bigint>>` can break
 * after `map<` and after `string,`.
 */
export function breakableType(text: string): React.ReactNode {
    const pieces = text.match(/[^<,]*[<,]|[^<,]+$/g) ?? [text];
    return pieces.map((piece, i) => (
        <React.Fragment key={i}>
            {i > 0 && <wbr />}
            <span style={{ whiteSpace: "nowrap" }}>{piece}</span>
        </React.Fragment>
    ));
}

/** Text that may break after an underscore, a dot or a comma, so a long name wraps at a word. */
export function breakable(text: string): React.ReactNode {
    return (text.match(/[^_.,]+[_.,]*|[_.,]+/g) ?? [text]).map((part, i) => (
        <React.Fragment key={i}>
            {i > 0 && <wbr />}
            {part}
        </React.Fragment>
    ));
}

/** The rows of one table: each column, then each struct field under it (to the type depth limit). */
function rowsOf(table: DataCatalogSchemaTable): ExplorerRow[] {
    const byName = new Map(table.columns.map((column) => [column.name, column]));
    return columnPaths(table).map((entry) => {
        const topLevel = !entry.ref.field;
        const column = byName.get(entry.ref.column);
        return {
            name: entry.path,
            depth: entry.ref.field?.length ?? 0,
            type: entry.typeText,
            nullable: topLevel ? column?.nullable : undefined,
            description: topLevel ? column?.description : undefined,
        };
    });
}

const yesNo = (value: boolean | undefined): string =>
    value === undefined ? "-" : value ? "Yes" : "No";

/**
 * The tables of the scope and their columns, with nested types expanded. `file_index` is listed
 * even when the API leaves it out. It adds no outer padding and offers no column sorting.
 */
export default function SchemaExplorer({
    tables,
    selectedTable,
    onSelectTable,
}: {
    tables: DataCatalogSchemaTable[];
    selectedTable?: string;
    onSelectTable?: (table: string) => void;
}): JSX.Element {
    const all = withFileIndex(tables);
    return (
        <SpaceBetween size="xs">
            {all.map((table) => (
                <ExpandableSection
                    key={table.table}
                    headerText={table.table}
                    headerDescription={table.source ? `Source: ${table.source}` : undefined}
                    defaultExpanded={table.table === "file_index" && all.length === 1}
                >
                    <SpaceBetween size="xs">
                        {onSelectTable && (
                            <Button
                                onClick={() => onSelectTable(table.table)}
                                disabled={selectedTable === table.table}
                            >
                                Query this table
                            </Button>
                        )}
                        <Table
                            variant="embedded"
                            wrapLines
                            items={rowsOf(table)}
                            trackBy="name"
                            columnDefinitions={[
                                {
                                    id: "name",
                                    header: "Column",
                                    minWidth: 180,
                                    cell: (row: ExplorerRow) => (
                                        <span
                                            style={{
                                                paddingLeft: `${row.depth * 12}px`,
                                                overflowWrap: "break-word",
                                            }}
                                        >
                                            {breakable(row.name)}
                                        </span>
                                    ),
                                },
                                {
                                    id: "type",
                                    header: "Type",
                                    minWidth: 120,
                                    cell: (row: ExplorerRow) => (
                                        <span>{breakableType(row.type)}</span>
                                    ),
                                },
                                {
                                    id: "nullable",
                                    header: "Nullable",
                                    // Wide enough that the header never breaks inside the word.
                                    minWidth: 110,
                                    cell: (row: ExplorerRow) => yesNo(row.nullable),
                                },
                                {
                                    id: "description",
                                    header: "Description",
                                    cell: (row: ExplorerRow) => row.description || "-",
                                },
                            ]}
                            empty={<Box textAlign="center">No columns.</Box>}
                        />
                    </SpaceBetween>
                </ExpandableSection>
            ))}
        </SpaceBetween>
    );
}
