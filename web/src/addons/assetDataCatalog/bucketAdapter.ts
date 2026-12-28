/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The one place that knows the server-side time bucket of the query DSL. A `bucket` projection in
 * aggregate mode returns the start of each row's bucket:
 *
 * - on an integer time column, `{ kind: "bucket", ref, width, as }` with `width` in the column's
 *   own unit (nanoseconds for `log_time_ns`); the start comes back as an integer;
 * - on a timestamp column, `{ kind: "bucket", ref, unit, as }` with `unit` one of second, minute,
 *   hour or day (width 1); the start comes back as a timestamp.
 *
 * The bucket is grouped by itself, so it is not in `groupBy`; the series column is. The range is a
 * top-level `timeRange` on the same column: integers in the column's unit, or timestamp literals.
 * If the backend contract changes, this file is the one to change.
 */

import type { ColumnRef, DataCatalogQueryRequest, Predicate, Projection } from "./dslTypes";

/** The unit an integer time column counts in. */
export type IntegerTimeUnit = "ns" | "us" | "ms" | "s";
export type CalendarUnit = "second" | "minute" | "hour" | "day";

/** How the view's time column holds time. */
export type TimeAxis = { kind: "timestamp" } | { kind: "integer"; unit: IntegerTimeUnit };

/** A bucket width in milliseconds of real time; the request writes it in the column's terms. */
export type BucketWidthMs = number;

/** The alias of the bucket start column in a result. */
export const BUCKET_ALIAS = "bucket_start";
/** The warning the start answer carries when the range spans more buckets than the limit. */
export const BUCKETS_OVER_LIMIT_WARNING = "buckets:overLimit";
/** The most rows a query returns (the DSL limit), and so the most buckets times series. */
export const BUCKET_ROW_CEILING = 10_000;
/** The most buckets one series gets when the width is chosen automatically. */
export const BUCKET_TARGET_PER_SERIES = 1_000;

export const BUCKET_AGGREGATES = ["avg", "min", "max"] as const;
export type BucketAggregate = (typeof BUCKET_AGGREGATES)[number];

const UNIT_MS_OF: Record<IntegerTimeUnit, number> = { ns: 1e-6, us: 1e-3, ms: 1, s: 1000 };
/** Whole column units per millisecond, as integers, for exact bigint arithmetic. */
const PER_MS: Record<IntegerTimeUnit, bigint> = {
    ns: BigInt(1_000_000),
    us: BigInt(1000),
    ms: BigInt(1),
    s: BigInt(0),
};
const CALENDAR_MS: Record<CalendarUnit, number> = {
    second: 1000,
    minute: 60_000,
    hour: 3_600_000,
    day: 86_400_000,
};
export const CALENDAR_UNITS: CalendarUnit[] = ["second", "minute", "hour", "day"];

/** The widths an integer column can choose from, in milliseconds (a readable step of every scale). */
export const BUCKET_LADDER_MS = [
    1, 5, 10, 50, 100, 500, 1000, 2000, 5000, 10_000, 15_000, 30_000, 60_000, 300_000, 600_000,
    900_000, 1_800_000, 3_600_000, 7_200_000, 21_600_000, 43_200_000, 86_400_000, 604_800_000,
];

/** The widths a column can take: the ladder for an integer column, the four units for a timestamp. */
export function widthChoicesMs(axis: TimeAxis): number[] {
    if (axis.kind === "timestamp") return CALENDAR_UNITS.map((u) => CALENDAR_MS[u]);
    // A column that counts in seconds cannot hold a bucket under one second.
    return axis.unit === "s" ? BUCKET_LADDER_MS.filter((ms) => ms % 1000 === 0) : BUCKET_LADDER_MS;
}

export function bucketLabel(ms: number): string {
    if (ms % 86_400_000 === 0) return `${ms / 86_400_000} d`;
    if (ms % 3_600_000 === 0) return `${ms / 3_600_000} h`;
    if (ms % 60_000 === 0) return `${ms / 60_000} min`;
    if (ms % 1000 === 0) return `${ms / 1000} s`;
    return `${ms} ms`;
}

/**
 * The smallest width the column can take that keeps every series at or under its share of the row
 * ceiling and under `BUCKET_TARGET_PER_SERIES` buckets; the widest when none does.
 */
export function chooseBucketMs(rangeMs: number, seriesCount: number, axis: TimeAxis): number {
    const share = Math.floor(BUCKET_ROW_CEILING / Math.max(1, seriesCount));
    const perSeries = Math.max(1, Math.min(BUCKET_TARGET_PER_SERIES, share));
    const choices = widthChoicesMs(axis);
    for (const step of choices) {
        if (Math.ceil(rangeMs / step) <= perSeries) return step;
    }
    return choices[choices.length - 1];
}

/** True when a width gives more buckets than the row ceiling allows for `seriesCount` lines. */
export function bucketTooFine(rangeMs: number, widthMs: number, seriesCount: number): boolean {
    return Math.ceil(rangeMs / widthMs) * Math.max(1, seriesCount) > BUCKET_ROW_CEILING;
}

/** The integer column unit a name suggests (`log_time_ns` is nanoseconds); nanoseconds otherwise. */
export function guessIntegerUnit(columnName: string): IntegerTimeUnit {
    const name = columnName.toLowerCase();
    if (/(^|_)(ns|nanos|nanoseconds)$/.test(name)) return "ns";
    if (/(^|_)(us|micros|microseconds)$/.test(name)) return "us";
    if (/(^|_)(ms|millis|milliseconds)$/.test(name)) return "ms";
    if (/(^|_)(s|sec|secs|seconds|epoch)$/.test(name)) return "s";
    return "ns";
}

/** A millisecond instant as an integer in the column's unit (exact for whole milliseconds). */
export function msToColumnInteger(ms: number, unit: IntegerTimeUnit): bigint {
    const whole = BigInt(Math.floor(ms));
    return unit === "s" ? whole / BigInt(1000) : whole * PER_MS[unit];
}

/** A bucket start from a result as seconds since the epoch, or null when it cannot be read. */
export function bucketStartSeconds(value: unknown, axis: TimeAxis): number | null {
    if (value === null || value === undefined) return null;
    if (axis.kind === "timestamp") {
        const ms =
            value instanceof Date
                ? value.getTime()
                : typeof value === "string"
                ? Date.parse(
                      value.includes("T") || value.endsWith("Z")
                          ? value
                          : `${value.replace(" ", "T")}Z`
                  )
                : typeof value === "number"
                ? value
                : NaN;
        return Number.isFinite(ms) ? ms / 1000 : null;
    }
    let integer: bigint;
    try {
        if (typeof value === "bigint") integer = value;
        else if (typeof value === "number" && Number.isFinite(value))
            integer = BigInt(Math.trunc(value));
        else if (typeof value === "string" && /^-?\d+$/.test(value.trim()))
            integer = BigInt(value.trim());
        else return null;
    } catch {
        return null;
    }
    if (axis.unit === "s") return Number(integer);
    if (axis.unit === "ms") return Number(integer) / 1000;
    // Whole microseconds keep the digits a double can hold, then to seconds.
    const micros = axis.unit === "ns" ? integer / BigInt(1000) : integer;
    return Number(micros) / 1e6;
}

/**
 * Integer columns the API takes a `timeRange` on in every catalogue: the extractor's time columns
 * (the declared `timeColumn` of a container topic table, and the union's pruning columns). On any
 * other integer column the API refuses `timeRange`, so the view sends `between` there.
 */
export const RANGE_PREDICATE_COLUMNS = ["log_time_ns", "publish_time_ns"];

export interface ValueSpec {
    ref: ColumnRef;
    /** The column path, for labels. */
    path: string;
}

export interface TimeSeriesParams {
    table: string;
    timeRef: ColumnRef;
    axis: TimeAxis;
    values: ValueSpec[];
    aggregates: BucketAggregate[];
    groupRef?: ColumnRef;
    fromMs: number;
    toMs: number;
    widthMs: number;
    extraWhere?: Predicate;
}

/** Where each value of a result row comes from. */
export interface SeriesLayout {
    bucketAlias: string;
    axis: TimeAxis;
    groupAlias?: string;
    values: { path: string; aliases: Partial<Record<BucketAggregate, string>> }[];
}

/** The `bucket` projection for a width in milliseconds of real time. */
function bucketProjection(params: TimeSeriesParams): Projection {
    if (params.axis.kind === "timestamp") {
        const unit =
            CALENDAR_UNITS.find((u) => CALENDAR_MS[u] >= params.widthMs) ?? ("day" as CalendarUnit);
        return { kind: "bucket", ref: params.timeRef, unit, as: BUCKET_ALIAS };
    }
    const width = Math.max(1, Math.round(params.widthMs / UNIT_MS_OF[params.axis.unit]));
    return { kind: "bucket", ref: params.timeRef, width, as: BUCKET_ALIAS };
}

/** The request and the layout to read its rows. Bounds are checked here; the API checks again. */
export function buildTimeSeriesRequest(params: TimeSeriesParams): {
    request: DataCatalogQueryRequest;
    layout: SeriesLayout;
} {
    const select: Projection[] = [];
    const groupBy: ColumnRef[] = [];
    const layout: SeriesLayout = { bucketAlias: BUCKET_ALIAS, axis: params.axis, values: [] };
    if (params.groupRef) {
        select.push({ kind: "column", ref: params.groupRef, as: "series_group" });
        groupBy.push(params.groupRef);
        layout.groupAlias = "series_group";
    }
    select.push(bucketProjection(params));
    params.values.forEach((value, index) => {
        const aliases: Partial<Record<BucketAggregate, string>> = {};
        for (const fn of params.aggregates) {
            const as = `v${index}_${fn}`;
            aliases[fn] = as;
            select.push({ kind: "aggregate", fn, ref: value.ref, as });
        }
        layout.values.push({ path: value.path, aliases });
    });
    const range: Predicate = rangePredicate(params);
    const request: DataCatalogQueryRequest = {
        table: params.table,
        mode: "aggregate",
        select,
        where: params.extraWhere ? { kind: "and", args: [range, params.extraWhere] } : range,
        ...(groupBy.length > 0 ? { groupBy } : {}),
        orderBy: [{ alias: BUCKET_ALIAS, direction: "asc" }],
        limit: BUCKET_ROW_CEILING,
    };
    return { request, layout };
}

/**
 * The window as a predicate the API takes on the column: `timeRange` on a timestamp or on an
 * extractor time column (`RANGE_PREDICATE_COLUMNS`, so a query across assets can leave out
 * recordings outside it), else `between` with the end one unit earlier (`timeRange`'s end is
 * excluded, `between`'s is included). Never a predicate the column type refuses.
 */
export function rangePredicate(
    params: Pick<TimeSeriesParams, "timeRef" | "axis" | "fromMs" | "toMs">
): Predicate {
    if (params.axis.kind === "integer") {
        const from = msToColumnInteger(params.fromMs, params.axis.unit);
        const to = msToColumnInteger(params.toMs, params.axis.unit);
        if (RANGE_PREDICATE_COLUMNS.includes(params.timeRef.column) && !params.timeRef.field) {
            return { kind: "timeRange", ref: params.timeRef, from, to };
        }
        const last = to > from ? to - BigInt(1) : from;
        return { kind: "between", ref: params.timeRef, literals: [from, last] };
    }
    return {
        kind: "timeRange",
        ref: params.timeRef,
        from: { kind: "timestamp", value: new Date(params.fromMs).toISOString() },
        to: { kind: "timestamp", value: new Date(params.toMs).toISOString() },
    };
}

/** The aliases of the extent request. */
export const EXTENT_MIN_ALIAS = "time_first";
export const EXTENT_MAX_ALIAS = "time_last";

/** The first and last time of the table (or of the rows `extraWhere` keeps): one aggregate row. */
export function buildExtentRequest(
    table: string,
    timeRef: ColumnRef,
    extraWhere?: Predicate
): DataCatalogQueryRequest {
    return {
        table,
        mode: "aggregate",
        select: [
            { kind: "aggregate", fn: "min", ref: timeRef, as: EXTENT_MIN_ALIAS },
            { kind: "aggregate", fn: "max", ref: timeRef, as: EXTENT_MAX_ALIAS },
        ],
        ...(extraWhere ? { where: extraWhere } : {}),
        limit: 1,
    };
}

/**
 * The window in milliseconds that holds the extent answer's first and last time, the last one
 * included; undefined when the table has no time (an empty table, or values that cannot be read).
 */
export function extentWindow(
    result: { columns: { name: string }[]; rows: unknown[][] },
    axis: TimeAxis
): { from: number; to: number } | undefined {
    const first = result.columns.findIndex((c) => c.name === EXTENT_MIN_ALIAS);
    const last = result.columns.findIndex((c) => c.name === EXTENT_MAX_ALIAS);
    const row = result.rows[0];
    if (first < 0 || last < 0 || !row) return undefined;
    const from = bucketStartSeconds(row[first], axis);
    const to = bucketStartSeconds(row[last], axis);
    if (from === null || to === null || to < from) return undefined;
    const fromMs = Math.floor(from * 1000);
    // `to` is excluded by the range, so one millisecond more keeps the last row.
    return { from: fromMs, to: Math.max(Math.ceil(to * 1000) + 1, fromMs + 1000) };
}

/** The real width in milliseconds the request asks for (a timestamp column rounds up to a unit). */
export function requestedWidthMs(params: Pick<TimeSeriesParams, "axis" | "widthMs">): number {
    if (params.axis.kind === "timestamp") {
        const unit = CALENDAR_UNITS.find((u) => CALENDAR_MS[u] >= params.widthMs) ?? "day";
        return CALENDAR_MS[unit];
    }
    const width = Math.max(1, Math.round(params.widthMs / UNIT_MS_OF[params.axis.unit]));
    return width * UNIT_MS_OF[params.axis.unit];
}

/** The position of each layout column in a result's columns; `undefined` when one is missing. */
export function locateColumns(
    columns: { name: string }[],
    layout: SeriesLayout
):
    | {
          bucket: number;
          group?: number;
          values: { path: string; at: Partial<Record<BucketAggregate, number>> }[];
      }
    | undefined {
    const find = (name: string) => columns.findIndex((c) => c.name === name);
    const bucket = find(layout.bucketAlias);
    if (bucket < 0) return undefined;
    let group: number | undefined;
    if (layout.groupAlias) {
        group = find(layout.groupAlias);
        if (group < 0) return undefined;
    }
    const values = layout.values.map((value) => {
        const at: Partial<Record<BucketAggregate, number>> = {};
        for (const fn of BUCKET_AGGREGATES) {
            const alias = value.aliases[fn];
            if (alias === undefined) continue;
            const position = find(alias);
            if (position >= 0) at[fn] = position;
        }
        return { path: value.path, at };
    });
    return { bucket, group, values };
}
