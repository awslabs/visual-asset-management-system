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
import { holdingSentence } from "./assetCoverage";
import { columnPaths, withFileIndex } from "./dslTypes";

interface ExplorerRow {
    name: string;
    depth: number;
    type: string;
    nullable?: boolean;
    description?: string | null;
}

/** Types of at most this many characters stay on one line, with no break points. */
export const SHORT_TYPE_LENGTH = 24;

/**
 * A type string that wraps only after `<` or `,`. A short type (`SHORT_TYPE_LENGTH` characters or
 * fewer) has no break points, so `array<string>` is never split. A longer type breaks after `<` or
 * `,` only: each piece stays on one line, so a closing `>` never ends up alone.
 */
export function breakableType(text: string): React.ReactNode {
    if (text.length <= SHORT_TYPE_LENGTH) {
        return <span style={{ whiteSpace: "nowrap" }}>{text}</span>;
    }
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
    canSelect,
}: {
    tables: DataCatalogSchemaTable[];
    selectedTable?: string;
    onSelectTable?: (table: string) => void;
    /** Hides the "Query this table" button of a table the scope cannot query from here. */
    canSelect?: (table: string) => boolean;
}): JSX.Element {
    const all = withFileIndex(tables);
    return (
        <SpaceBetween size="xs">
            {all.map((table) => (
                <ExpandableSection
                    key={table.table}
                    headerText={table.table}
                    headerDescription={
                        [
                            table.source ? `Source: ${table.source}` : undefined,
                            holdingSentence(table.assetCount, table.assetCountTruncated),
                        ]
                            .filter(Boolean)
                            .join(". ") || undefined
                    }
                    defaultExpanded={table.table === "file_index" && all.length === 1}
                >
                    <SpaceBetween size="xs">
                        {onSelectTable && (canSelect ? canSelect(table.table) : true) && (
                            <Button onClick={() => onSelectTable(table.table)}>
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
                                    // Wide enough that the header never breaks inside the word.
                                    minWidth: 120,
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
