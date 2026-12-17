/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** The most points one series hands to the chart. */
export const MAX_POINTS_PER_SERIES = 10_000;

/** Integers at or above this magnitude are read as nanoseconds since the epoch (year 1973 in ns). */
const NANOSECOND_THRESHOLD = BigInt("100000000000000000");

const INTEGER_TEXT = /^-?\d+$/;

/**
 * Min-max downsampling: the first and last points are kept, and each bucket of the points between
 * them keeps its lowest and highest value (in their original order), so a spike survives. A series at
 * or under the cap is returned unchanged. The output never holds more than `maxPoints` points.
 */
export function downsampleSeries(
    x: number[],
    y: (number | null)[],
    maxPoints: number = MAX_POINTS_PER_SERIES
): { x: number[]; y: (number | null)[] } {
    const length = Math.min(x.length, y.length);
    if (length <= maxPoints || maxPoints < 4) return { x, y };
    const buckets = Math.floor((maxPoints - 2) / 2);
    const interior = length - 2;
    const outX: number[] = [x[0]];
    const outY: (number | null)[] = [y[0]];
    for (let b = 0; b < buckets; b++) {
        const from = 1 + Math.floor((b * interior) / buckets);
        const to = 1 + Math.floor(((b + 1) * interior) / buckets);
        let lo = -1;
        let hi = -1;
        for (let i = from; i < to; i++) {
            const v = y[i];
            if (v === null || v === undefined) continue;
            if (lo < 0 || v < (y[lo] as number)) lo = i;
            if (hi < 0 || v > (y[hi] as number)) hi = i;
        }
        if (lo < 0) continue;
        const first = Math.min(lo, hi);
        const second = Math.max(lo, hi);
        outX.push(x[first]);
        outY.push(y[first]);
        if (second !== first) {
            outX.push(x[second]);
            outY.push(y[second]);
        }
    }
    outX.push(x[length - 1]);
    outY.push(y[length - 1]);
    return { x: outX, y: outY };
}

function integerToSeconds(value: bigint): number {
    const magnitude = value < BigInt(0) ? -value : value;
    if (magnitude >= NANOSECOND_THRESHOLD) {
        // Whole microseconds as an integer keep the digits a double can hold; then to seconds.
        return Number(value / BigInt(1000)) / 1e6;
    }
    return Number(value);
}

/**
 * A cell as a number for the axis or a series (display only: the grid and the CSV keep the exact
 * text). A timestamp, an ISO time string or an integer in nanoseconds becomes seconds since the
 * epoch; null and anything not numeric become null.
 */
export function toChartNumber(value: unknown, columnType: string): number | null {
    if (value === null || value === undefined) return null;
    const type = columnType.toLowerCase();
    const isTime = type.includes("timestamp") || type.includes("date") || type.includes("time");
    let result: number;
    if (typeof value === "bigint") {
        result = integerToSeconds(value);
    } else if (value instanceof Date) {
        result = value.getTime() / 1000;
    } else if (typeof value === "number") {
        result = isTime && Math.abs(value) >= 1e11 ? value / 1000 : value;
    } else if (typeof value === "string") {
        const text = value.trim();
        if (text === "") return null;
        if (INTEGER_TEXT.test(text)) {
            result = integerToSeconds(BigInt(text));
        } else if (isTime || /^\d{4}-\d{2}-\d{2}/.test(text)) {
            const ms = Date.parse(text);
            result = ms / 1000;
        } else {
            result = Number(text);
        }
    } else {
        return null;
    }
    return Number.isFinite(result) ? result : null;
}
