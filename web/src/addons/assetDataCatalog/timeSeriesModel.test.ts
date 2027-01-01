/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { BUCKET_ALIAS, type SeriesLayout } from "./bucketAdapter";
import {
    MAX_VISIBLE_SERIES,
    buildSeriesModel,
    defaultVisible,
    plotSvg,
    plottedCsv,
    summaryText,
} from "./timeSeriesModel";

const layout: SeriesLayout = {
    axis: { kind: "timestamp" },
    bucketAlias: BUCKET_ALIAS,
    groupAlias: "series_group",
    values: [{ path: "ax", aliases: { avg: "v0_avg", min: "v0_min", max: "v0_max" } }],
};
const columns = [
    { name: BUCKET_ALIAS, type: "timestamp" },
    { name: "series_group", type: "string" },
    { name: "v0_avg", type: "double" },
    { name: "v0_min", type: "double" },
    { name: "v0_max", type: "double" },
];
const at = (seconds: number) => new Date(seconds * 1000).toISOString();

describe("buildSeriesModel", () => {
    test("one line per group, aligned on the bucket starts, with the three aggregates", () => {
        const model = buildSeriesModel(
            {
                columns,
                rows: [
                    [at(60), "a", 1, 0, 2],
                    [at(0), "a", 3, 2, 4],
                    [at(0), "b", 10, 9, 11],
                ],
            },
            layout,
            60
        )!;
        expect(model.x).toEqual([0, 60]);
        expect(model.series.map((s) => s.label)).toEqual(["a", "b"]);
        expect(model.series[0].avg).toEqual([3, 1]);
        expect(model.series[0].min).toEqual([2, 0]);
        expect(model.series[1].avg).toEqual([10, null]);
        expect(model.bucketCount).toBe(2);
    });

    test("a missing stretch of buckets stays a gap, not a joined line", () => {
        const model = buildSeriesModel(
            {
                columns,
                rows: [
                    [at(0), "a", 1, 1, 1],
                    [at(60), "a", 2, 2, 2],
                    [at(600), "a", 3, 3, 3],
                ],
            },
            layout,
            60
        )!;
        const line = model.series[0].avg!;
        const gapAt = model.x.indexOf(120);
        expect(gapAt).toBeGreaterThan(0);
        expect(line[gapAt]).toBeNull();
        expect(model.bucketCount).toBe(3);
    });

    test("integer nanosecond bucket starts read as seconds", () => {
        const model = buildSeriesModel(
            {
                columns: [{ name: BUCKET_ALIAS, type: "bigint" }, ...columns.slice(1)],
                rows: [["1730000000000000000", "a", 1, 1, 1]],
            },
            { ...layout, axis: { kind: "integer", unit: "ns" } },
            1
        )!;
        expect(model.x[0]).toBe(1730000000);
    });

    test("rows with an unreadable time or value are skipped, not thrown on", () => {
        const model = buildSeriesModel(
            {
                columns,
                rows: [
                    ["not a time", "a", 1, 1, 1],
                    [at(0), "a", "NaN-ish", null, undefined],
                    [at(60), null, 5, 5, 5],
                ],
            },
            layout,
            60
        )!;
        expect(model.bucketCount).toBe(2);
        expect(model.series.map((s) => s.label).sort()).toEqual(["(none)", "a"]);
    });

    test("a result without the expected columns gives nothing", () => {
        expect(
            buildSeriesModel({ columns: [{ name: "x", type: "int" }], rows: [] }, layout, 1)
        ).toBeUndefined();
    });

    test("more groups than the cap: all come back, the first twelve are drawn by default", () => {
        const rows = Array.from({ length: 20 }, (_, i) => [
            at(0),
            `g${String(i).padStart(2, "0")}`,
            i,
            i,
            i,
        ]);
        const model = buildSeriesModel({ columns, rows }, layout, 60)!;
        expect(model.series).toHaveLength(20);
        expect(defaultVisible(model)).toHaveLength(MAX_VISIBLE_SERIES);
    });

    test("several value columns make a line each, labelled group / column", () => {
        const two: SeriesLayout = {
            ...layout,
            values: [
                { path: "ax", aliases: { avg: "v0_avg" } },
                { path: "ay", aliases: { avg: "v1_avg" } },
            ],
        };
        const model = buildSeriesModel(
            {
                columns: [
                    { name: BUCKET_ALIAS, type: "timestamp" },
                    { name: "series_group", type: "string" },
                    { name: "v0_avg", type: "double" },
                    { name: "v1_avg", type: "double" },
                ],
                rows: [[at(0), "a", 1, 2]],
            },
            two,
            60
        )!;
        expect(model.series.map((s) => s.label)).toEqual(["a / ax", "a / ay"]);
    });
});

describe("summary and exports", () => {
    const model = buildSeriesModel(
        {
            columns,
            rows: [
                [at(0), "=cmd", 1, 0, 2],
                [at(60), "=cmd", 3, 1, 5],
            ],
        },
        layout,
        60
    )!;
    const keys = defaultVisible(model);

    test("the summary names the lines, the range and each line's lowest and highest", () => {
        const text = summaryText(model, keys, "1 min");
        expect(text).toContain("1 line of 2 buckets of 1 min");
        expect(text).toContain("1970-01-01T00:00:00.000Z");
        expect(text).toContain("lowest 0, highest 5");
        expect(summaryText(model, [], "1 min")).toBe("No buckets to show.");
    });

    test("the CSV holds only the lines drawn and neutralizes a formula label", () => {
        const csv = plottedCsv(model, keys);
        const lines = csv.replace("\uFEFF", "").split("\r\n").filter(Boolean);
        expect(lines[0]).toBe('"bucket_start_utc","series","avg","min","max"');
        expect(lines).toHaveLength(3);
        expect(lines[1]).toContain("'=cmd");
        expect(plottedCsv(model, []).split("\r\n").filter(Boolean)).toHaveLength(1);
    });

    test("the SVG draws a path and a band and escapes label text", () => {
        const hostile = buildSeriesModel(
            {
                columns,
                rows: [
                    [at(0), "<script>&", 1, 0, 2],
                    [at(60), "<script>&", 2, 1, 3],
                ],
            },
            layout,
            60
        )!;
        const svg = plotSvg(hostile, defaultVisible(hostile), ["#112233"]);
        expect(svg.startsWith("<svg")).toBe(true);
        expect(svg).toContain("<path");
        expect(svg).toContain("<polygon");
        expect(svg).not.toContain("<script>");
        expect(svg).toContain("&#60;script&#62;&#38;");
    });
});
