/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The one place that knows the shape of the server-side time bucket. The request side builds an
 * aggregate query with a `bucket` projection `{ kind: "bucket", ref, width, unit, as }`, grouped by
 * the bucket alias and, optionally, by one grouping column. The result side reads the rows back.
 * If the backend contract names anything differently, this file is the only one to change.
 */

import type { ColumnRef, DataCatalogQueryRequest, Predicate, Projection } from "./dslTypes";

export type BucketUnit = "millisecond" | "second" | "minute" | "hour" | "day";

export interface BucketWidth {
    width: number;
    unit: BucketUnit;
}

/** The alias of the bucket start column in a result. */
export const BUCKET_ALIAS = "bucket_start";
/** The most rows a query returns (the DSL limit), and so the most buckets times series. */
export const BUCKET_ROW_CEILING = 10_000;
/** The most buckets one series gets when the width is chosen automatically. */
export const BUCKET_TARGET_PER_SERIES = 1_000;

export const BUCKET_AGGREGATES = ["avg", "min", "max"] as const;
export type BucketAggregate = (typeof BUCKET_AGGREGATES)[number];

const UNIT_MS: Record<BucketUnit, number> = {
    millisecond: 1,
    second: 1000,
    minute: 60_000,
    hour: 3_600_000,
    day: 86_400_000,
};

/** The widths automatic choice picks from, in milliseconds (a readable step of every scale). */
export const BUCKET_LADDER_MS = [
    1, 5, 10, 50, 100, 500, 1000, 2000, 5000, 10_000, 15_000, 30_000, 60_000, 300_000, 600_000,
    900_000, 1_800_000, 3_600_000, 7_200_000, 21_600_000, 43_200_000, 86_400_000, 604_800_000,
];

export const bucketMs = (bucket: BucketWidth): number => bucket.width * UNIT_MS[bucket.unit];

/** A width in milliseconds as the largest unit that divides it evenly. */
export function bucketFromMs(ms: number): BucketWidth {
    const whole = Math.max(1, Math.round(ms));
    const units: BucketUnit[] = ["day", "hour", "minute", "second", "millisecond"];
    for (const unit of units) {
        if (whole % UNIT_MS[unit] === 0) return { width: whole / UNIT_MS[unit], unit };
    }
    return { width: whole, unit: "millisecond" };
}

export function bucketLabel(bucket: BucketWidth): string {
    const word = bucket.unit === "millisecond" ? "ms" : bucket.unit.slice(0, 1);
    const long = bucket.unit === "minute" ? "min" : word;
    return `${bucket.width} ${long}`;
}

/**
 * The smallest ladder step that keeps every series at or under its share of the row ceiling and
 * under `BUCKET_TARGET_PER_SERIES` buckets. A range wider than the largest step gets the largest.
 */
export function chooseBucketMs(rangeMs: number, seriesCount: number): number {
    const share = Math.floor(BUCKET_ROW_CEILING / Math.max(1, seriesCount));
    const perSeries = Math.max(1, Math.min(BUCKET_TARGET_PER_SERIES, share));
    for (const step of BUCKET_LADDER_MS) {
        if (Math.ceil(rangeMs / step) <= perSeries) return step;
    }
    return BUCKET_LADDER_MS[BUCKET_LADDER_MS.length - 1];
}

/** True when a width gives more buckets per series than the row ceiling allows for `seriesCount`. */
export function bucketTooFine(rangeMs: number, bucket: BucketWidth, seriesCount: number): boolean {
    const per = Math.ceil(rangeMs / bucketMs(bucket));
    return per * Math.max(1, seriesCount) > BUCKET_ROW_CEILING;
}

export interface ValueSpec {
    ref: ColumnRef;
    /** The column path, for labels. */
    path: string;
}

export interface TimeSeriesParams {
    table: string;
    timeRef: ColumnRef;
    /** Whether the time column is a date (the range literals are dates then). */
    timeIsDate?: boolean;
    values: ValueSpec[];
    aggregates: BucketAggregate[];
    groupRef?: ColumnRef;
    fromMs: number;
    toMs: number;
    bucket: BucketWidth;
    extraWhere?: Predicate;
}

/** Where each value of a result row comes from. */
export interface SeriesLayout {
    bucketAlias: string;
    groupAlias?: string;
    values: { path: string; aliases: Partial<Record<BucketAggregate, string>> }[];
}

const utcDate = (ms: number): string => new Date(ms).toISOString().slice(0, 10);

/** The request and the layout to read its rows. Bounds are checked here; the API checks again. */
export function buildTimeSeriesRequest(params: TimeSeriesParams): {
    request: DataCatalogQueryRequest;
    layout: SeriesLayout;
} {
    const select: Projection[] = [
        {
            kind: "bucket",
            ref: params.timeRef,
            width: params.bucket.width,
            unit: params.bucket.unit,
            as: BUCKET_ALIAS,
        },
    ];
    const groupBy: ColumnRef[] = [{ column: BUCKET_ALIAS }];
    const layout: SeriesLayout = { bucketAlias: BUCKET_ALIAS, values: [] };
    if (params.groupRef) {
        select.push({ kind: "column", ref: params.groupRef, as: "series_group" });
        groupBy.push(params.groupRef);
        layout.groupAlias = "series_group";
    }
    params.values.forEach((value, index) => {
        const aliases: Partial<Record<BucketAggregate, string>> = {};
        for (const fn of params.aggregates) {
            const as = `v${index}_${fn}`;
            aliases[fn] = as;
            select.push({ kind: "aggregate", fn, ref: value.ref, as });
        }
        layout.values.push({ path: value.path, aliases });
    });
    const range: Predicate = {
        kind: "timeRange",
        ref: params.timeRef,
        from: params.timeIsDate
            ? { kind: "date", value: utcDate(params.fromMs) }
            : { kind: "timestamp", value: new Date(params.fromMs).toISOString() },
        to: params.timeIsDate
            ? { kind: "date", value: utcDate(params.toMs) }
            : { kind: "timestamp", value: new Date(params.toMs).toISOString() },
    };
    const request: DataCatalogQueryRequest = {
        table: params.table,
        mode: "aggregate",
        select,
        where: params.extraWhere ? { kind: "and", args: [range, params.extraWhere] } : range,
        groupBy,
        orderBy: [{ alias: BUCKET_ALIAS, direction: "asc" }],
        limit: BUCKET_ROW_CEILING,
    };
    return { request, layout };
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
