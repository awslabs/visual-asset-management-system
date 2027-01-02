/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The query builder's time range: a date-range picker value and a time column, turned into one
 * `timeRange` predicate that is ANDed with the conditions. The DSL's `from` is inclusive and `to`
 * exclusive (the compiler writes `column >= from AND column < to`), and every instant is UTC, so
 * the picker runs at offset 0 and says so.
 */

import type { DateRangePickerProps } from "@cloudscape-design/components/date-range-picker";
import type { DataCatalogSchemaTable } from "./api/assetDataCatalogAPIService";
import { columnPaths } from "./dslTypes";
import type { ColumnPath, Predicate, ScalarLiteral } from "./dslTypes";

export type TimeRangeValue = DateRangePickerProps.Value;

/** The column of the file index a time range filters on until the user picks another. */
const PREFERRED_TIME_COLUMNS = ["last_modified"];

export const TIME_RANGE_PICKER_STRINGS: DateRangePickerProps.I18nStrings = {
    todayAriaLabel: "Today",
    nextMonthAriaLabel: "Next month",
    previousMonthAriaLabel: "Previous month",
    customRelativeRangeDurationLabel: "Duration",
    customRelativeRangeDurationPlaceholder: "Enter a duration",
    customRelativeRangeOptionLabel: "Custom range",
    customRelativeRangeOptionDescription: "Set a custom range in the past",
    customRelativeRangeUnitLabel: "Unit of time",
    formatRelativeRange: (value) => {
        const unit = value.amount === 1 ? value.unit : `${value.unit}s`;
        return `Last ${value.amount} ${unit}`;
    },
    formatUnit: (unit, value) => (value === 1 ? unit : `${unit}s`),
    dateTimeConstraintText: "Dates are in UTC. Use the format YYYY/MM/DD and 24-hour time.",
    relativeModeTitle: "Relative range",
    absoluteModeTitle: "Absolute range",
    relativeRangeSelectionHeading: "Choose a range",
    startDateLabel: "Start date",
    endDateLabel: "End date",
    startTimeLabel: "Start time",
    endTimeLabel: "End time",
    clearButtonLabel: "All time (clear)",
    cancelButtonLabel: "Cancel",
    applyButtonLabel: "Apply",
};

export const TIME_RANGE_RELATIVE_OPTIONS: DateRangePickerProps.RelativeOption[] = [
    { key: "last-1-hour", amount: 1, unit: "hour", type: "relative" },
    { key: "last-24-hours", amount: 24, unit: "hour", type: "relative" },
    { key: "last-7-days", amount: 7, unit: "day", type: "relative" },
    { key: "last-30-days", amount: 30, unit: "day", type: "relative" },
];

const UNIT_MS: Partial<Record<DateRangePickerProps.TimeUnit, number>> = {
    second: 1_000,
    minute: 60_000,
    hour: 3_600_000,
    day: 86_400_000,
    week: 7 * 86_400_000,
};

/** The start and end (ms since the epoch) of a picker value; `now` anchors a relative range. */
export function timeRangeBounds(
    value: TimeRangeValue,
    now: number
): { start: number; end: number } | null {
    if (value.type === "absolute") {
        const start = Date.parse(value.startDate);
        const end = Date.parse(value.endDate);
        return Number.isNaN(start) || Number.isNaN(end) ? null : { start, end };
    }
    const unitMs = UNIT_MS[value.unit];
    if (unitMs) return { start: now - value.amount * unitMs, end: now };
    // Calendar units, counted back in UTC.
    const start = new Date(now);
    if (value.unit === "month") start.setUTCMonth(start.getUTCMonth() - value.amount);
    else if (value.unit === "year") start.setUTCFullYear(start.getUTCFullYear() - value.amount);
    else return null;
    return { start: start.getTime(), end: now };
}

/** Whether a column can carry a time range (a timestamp or a date). */
export const isTimeColumn = (entry: ColumnPath): boolean =>
    entry.type.kind === "primitive" &&
    (entry.type.name === "timestamp" || entry.type.name === "date");

/** The columns of a table a time range can filter on. */
export function timeColumnsOf(table: DataCatalogSchemaTable | undefined): ColumnPath[] {
    return columnPaths(table).filter(isTimeColumn);
}

/** The column a time range filters on when the user has not chosen: a preferred name, else the first. */
export function defaultTimeColumnPath(columns: ColumnPath[]): string {
    for (const name of PREFERRED_TIME_COLUMNS) {
        if (columns.some((c) => c.path === name)) return name;
    }
    return columns[0]?.path ?? "";
}

const pad = (n: number) => String(n).padStart(2, "0");
const utcDate = (ms: number): string => {
    const d = new Date(ms);
    return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
};

/** A UTC instant as the DSL's timestamp literal text (milliseconds, `Z`). */
export const toTimestampText = (ms: number): string => new Date(ms).toISOString();

/** The `timeRange` predicate for a picker value on a column, or the reason there is none. */
export function timeRangePredicate(
    value: TimeRangeValue,
    column: ColumnPath,
    now: number
): { predicate?: Predicate; error?: string } {
    const bounds = timeRangeBounds(value, now);
    if (!bounds) return { error: "Choose a time range." };
    if (!(bounds.start < bounds.end)) return { error: "The time range must start before it ends." };
    const isDate = column.type.kind === "primitive" && column.type.name === "date";
    let from: ScalarLiteral;
    let to: ScalarLiteral;
    if (isDate) {
        // `to` is exclusive: an end that is not at midnight includes its whole day.
        const endsAtMidnight = bounds.end % 86_400_000 === 0;
        from = { kind: "date", value: utcDate(bounds.start) };
        to = {
            kind: "date",
            value: utcDate(endsAtMidnight ? bounds.end : bounds.end + 86_400_000),
        };
    } else {
        from = { kind: "timestamp", value: toTimestampText(bounds.start) };
        to = { kind: "timestamp", value: toTimestampText(bounds.end) };
    }
    return { predicate: { kind: "timeRange", ref: column.ref, from, to } };
}

/** The picker value (absolute, UTC) for the literals of a `timeRange` predicate. */
export function literalsToPickerValue(
    from: ScalarLiteral,
    to: ScalarLiteral
): TimeRangeValue | null {
    const text = (literal: ScalarLiteral): string | null =>
        typeof literal === "object" && literal !== null && "value" in literal
            ? (literal as { value: string }).value
            : typeof literal === "string"
            ? literal
            : null;
    const start = text(from);
    const end = text(to);
    if (!start || !end) return null;
    const asOffset = (t: string) =>
        /^\d{4}-\d{2}-\d{2}$/.test(t) ? `${t}T00:00:00+00:00` : t.replace(/Z$/, "+00:00");
    return { type: "absolute", startDate: asOffset(start), endDate: asOffset(end) };
}
