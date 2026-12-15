/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { MAX_POINTS_PER_SERIES, downsampleSeries, toChartNumber } from "./downsample";

describe("downsampleSeries", () => {
    const build = (n: number) => {
        const x = Array.from({ length: n }, (_, i) => i);
        const y = x.map((i) => Math.sin(i / 50) * 100);
        return { x, y };
    };

    it("caps the output at 10,000 points for 1,000,000 points", () => {
        const { x, y } = build(1_000_000);
        const out = downsampleSeries(x, y);
        expect(out.x.length).toBeLessThanOrEqual(MAX_POINTS_PER_SERIES);
        expect(out.x.length).toBe(out.y.length);
    });

    it("keeps each bucket's minimum and maximum, so a spike survives", () => {
        const { x, y } = build(100_000);
        y[54_321] = 5_000;
        y[77_777] = -5_000;
        const out = downsampleSeries(x, y);
        expect(out.y).toContain(5_000);
        expect(out.y).toContain(-5_000);
    });

    it("keeps the first and last points", () => {
        const { x, y } = build(50_000);
        const out = downsampleSeries(x, y);
        expect(out.x[0]).toBe(0);
        expect(out.x[out.x.length - 1]).toBe(49_999);
    });

    it("keeps the points in order", () => {
        const { x, y } = build(50_000);
        const out = downsampleSeries(x, y);
        for (let i = 1; i < out.x.length; i++) expect(out.x[i]).toBeGreaterThan(out.x[i - 1]);
    });

    it("returns an input under the cap unchanged", () => {
        const { x, y } = build(500);
        const out = downsampleSeries(x, y);
        expect(out.x).toBe(x);
        expect(out.y).toBe(y);
    });

    it("skips nulls when it picks a bucket's extremes", () => {
        const { x, y } = build(30_000);
        const withNulls: (number | null)[] = y.map((v, i) => (i % 3 === 0 ? null : v));
        const out = downsampleSeries(x, withNulls, 100);
        expect(out.x.length).toBeLessThanOrEqual(100);
    });
});

describe("toChartNumber", () => {
    it("turns a ns integer into seconds", () => {
        expect(toChartNumber(BigInt("1730000000123456789"), "int64")).toBeCloseTo(
            1730000000.123456,
            3
        );
        expect(toChartNumber("1730000000123456789", "bigint")).toBeCloseTo(1730000000.123456, 3);
    });

    it("turns an ISO timestamp into seconds", () => {
        expect(toChartNumber("2024-10-27T03:33:20.000Z", "timestamp")).toBe(1730000000);
        expect(toChartNumber(new Date(1730000000000), "timestamp")).toBe(1730000000);
    });

    it("keeps an ordinary number and drops a non-number", () => {
        expect(toChartNumber(2.5, "double")).toBe(2.5);
        expect(toChartNumber("12", "bigint")).toBe(12);
        expect(toChartNumber("abc", "string")).toBeNull();
        expect(toChartNumber(null, "double")).toBeNull();
        expect(toChartNumber({}, "double")).toBeNull();
    });
});
