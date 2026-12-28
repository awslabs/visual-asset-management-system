/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    BUCKET_ALIAS,
    BUCKET_LADDER_MS,
    BUCKET_ROW_CEILING,
    bucketFromMs,
    bucketLabel,
    bucketMs,
    bucketTooFine,
    buildTimeSeriesRequest,
    chooseBucketMs,
    locateColumns,
} from "./bucketAdapter";

const DAY = 86_400_000;

describe("bucket width", () => {
    test("a day of one series gets at most 1,000 buckets", () => {
        const step = chooseBucketMs(DAY, 1);
        expect(Math.ceil(DAY / step)).toBeLessThanOrEqual(1000);
        expect(Math.ceil(DAY / step) * 1).toBeLessThanOrEqual(BUCKET_ROW_CEILING);
    });

    test("twelve series share the 10,000-row ceiling", () => {
        const step = chooseBucketMs(DAY, 12);
        expect(Math.ceil(DAY / step) * 12).toBeLessThanOrEqual(BUCKET_ROW_CEILING);
    });

    test("a short range gets the finest width that fits, a huge one the widest step", () => {
        expect(chooseBucketMs(500, 1)).toBe(1);
        expect(chooseBucketMs(1000 * DAY * 1000, 1)).toBe(
            BUCKET_LADDER_MS[BUCKET_LADDER_MS.length - 1]
        );
    });

    test("bucketFromMs picks the largest unit that divides the width", () => {
        expect(bucketFromMs(3_600_000)).toEqual({ width: 1, unit: "hour" });
        expect(bucketFromMs(900_000)).toEqual({ width: 15, unit: "minute" });
        expect(bucketFromMs(2000)).toEqual({ width: 2, unit: "second" });
        expect(bucketFromMs(50)).toEqual({ width: 50, unit: "millisecond" });
        expect(bucketMs(bucketFromMs(21_600_000))).toBe(21_600_000);
        expect(bucketLabel({ width: 15, unit: "minute" })).toBe("15 min");
    });

    test("bucketTooFine flags a width that overruns the row ceiling", () => {
        expect(bucketTooFine(DAY, { width: 1, unit: "millisecond" }, 1)).toBe(true);
        expect(bucketTooFine(DAY, { width: 1, unit: "hour" }, 12)).toBe(false);
    });
});

describe("buildTimeSeriesRequest", () => {
    const build = (over: Record<string, unknown> = {}) =>
        buildTimeSeriesRequest({
            table: "imu",
            timeRef: { column: "log_time_ns" },
            values: [
                { ref: { column: "ax" }, path: "ax" },
                { ref: { column: "ay" }, path: "ay" },
            ],
            aggregates: ["avg", "min", "max"],
            groupRef: { column: "topic" },
            fromMs: Date.UTC(2026, 11, 1),
            toMs: Date.UTC(2026, 11, 2),
            bucket: { width: 5, unit: "minute" },
            ...over,
        });

    test("an aggregate query grouped by the bucket and the group column, ordered by the bucket", () => {
        const { request } = build();
        expect(request.mode).toBe("aggregate");
        expect(request.limit).toBe(10000);
        expect(request.select?.[0]).toEqual({
            kind: "bucket",
            ref: { column: "log_time_ns" },
            width: 5,
            unit: "minute",
            as: BUCKET_ALIAS,
        });
        expect(request.groupBy).toEqual([{ column: BUCKET_ALIAS }, { column: "topic" }]);
        expect(request.orderBy).toEqual([{ alias: BUCKET_ALIAS, direction: "asc" }]);
        const aggregates = request.select?.filter((p) => p.kind === "aggregate") ?? [];
        expect(aggregates).toHaveLength(6);
    });

    test("the range is a timeRange predicate with timestamp literals, or dates for a date column", () => {
        expect(build().request.where).toEqual({
            kind: "timeRange",
            ref: { column: "log_time_ns" },
            from: { kind: "timestamp", value: "2026-12-01T00:00:00.000Z" },
            to: { kind: "timestamp", value: "2026-12-02T00:00:00.000Z" },
        });
        expect(build({ timeIsDate: true }).request.where).toMatchObject({
            from: { kind: "date", value: "2026-12-01" },
        });
    });

    test("an extra condition is ANDed after the range", () => {
        const extra = { kind: "null", ref: { column: "ax" }, negate: true } as const;
        const where = build({ extraWhere: extra }).request.where;
        expect(where).toMatchObject({ kind: "and" });
        expect((where as { args: unknown[] }).args[1]).toEqual(extra);
    });

    test("no group column adds no group projection", () => {
        const { request, layout } = build({ groupRef: undefined });
        expect(request.groupBy).toEqual([{ column: BUCKET_ALIAS }]);
        expect(layout.groupAlias).toBeUndefined();
    });

    test("aliases stay short whatever the column names are", () => {
        const long = "c".repeat(120);
        const { layout } = build({ values: [{ ref: { column: long }, path: long }] });
        expect(layout.values[0].aliases.avg).toBe("v0_avg");
    });
});

describe("locateColumns", () => {
    const { layout } = buildTimeSeriesRequest({
        table: "imu",
        timeRef: { column: "t" },
        values: [{ ref: { column: "ax" }, path: "ax" }],
        aggregates: ["avg"],
        groupRef: { column: "topic" },
        fromMs: 0,
        toMs: 1000,
        bucket: { width: 1, unit: "second" },
    });

    test("finds each column by alias", () => {
        const found = locateColumns(
            [{ name: "series_group" }, { name: BUCKET_ALIAS }, { name: "v0_avg" }],
            layout
        );
        expect(found).toEqual({ bucket: 1, group: 0, values: [{ path: "ax", at: { avg: 2 } }] });
    });

    test("a result without the bucket or the group column is refused", () => {
        expect(locateColumns([{ name: "v0_avg" }], layout)).toBeUndefined();
        expect(locateColumns([{ name: BUCKET_ALIAS }, { name: "v0_avg" }], layout)).toBeUndefined();
    });
});
