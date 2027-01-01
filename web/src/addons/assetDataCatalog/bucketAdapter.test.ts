/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    BUCKET_ALIAS,
    BUCKET_LADDER_MS,
    BUCKET_ROW_CEILING,
    bucketLabel,
    bucketStartSeconds,
    bucketTooFine,
    buildExtentRequest,
    buildTimeSeriesRequest,
    extentWindow,
    chooseBucketMs,
    guessIntegerUnit,
    locateColumns,
    msToColumnInteger,
    rangePredicate,
    requestedWidthMs,
    widthChoicesMs,
    type TimeAxis,
} from "./bucketAdapter";

const DAY = 86_400_000;
const NS: TimeAxis = { kind: "integer", unit: "ns" };
const STAMP: TimeAxis = { kind: "timestamp" };

describe("bucket width", () => {
    test("a day of one series gets at most 1,000 buckets", () => {
        const step = chooseBucketMs(DAY, 1, NS);
        expect(Math.ceil(DAY / step)).toBeLessThanOrEqual(1000);
    });

    test("twelve series share the 10,000-row ceiling", () => {
        const step = chooseBucketMs(DAY, 12, NS);
        expect(Math.ceil(DAY / step) * 12).toBeLessThanOrEqual(BUCKET_ROW_CEILING);
    });

    test("a short range gets the finest width that fits, a huge one the widest step", () => {
        expect(chooseBucketMs(500, 1, NS)).toBe(1);
        expect(chooseBucketMs(1000 * DAY * 1000, 1, NS)).toBe(
            BUCKET_LADDER_MS[BUCKET_LADDER_MS.length - 1]
        );
    });

    test("a timestamp column chooses from second, minute, hour and day only", () => {
        expect(widthChoicesMs(STAMP)).toEqual([1000, 60_000, 3_600_000, DAY]);
        expect(chooseBucketMs(DAY, 1, STAMP)).toBe(3_600_000);
        expect(requestedWidthMs({ axis: STAMP, widthMs: 5000 })).toBe(60_000);
    });

    test("a column in seconds offers no width under one second", () => {
        expect(widthChoicesMs({ kind: "integer", unit: "s" }).every((ms) => ms % 1000 === 0)).toBe(
            true
        );
    });

    test("labels and the too-fine check", () => {
        expect(bucketLabel(900_000)).toBe("15 min");
        expect(bucketLabel(50)).toBe("50 ms");
        expect(bucketLabel(DAY)).toBe("1 d");
        expect(bucketTooFine(DAY, 1, 1)).toBe(true);
        expect(bucketTooFine(DAY, 3_600_000, 12)).toBe(false);
    });
});

describe("time units", () => {
    test("the unit of an integer column is guessed from its name", () => {
        expect(guessIntegerUnit("log_time_ns")).toBe("ns");
        expect(guessIntegerUnit("stamp_us")).toBe("us");
        expect(guessIntegerUnit("t_ms")).toBe("ms");
        expect(guessIntegerUnit("epoch")).toBe("s");
        expect(guessIntegerUnit("ts")).toBe("ns");
    });

    test("a millisecond instant as an exact integer in the column's unit", () => {
        expect(msToColumnInteger(1_700_000_000_123, "ns")).toBe(BigInt("1700000000123000000"));
        expect(msToColumnInteger(1_700_000_000_123, "us")).toBe(BigInt("1700000000123000"));
        expect(msToColumnInteger(1_700_000_000_123, "s")).toBe(BigInt("1700000000"));
    });

    test("bucket starts read back as seconds, numbers or digit strings, and junk is null", () => {
        expect(bucketStartSeconds(1_700_000_000_000_000_000, NS)).toBeCloseTo(1_700_000_000, 0);
        expect(bucketStartSeconds("1700000000123456789", NS)).toBeCloseTo(1_700_000_000.123456, 5);
        expect(bucketStartSeconds(1_700_000_000_000, { kind: "integer", unit: "ms" })).toBe(
            1_700_000_000
        );
        expect(bucketStartSeconds("2026-12-01 00:00:00.000", STAMP)).toBe(
            Date.UTC(2026, 11, 1) / 1000
        );
        expect(bucketStartSeconds("2026-12-01T00:00:00Z", STAMP)).toBe(
            Date.UTC(2026, 11, 1) / 1000
        );
        expect(bucketStartSeconds("nope", NS)).toBeNull();
        expect(bucketStartSeconds(null, STAMP)).toBeNull();
    });
});

describe("buildTimeSeriesRequest (the B1 contract)", () => {
    const base = {
        table: "imu",
        timeRef: { column: "log_time_ns" },
        axis: NS,
        values: [
            { ref: { column: "ax" }, path: "ax" },
            { ref: { column: "ay" }, path: "ay" },
        ],
        aggregates: ["avg", "min", "max"] as ("avg" | "min" | "max")[],
        groupRef: { column: "asset_id" },
        fromMs: Date.UTC(2026, 11, 1),
        toMs: Date.UTC(2026, 11, 2),
        widthMs: 1000,
    };

    test("integer column: width in the column's unit, bucket not in groupBy, range in integers", () => {
        const { request } = buildTimeSeriesRequest(base);
        expect(request.mode).toBe("aggregate");
        expect(request.limit).toBe(10000);
        expect(request.select?.[0]).toEqual({
            kind: "column",
            ref: { column: "asset_id" },
            as: "series_group",
        });
        expect(request.select?.[1]).toEqual({
            kind: "bucket",
            ref: { column: "log_time_ns" },
            width: 1_000_000_000,
            as: BUCKET_ALIAS,
        });
        expect(request.groupBy).toEqual([{ column: "asset_id" }]);
        expect(request.orderBy).toEqual([{ alias: BUCKET_ALIAS, direction: "asc" }]);
        expect(request.where).toEqual({
            kind: "timeRange",
            ref: { column: "log_time_ns" },
            from: BigInt(Date.UTC(2026, 11, 1)) * BigInt(1_000_000),
            to: BigInt(Date.UTC(2026, 11, 2)) * BigInt(1_000_000),
        });
        expect(request.select?.filter((p) => p.kind === "aggregate")).toHaveLength(6);
    });

    test("timestamp column: a calendar unit and timestamp literals", () => {
        const { request } = buildTimeSeriesRequest({
            ...base,
            timeRef: { column: "ts" },
            axis: STAMP,
            widthMs: 3_600_000,
        });
        expect(request.select?.[1]).toEqual({
            kind: "bucket",
            ref: { column: "ts" },
            unit: "hour",
            as: BUCKET_ALIAS,
        });
        expect(request.where).toMatchObject({
            from: { kind: "timestamp", value: "2026-12-01T00:00:00.000Z" },
        });
    });

    test("no group column means no groupBy at all", () => {
        const { request, layout } = buildTimeSeriesRequest({ ...base, groupRef: undefined });
        expect(request.groupBy).toBeUndefined();
        expect(request.select?.[0].kind).toBe("bucket");
        expect(layout.groupAlias).toBeUndefined();
    });

    test("an extra condition is ANDed after the range", () => {
        const extra = { kind: "null", ref: { column: "ax" }, negate: true } as const;
        const where = buildTimeSeriesRequest({ ...base, extraWhere: extra }).request.where;
        expect(where).toMatchObject({ kind: "and" });
        expect((where as { args: unknown[] }).args[1]).toEqual(extra);
    });

    test("aliases stay short whatever the column names are", () => {
        const long = "c".repeat(120);
        const { layout } = buildTimeSeriesRequest({
            ...base,
            values: [{ ref: { column: long }, path: long }],
        });
        expect(layout.values[0].aliases.avg).toBe("v0_avg");
    });
});

describe("extent", () => {
    test("asks for min and max of the time column in one row, with the host's condition", () => {
        const extra = { kind: "null", ref: { column: "ax" }, negate: true } as const;
        expect(buildExtentRequest("imu", { column: "log_time_ns" }, extra)).toEqual({
            table: "imu",
            mode: "aggregate",
            select: [
                { kind: "aggregate", fn: "min", ref: { column: "log_time_ns" }, as: "time_first" },
                { kind: "aggregate", fn: "max", ref: { column: "log_time_ns" }, as: "time_last" },
            ],
            where: extra,
            limit: 1,
        });
    });

    test("the window holds the last row and is at least one second wide", () => {
        const columns = [{ name: "time_first" }, { name: "time_last" }];
        expect(
            extentWindow({ columns, rows: [["1700000000000000000", "1700000060000000000"]] }, NS)
        ).toEqual({
            from: 1_700_000_000_000,
            to: 1_700_000_060_001,
        });
        expect(
            extentWindow({ columns, rows: [["1700000000000000000", "1700000000000000000"]] }, NS)
        ).toEqual({
            from: 1_700_000_000_000,
            to: 1_700_000_001_000,
        });
    });

    test("an empty table, unreadable values or a reversed span give no window", () => {
        const columns = [{ name: "time_first" }, { name: "time_last" }];
        expect(extentWindow({ columns, rows: [] }, NS)).toBeUndefined();
        expect(extentWindow({ columns, rows: [[null, null]] }, NS)).toBeUndefined();
        expect(extentWindow({ columns, rows: [["5000000000", "1000000000"]] }, NS)).toBeUndefined();
        expect(extentWindow({ columns: [{ name: "x" }], rows: [["1"]] }, NS)).toBeUndefined();
    });
});

describe("locateColumns", () => {
    const { layout } = buildTimeSeriesRequest({
        table: "imu",
        timeRef: { column: "t" },
        axis: NS,
        values: [{ ref: { column: "ax" }, path: "ax" }],
        aggregates: ["avg"],
        groupRef: { column: "topic" },
        fromMs: 0,
        toMs: 1000,
        widthMs: 1000,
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

describe("rangePredicate never sends a predicate the API refuses", () => {
    const window = { fromMs: Date.UTC(2026, 0, 1), toMs: Date.UTC(2026, 0, 2) };

    test("timeRange on the extractor time columns", () => {
        for (const column of ["log_time_ns", "publish_time_ns"]) {
            expect(rangePredicate({ timeRef: { column }, axis: NS, ...window }).kind).toBe(
                "timeRange"
            );
        }
    });

    test("between on any other integer column, the end one unit earlier", () => {
        const p = rangePredicate({
            timeRef: { column: "stamp_ms" },
            axis: { kind: "integer", unit: "ms" },
            ...window,
        }) as { kind: string; literals: bigint[] };
        expect(p.kind).toBe("between");
        expect(p.literals).toEqual([
            BigInt(Date.UTC(2026, 0, 1)),
            BigInt(Date.UTC(2026, 0, 2) - 1),
        ]);
    });

    test("timeRange with timestamp literals on a timestamp column", () => {
        expect(rangePredicate({ timeRef: { column: "ts" }, axis: STAMP, ...window })).toMatchObject(
            {
                kind: "timeRange",
                from: { kind: "timestamp" },
            }
        );
    });
});
