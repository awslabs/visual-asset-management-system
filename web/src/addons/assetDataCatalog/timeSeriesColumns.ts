/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { DataCatalogSchemaTable } from "./api/assetDataCatalogAPIService";
import { columnPaths, isNumericType, type ColumnPath } from "./dslTypes";

const INTEGER_NAMES = new Set(["tinyint", "smallint", "int", "integer", "bigint"]);
const PREFERRED_TIME_NAMES = [
    "log_time_ns",
    "log_time",
    "publish_time_ns",
    "timestamp",
    "time",
    "ts",
    "stamp",
];

const topLevel = (table: DataCatalogSchemaTable | undefined): ColumnPath[] =>
    columnPaths(table).filter((entry) => !entry.ref.field && !entry.ref.mapKey);

/**
 * The columns a time axis can use: timestamps and dates, and integer columns (nanoseconds, or
 * another epoch unit, since robotics tables store time as a bigint).
 */
export function timeAxisColumns(table: DataCatalogSchemaTable | undefined): ColumnPath[] {
    return topLevel(table).filter(
        (entry) =>
            entry.type.kind === "primitive" &&
            (entry.type.name === "timestamp" ||
                entry.type.name === "date" ||
                INTEGER_NAMES.has(entry.type.name))
    );
}

/** The column to start with: a well-known name, else the first timestamp, else the first one. */
export function defaultTimeAxisColumn(columns: ColumnPath[]): string {
    for (const name of PREFERRED_TIME_NAMES) {
        if (columns.some((c) => c.path === name)) return name;
    }
    const stamp = columns.find((c) => c.type.kind === "primitive" && c.type.name === "timestamp");
    return (stamp ?? columns[0])?.path ?? "";
}

export const isDateColumn = (column: ColumnPath | undefined): boolean =>
    column?.type.kind === "primitive" && column.type.name === "date";

/** Numeric columns other than the time column. */
export function valueColumns(
    table: DataCatalogSchemaTable | undefined,
    timePath: string
): ColumnPath[] {
    return topLevel(table).filter((entry) => entry.path !== timePath && isNumericType(entry.type));
}

/** Columns whose distinct values make the lines: strings, and `asset_id` of a logical table. */
export function groupColumns(
    table: DataCatalogSchemaTable | undefined,
    databaseScope: boolean
): ColumnPath[] {
    const columns = topLevel(table).filter(
        (entry) => entry.type.kind === "primitive" && entry.type.name === "string"
    );
    if (databaseScope && table && !columns.some((c) => c.path === "asset_id")) {
        columns.push({
            path: "asset_id",
            ref: { column: "asset_id" },
            type: { kind: "primitive", name: "string" },
            typeText: "string",
        });
    }
    return columns;
}

/** Whether a table has what the view needs: a time axis column and a numeric column. */
export function canPlotTimeSeries(table: DataCatalogSchemaTable | undefined): boolean {
    if (!table || table.table === "file_index") return false;
    const times = timeAxisColumns(table);
    if (times.length === 0) return false;
    return times.some((t) => valueColumns(table, t.path).length > 0);
}
