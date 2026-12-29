/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The trajectory overlay contract: a recorded path (points, nanosecond times, one frame id) that a
 * 3D viewer MAY draw over its scene. The contract has no network access, no permission and no
 * stored state beyond the page. Whoever holds the data (the Data Catalog add-on builds a path from
 * the odometry columns of a catalogued ROS 2 bag, through the authorized query routes) publishes a
 * path with `setTrajectory`; a viewer that supports the overlay reads it with `getTrajectory` and
 * `subscribeTrajectory`. A viewer that never calls these functions is not affected.
 *
 * Rules the contract enforces for every publisher:
 * - one frame: a path has exactly one `frameId`; two frames are never mixed in one path, and a
 *   second publish replaces the first (there is one path at a time);
 * - bounded: at most `MAX_TRAJECTORY_POINTS` points;
 * - finite numbers only, times strictly ascending, coordinates in metres;
 * - the time cursor is not part of the path: see `trajectoryPlayhead.ts`.
 */

/** The most points one published path holds (the builder downsamples to this many). */
export const MAX_TRAJECTORY_POINTS = 5000;

/** The axis that points up in the path's frame: ROS frames are Z-up, many scenes are Y-up. */
export type TrajectoryUpAxis = "z" | "y";

export interface TrajectoryPath {
    /** A stable id of the source (for example `database/asset/table`); a new id replaces the path. */
    id: string;
    /** A short name for the viewer's control and the text summary. */
    label: string;
    /** The one coordinate frame of every point, as recorded (`odom`, `map`). Empty when unknown. */
    frameId: string;
    upAxis: TrajectoryUpAxis;
    /** x, y, z of point i at 3i, 3i+1, 3i+2, in metres. */
    xyz: Float64Array;
    /** Nanoseconds since the epoch of point i, strictly ascending. */
    timesNs: BigInt64Array;
    /** Optional orientation of point i as x, y, z, w at 4i..4i+3; NaN components mean unknown. */
    quat?: Float64Array;
    /** Indexes i (> 0) where a new segment starts because data is missing before point i. */
    breaks: number[];
}

export type TrajectoryValidation = { ok: true } | { ok: false; reason: string };

/** The first reason a path is not acceptable, or ok. Never throws. */
export function validateTrajectory(path: TrajectoryPath | null | undefined): TrajectoryValidation {
    if (!path) return { ok: false, reason: "No path." };
    const count = path.timesNs?.length ?? 0;
    if (count === 0) return { ok: false, reason: "The path has no points." };
    if (count > MAX_TRAJECTORY_POINTS) {
        return {
            ok: false,
            reason: `The path has ${count} points; the most allowed is ${MAX_TRAJECTORY_POINTS}.`,
        };
    }
    if (path.xyz.length !== count * 3) {
        return { ok: false, reason: "The coordinates do not match the times." };
    }
    if (path.quat && path.quat.length !== count * 4) {
        return { ok: false, reason: "The orientations do not match the times." };
    }
    for (let i = 0; i < path.xyz.length; i++) {
        if (!Number.isFinite(path.xyz[i])) {
            return { ok: false, reason: "A coordinate is not a finite number." };
        }
    }
    for (let i = 1; i < count; i++) {
        if (path.timesNs[i] <= path.timesNs[i - 1]) {
            return { ok: false, reason: "The times are not in ascending order." };
        }
    }
    for (const index of path.breaks) {
        if (!Number.isInteger(index) || index <= 0 || index >= count) {
            return { ok: false, reason: "A segment break is outside the path." };
        }
    }
    return { ok: true };
}

// ---------------------------------------------------------------------------------------------
// The one published path
// ---------------------------------------------------------------------------------------------

type Listener = () => void;

let current: TrajectoryPath | null = null;
let visible = true;
let version = 0;
const listeners = new Set<Listener>();

const notify = () => {
    version += 1;
    for (const listener of Array.from(listeners)) listener();
};

/** Publishes a path (or clears it with null). An invalid path is refused and leaves the old one. */
export function setTrajectory(path: TrajectoryPath | null): TrajectoryValidation {
    if (path === null) {
        if (current !== null) {
            current = null;
            notify();
        }
        return { ok: true };
    }
    const checked = validateTrajectory(path);
    if (!checked.ok) return checked;
    current = path;
    notify();
    return checked;
}

export const getTrajectory = (): TrajectoryPath | null => current;

/** Whether the viewer should draw the path (the publisher's and the viewer's shared switch). */
export const isTrajectoryVisible = (): boolean => visible;

export function setTrajectoryVisible(value: boolean): void {
    if (visible === value) return;
    visible = value;
    notify();
}

/** A number that changes on every publish, clear and visibility change (for `useSyncExternalStore`). */
export const getTrajectoryVersion = (): number => version;

export function subscribeTrajectory(listener: Listener): () => void {
    listeners.add(listener);
    return () => {
        listeners.delete(listener);
    };
}

/** Clears the path and the switch; for tests and for sign-out. */
export function resetTrajectory(): void {
    current = null;
    visible = true;
    notify();
}

// ---------------------------------------------------------------------------------------------
// Pure helpers shared by every viewer that draws the path
// ---------------------------------------------------------------------------------------------

/**
 * The index of the last point at or before `timeNs`; -1 when the time is before the first point.
 * A time after the last point gives the last index.
 */
export function indexAtOrBefore(timesNs: BigInt64Array, timeNs: bigint): number {
    let low = 0;
    let high = timesNs.length - 1;
    if (high < 0 || timeNs < timesNs[0]) return -1;
    while (low < high) {
        const middle = (low + high + 1) >> 1;
        if (timesNs[middle] <= timeNs) low = middle;
        else high = middle - 1;
    }
    return low;
}

/**
 * A point of the path in a Y-up scene. A Z-up path (x forward, y left, z up) maps to
 * x, z, -y, which keeps the handedness; a Y-up path is taken as is.
 */
export function toYUp(
    upAxis: TrajectoryUpAxis,
    x: number,
    y: number,
    z: number
): [number, number, number] {
    return upAxis === "z" ? [x, z, -y] : [x, y, z];
}

/**
 * The forward direction (the body's +x axis) a unit quaternion x, y, z, w gives, or null when the
 * quaternion is unknown (a NaN component), not finite or has no length. The input is normalized,
 * so a recorded quaternion that is a little off unit length still gives a direction.
 */
export function forwardFromQuaternion(
    x: number,
    y: number,
    z: number,
    w: number
): [number, number, number] | null {
    if (![x, y, z, w].every(Number.isFinite)) return null;
    const length = Math.hypot(x, y, z, w);
    if (length < 1e-9) return null;
    const [qx, qy, qz, qw] = [x / length, y / length, z / length, w / length];
    return [1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy + qz * qw), 2 * (qx * qz - qy * qw)];
}

/** The straight-line length of the path in metres (segments across a break do not count). */
export function pathLengthMetres(path: TrajectoryPath): number {
    const count = path.timesNs.length;
    const broken = new Set(path.breaks);
    let total = 0;
    for (let i = 1; i < count; i++) {
        if (broken.has(i)) continue;
        total += Math.hypot(
            path.xyz[3 * i] - path.xyz[3 * i - 3],
            path.xyz[3 * i + 1] - path.xyz[3 * i - 2],
            path.xyz[3 * i + 2] - path.xyz[3 * i - 1]
        );
    }
    return total;
}

const formatSeconds = (ns: bigint): string => {
    const seconds = Number(ns) / 1e9;
    return seconds >= 100 ? seconds.toFixed(0) : seconds.toFixed(1);
};

/** The text alternative to the drawn path (frame, points, duration, length, gaps). */
export function trajectorySummary(path: TrajectoryPath): string {
    const count = path.timesNs.length;
    const duration = path.timesNs[count - 1] - path.timesNs[0];
    const frame = path.frameId ? `frame ${path.frameId}` : "frame not recorded";
    const gaps = path.breaks.length
        ? `, ${path.breaks.length} ${path.breaks.length === 1 ? "gap" : "gaps"} in the data`
        : "";
    return `${path.label}: ${count} points in ${frame}, ${formatSeconds(
        duration
    )} s long, ${pathLengthMetres(path).toFixed(1)} m${gaps}.`;
}
