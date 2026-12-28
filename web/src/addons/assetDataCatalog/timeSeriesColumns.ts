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

/**
 * Integer column names that hold epoch time: the extractor's `log_time_ns` and `publish_time_ns`,
 * and names that end in a time unit or name time (`stamp_us`, `t_ms`, `epoch`, `time`,
 * `timestamp`, `ts`, `created_at_s`). A plain counter or a measurement (`x`, `count`, `id`) is
 * never a time axis: bucketing it plots nonsense and the API refuses a time range on it.
 */
const EPOCH_NAME =
    /(^|_)(ns|nanos|nanoseconds|us|micros|microseconds|ms|millis|milliseconds|s|sec|secs|seconds|epoch|time|timestamp|ts|stamp)$/;

/** True when an integer column's name says it holds epoch time. */
export const looksLikeEpochColumn = (name: string): boolean => EPOCH_NAME.test(name.toLowerCase());

/** The no-time-column message: the table has numbers to plot but no column to plot them over. */
export const NO_TIME_COLUMN_TEXT =
    "This table has no column the time series can use as its time axis: a timestamp column, or an integer column of epoch time whose name says so (for example log_time_ns or stamp_ms). A text column that holds dates is not one; catalogue it as a timestamp to plot it.";

const topLevel = (table: DataCatalogSchemaTable | undefined): ColumnPath[] =>
    columnPaths(table).filter((entry) => !entry.ref.field && !entry.ref.mapKey);

/**
 * The columns a time axis can use: timestamps, and integer columns whose name says they hold epoch
 * time (`looksLikeEpochColumn`; robotics tables store time as a bigint). Strings, dates (the
 * bucket projection takes none), decimals and other integers are left out.
 */
export function timeAxisColumns(table: DataCatalogSchemaTable | undefined): ColumnPath[] {
    return topLevel(table).filter(
        (entry) =>
            entry.type.kind === "primitive" &&
            (entry.type.name === "timestamp" ||
                (INTEGER_NAMES.has(entry.type.name) && looksLikeEpochColumn(entry.path)))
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

export const isTimestampColumn = (column: ColumnPath | undefined): boolean =>
    column?.type.kind === "primitive" && column.type.name === "timestamp";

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

/**
 * Whether the view is offered for a table: any table but `file_index` with a numeric column. A
 * table without a time axis column still gets the view, which then says why it cannot plot.
 */
export function canPlotTimeSeries(table: DataCatalogSchemaTable | undefined): boolean {
    if (!table || table.table === "file_index") return false;
    return topLevel(table).some((entry) => isNumericType(entry.type));
}

/** Whether the table has a time axis column and a numeric column to plot over it. */
export function hasPlottableTimeAxis(table: DataCatalogSchemaTable | undefined): boolean {
    if (!table || table.table === "file_index") return false;
    return timeAxisColumns(table).some((t) => valueColumns(table, t.path).length > 0);
}
