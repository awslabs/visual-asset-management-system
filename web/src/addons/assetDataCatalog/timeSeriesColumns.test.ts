/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    canPlotTimeSeries,
    hasPlottableTimeAxis,
    looksLikeEpochColumn,
    defaultTimeAxisColumn,
    groupColumns,
    timeAxisColumns,
    valueColumns,
} from "./timeSeriesColumns";

const imu = {
    table: "imu",
    columns: [
        { name: "log_time_ns", type: "bigint" },
        { name: "topic", type: "string" },
        { name: "ax", type: "double" },
        { name: "ay", type: "double" },
        { name: "tags", type: "array<string>" },
        { name: "nested", type: "struct<a:double>" },
    ],
};

describe("time-series columns", () => {
    test("a bigint column can be the time axis, nested fields cannot", () => {
        const times = timeAxisColumns(imu);
        expect(times.map((c) => c.path)).toEqual(["log_time_ns"]);
        expect(defaultTimeAxisColumn(times)).toBe("log_time_ns");
    });

    test("a timestamp wins over an unnamed integer", () => {
        const table = {
            table: "t",
            columns: [
                { name: "n", type: "int" },
                { name: "when_seen", type: "timestamp" },
            ],
        };
        expect(defaultTimeAxisColumn(timeAxisColumns(table))).toBe("when_seen");
    });

    test("value columns are numeric, top level, and not the time column", () => {
        expect(valueColumns(imu, "log_time_ns").map((c) => c.path)).toEqual(["ax", "ay"]);
    });

    test("group columns are strings; a database scope also offers asset_id", () => {
        expect(groupColumns(imu, false).map((c) => c.path)).toEqual(["topic"]);
        expect(groupColumns(imu, true).map((c) => c.path)).toEqual(["topic", "asset_id"]);
    });

    test("canPlot needs a time axis and a numeric column, and never file_index", () => {
        expect(canPlotTimeSeries(imu)).toBe(true);
        expect(canPlotTimeSeries({ table: "t", columns: [{ name: "s", type: "string" }] })).toBe(
            false
        );
        expect(canPlotTimeSeries({ ...imu, table: "file_index" })).toBe(false);
        expect(canPlotTimeSeries(undefined)).toBe(false);
    });
});

describe("which columns can be a time axis (live defect on real CSV data)", () => {
    const csv = {
        table: "runs",
        columns: [
            { name: "t", type: "string" },
            { name: "x", type: "bigint" },
            { name: "y", type: "double" },
        ],
    };

    test("a text column of dates and a plain integer are not time axes", () => {
        expect(timeAxisColumns(csv)).toEqual([]);
        expect(hasPlottableTimeAxis(csv)).toBe(false);
        // The view is still offered, so it can say why it cannot plot.
        expect(canPlotTimeSeries(csv)).toBe(true);
    });

    test("timestamps and epoch-named integers are time axes; dates and decimals are not", () => {
        const table = {
            table: "t",
            columns: [
                { name: "when_seen", type: "timestamp" },
                { name: "day", type: "date" },
                { name: "stamp_ms", type: "bigint" },
                { name: "log_time_ns", type: "bigint" },
                { name: "epoch", type: "int" },
                { name: "count", type: "bigint" },
                { name: "id", type: "int" },
                { name: "time_s", type: "decimal(10,2)" },
                { name: "v", type: "double" },
            ],
        };
        expect(timeAxisColumns(table).map((c) => c.path)).toEqual([
            "when_seen",
            "stamp_ms",
            "log_time_ns",
            "epoch",
        ]);
        expect(defaultTimeAxisColumn(timeAxisColumns(table))).toBe("log_time_ns");
    });

    test("epoch names", () => {
        for (const name of [
            "log_time_ns",
            "publish_time_ns",
            "t_ms",
            "stamp_us",
            "created_at_s",
            "ts",
            "time",
            "timestamp",
            "epoch",
        ]) {
            expect(looksLikeEpochColumn(name)).toBe(true);
        }
        for (const name of ["x", "count", "id", "status", "sequence", "temps", "items"]) {
            expect(looksLikeEpochColumn(name)).toBe(false);
        }
    });
});
