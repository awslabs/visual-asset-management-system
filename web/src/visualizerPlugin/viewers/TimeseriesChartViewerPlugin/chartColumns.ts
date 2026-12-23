/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { toChartNumber } from "./downsample";

export interface ChartColumn {
    name: string;
    type: string;
}

const SAMPLE_ROWS = 200;
const INTEGER_TYPES = /(^|[^a-z])(big)?int(eger)?(8|16|32|64)?($|[^a-z])|long/i;
const NUMBER_TYPES = /int|long|double|float|real|decimal|numeric|number/i;
const TIME_TYPES = /timestamp|date|time/i;

/** Whether the column holds numbers a chart can draw, judged from its type and a sample of rows. */
export function isNumeric(column: ChartColumn, index: number, rows: unknown[][]): boolean {
    if (TIME_TYPES.test(column.type)) return true;
    if (NUMBER_TYPES.test(column.type)) return true;
    let seen = 0;
    for (let i = 0; i < Math.min(rows.length, SAMPLE_ROWS); i++) {
        const value = rows[i]?.[index];
        if (value === null || value === undefined) continue;
        if (toChartNumber(value, column.type) === null) return false;
        seen += 1;
    }
    return seen > 0;
}

/** The first timestamp column, else the first integer column, else the first column. */
export function defaultTimeColumn(columns: ChartColumn[]): number {
    const time = columns.findIndex((c) => TIME_TYPES.test(c.type));
    if (time >= 0) return time;
    const integer = columns.findIndex((c) => INTEGER_TYPES.test(c.type));
    return integer >= 0 ? integer : 0;
}

/** The first numeric column other than the time column, or -1. */
export function defaultSeriesColumn(
    columns: ChartColumn[],
    rows: unknown[][],
    timeIndex: number
): number {
    return columns.findIndex((c, i) => i !== timeIndex && isNumeric(c, i, rows));
}
