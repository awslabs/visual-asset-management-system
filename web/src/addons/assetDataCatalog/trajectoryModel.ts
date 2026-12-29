/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Turns the rows of a path query into the overlay's `TrajectoryPath`. The rows hold one bucket
 * start and the average position (and orientation) per bucket, exactly as the API returns them:
 * a time column of epoch nanoseconds comes back as a number below 2^53 and as text above it, and
 * a double that is not finite comes back as text (`NaN`). Nothing here reads a permission or
 * adds a position: a bucket whose coordinates are missing or not finite is dropped and counted.
 */

import type { TimeAxis } from "./bucketAdapter";
import { locateColumns, type SeriesLayout } from "./bucketAdapter";
import {
    MAX_TRAJECTORY_POINTS,
    type TrajectoryPath,
    type TrajectoryUpAxis,
} from "../../visualizerPlugin/overlays/trajectoryOverlay";

const NS_PER_UNIT: Record<string, bigint> = {
    ns: BigInt(1),
    us: BigInt(1000),
    ms: BigInt(1_000_000),
    s: BigInt(1_000_000_000),
};

/** A bucket start as nanoseconds since the epoch, exact for integers; null when unreadable. */
export function bucketStartNs(value: unknown, axis: TimeAxis): bigint | null {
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
        return Number.isFinite(ms) ? BigInt(Math.round(ms)) * NS_PER_UNIT.ms : null;
    }
    try {
        let integer: bigint;
        if (typeof value === "bigint") integer = value;
        else if (typeof value === "number" && Number.isFinite(value))
            integer = BigInt(Math.trunc(value));
        else if (typeof value === "string" && /^-?\d{1,20}$/.test(value.trim()))
            integer = BigInt(value.trim());
        else return null;
        return integer * NS_PER_UNIT[axis.unit];
    } catch {
        return null;
    }
}

/** A coordinate from a cell: a finite number, or null (null cell, `NaN` text, anything else). */
export function readCoordinate(value: unknown): number | null {
    if (typeof value === "number") return Number.isFinite(value) ? value : null;
    if (typeof value === "string" && value.trim() !== "") {
        const parsed = Number(value);
        return Number.isFinite(parsed) ? parsed : null;
    }
    return null;
}

export interface TrajectoryBuildOptions {
    id: string;
    label: string;
    frameId: string;
    upAxis?: TrajectoryUpAxis;
    /** The bucket width in nanoseconds the query used (gaps are measured against it). */
    bucketNs: bigint;
    /** The query said its rows were cut (the row limit); the path ends where they end. */
    truncated?: boolean;
}

export interface TrajectoryBuild {
    path?: TrajectoryPath;
    /** Buckets left out because a coordinate was missing or not finite. */
    dropped: number;
    /** Points left out because the path would exceed the overlay's limit. */
    thinned: number;
    truncated: boolean;
    /** Why there is no path. */
    reason?: string;
}

/** The gap rule: a break where the time between two points is above both of these. */
const GAP_BUCKETS = BigInt(3);
const GAP_MEDIANS = BigInt(10);

const median = (values: bigint[]): bigint => {
    if (values.length === 0) return BigInt(0);
    const sorted = [...values].sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
    return sorted[sorted.length >> 1];
};

/** Which of `count` points a uniform thinning to `limit` points keeps (first and last included). */
export function thinIndexes(count: number, limit: number): number[] {
    if (count <= limit) return Array.from({ length: count }, (_, i) => i);
    const kept: number[] = [];
    for (let i = 0; i < limit; i++) kept.push(Math.round((i * (count - 1)) / (limit - 1)));
    return kept.filter((index, i) => i === 0 || index !== kept[i - 1]);
}

export function buildTrajectory(
    result: { columns: { name: string }[]; rows: unknown[][] },
    layout: SeriesLayout,
    options: TrajectoryBuildOptions
): TrajectoryBuild {
    const at = locateColumns(result.columns, layout);
    const outcome = (partial: Partial<TrajectoryBuild>): TrajectoryBuild => ({
        dropped: 0,
        thinned: 0,
        truncated: options.truncated === true,
        ...partial,
    });
    const columnsFor = (path: string) => at?.values.find((value) => value.path === path)?.at.avg;
    const [xi, yi, zi] = [columnsFor("x"), columnsFor("y"), columnsFor("z")];
    if (!at || xi === undefined || yi === undefined || zi === undefined) {
        return outcome({
            reason: "The result does not hold the position columns that were asked for.",
        });
    }
    const quatAt = ["qx", "qy", "qz", "qw"].map(columnsFor);
    const hasQuat = quatAt.every((index) => index !== undefined);

    type Sample = { t: bigint; p: [number, number, number]; q: number[] };
    const samples: Sample[] = [];
    let dropped = 0;
    for (const row of result.rows) {
        const t = bucketStartNs(row[at.bucket], layout.axis);
        const x = readCoordinate(row[xi]);
        const y = readCoordinate(row[yi]);
        const z = readCoordinate(row[zi]);
        if (t === null || x === null || y === null || z === null) {
            dropped += 1;
            continue;
        }
        const q = hasQuat ? quatAt.map((index) => readCoordinate(row[index as number]) ?? NaN) : [];
        samples.push({ t, p: [x, y, z], q });
    }
    samples.sort((a, b) => (a.t < b.t ? -1 : a.t > b.t ? 1 : 0));
    // Two buckets with one start (a repeated row) keep the first.
    const unique = samples.filter((sample, i) => i === 0 || sample.t !== samples[i - 1].t);
    if (unique.length === 0) {
        return outcome({
            dropped,
            reason:
                result.rows.length === 0
                    ? "The table has no rows in this time range."
                    : "No row has a finite position.",
        });
    }
    const keep = thinIndexes(unique.length, MAX_TRAJECTORY_POINTS);
    const chosen = keep.map((index) => unique[index]);
    const count = chosen.length;
    const xyz = new Float64Array(count * 3);
    const timesNs = new BigInt64Array(count);
    const quat = hasQuat ? new Float64Array(count * 4) : undefined;
    chosen.forEach((sample, i) => {
        xyz.set(sample.p, 3 * i);
        timesNs[i] = sample.t;
        if (quat) quat.set(sample.q, 4 * i);
    });

    const deltas: bigint[] = [];
    for (let i = 1; i < count; i++) deltas.push(timesNs[i] - timesNs[i - 1]);
    const threshold = [options.bucketNs * GAP_BUCKETS, median(deltas) * GAP_MEDIANS].reduce(
        (a, b) => (a > b ? a : b)
    );
    const breaks: number[] = [];
    for (let i = 1; i < count; i++) {
        if (timesNs[i] - timesNs[i - 1] > threshold) breaks.push(i);
    }
    return outcome({
        dropped,
        thinned: unique.length - count,
        path: {
            id: options.id,
            label: options.label,
            frameId: options.frameId,
            upAxis: options.upAxis ?? "z",
            xyz,
            timesNs,
            quat,
            breaks,
        },
    });
}

/** The (parent, child) pairs of a pair query's rows, most rows first, with their row counts. */
export function readPairs(result: {
    columns: { name: string }[];
    rows: unknown[][];
}): { parent: string; child: string; rows: number }[] {
    const at = (name: string) => result.columns.findIndex((c) => c.name === name);
    const [parent, child, rows] = [at("parent_frame"), at("child_frame"), at("pair_rows")];
    if (parent < 0 || child < 0 || rows < 0) return [];
    const text = (value: unknown) => (value === null || value === undefined ? "" : String(value));
    return result.rows.map((row) => ({
        parent: text(row[parent]),
        child: text(row[child]),
        rows: Number(row[rows] ?? 0),
    }));
}

/** The frame names of a frame query's rows, most rows first, with their row counts. */
export function readFrames(result: {
    columns: { name: string }[];
    rows: unknown[][];
}): { name: string; rows: number }[] {
    const name = result.columns.findIndex((c) => c.name === "frame_name");
    const rows = result.columns.findIndex((c) => c.name === "frame_rows");
    if (name < 0 || rows < 0) return [];
    return result.rows.map((row) => ({
        name: row[name] === null || row[name] === undefined ? "" : String(row[name]),
        rows: Number(row[rows] ?? 0),
    }));
}
