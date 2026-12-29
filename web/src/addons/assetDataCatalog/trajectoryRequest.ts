/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The queries that read a path out of a position source: the frames the table holds, and the
 * average position per time bucket. The averaging and the bucketing happen in the query (the bucket
 * projection of the time-series view), so the browser never receives more than
 * `TRAJECTORY_TARGET_POINTS` rows and derives no position itself.
 */

import {
    BUCKET_ROW_CEILING,
    buildTimeSeriesRequest,
    requestedWidthMs,
    widthChoicesMs,
    type SeriesLayout,
    type TimeAxis,
} from "./bucketAdapter";
import type { ColumnRef, DataCatalogQueryRequest, Predicate } from "./dslTypes";
import type { PositionSource } from "./trajectoryColumns";

/** The most points a path has (the overlay contract's limit); the bucket width is chosen for it. */
export const TRAJECTORY_TARGET_POINTS = 5000;
/** The most frames the frame query reads; a table with more is refused as not one recording. */
export const MAX_FRAMES = 20;

export const FRAME_ALIAS = "frame_name";
export const FRAME_COUNT_ALIAS = "frame_rows";

/** Values of the path query in layout order: x, y, z, then qx, qy, qz, qw when the table has them. */
export function valueRefs(source: PositionSource): { path: string; ref: ColumnRef }[] {
    const refs: { path: string; ref: ColumnRef }[] = [
        { path: "x", ref: source.x },
        { path: "y", ref: source.y },
        { path: "z", ref: source.z },
    ];
    if (source.quaternion) {
        refs.push(
            { path: "qx", ref: source.quaternion.x },
            { path: "qy", ref: source.quaternion.y },
            { path: "qz", ref: source.quaternion.z },
            { path: "qw", ref: source.quaternion.w }
        );
    }
    return refs;
}

/** The rows per frame of the source's table (grouped by the frame column); needs `source.frame`. */
export function buildFramesRequest(source: PositionSource): DataCatalogQueryRequest | undefined {
    if (!source.frame) return undefined;
    return {
        table: source.table,
        mode: "aggregate",
        select: [
            { kind: "column", ref: source.frame, as: FRAME_ALIAS },
            { kind: "aggregate", fn: "count", as: FRAME_COUNT_ALIAS },
        ],
        groupBy: [source.frame],
        orderBy: [{ alias: FRAME_COUNT_ALIAS, direction: "desc" }],
        limit: MAX_FRAMES + 1,
    };
}

export const PAIR_PARENT_ALIAS = "parent_frame";
export const PAIR_CHILD_ALIAS = "child_frame";
export const PAIR_COUNT_ALIAS = "pair_rows";
/** The most frame pairs the pair query reads (one more tells the view the list was cut). */
export const MAX_FRAME_PAIRS = 100;

/** The rows per (parent, child) frame pair of a transforms table, most rows first. */
export function buildPairsRequest(source: PositionSource): DataCatalogQueryRequest | undefined {
    if (!source.parent || !source.child) return undefined;
    return {
        table: source.table,
        mode: "aggregate",
        select: [
            { kind: "column", ref: source.parent, as: PAIR_PARENT_ALIAS },
            { kind: "column", ref: source.child, as: PAIR_CHILD_ALIAS },
            { kind: "aggregate", fn: "count", as: PAIR_COUNT_ALIAS },
        ],
        groupBy: [source.parent, source.child],
        orderBy: [{ alias: PAIR_COUNT_ALIAS, direction: "desc" }],
        limit: MAX_FRAME_PAIRS + 1,
    };
}

/** The condition that keeps the rows of one direct parent-child edge. */
export function pairCondition(
    source: PositionSource,
    parent: string,
    child: string
): Predicate | undefined {
    if (!source.parent || !source.child) return undefined;
    return {
        kind: "and",
        args: [
            { kind: "cmp", ref: source.parent, op: "eq", literal: parent },
            { kind: "cmp", ref: source.child, op: "eq", literal: child },
        ],
    };
}

/** The condition that keeps one frame's rows. */
export const frameCondition = (source: PositionSource, frame: string): Predicate | undefined =>
    source.frame ? { kind: "cmp", ref: source.frame, op: "eq", literal: frame } : undefined;

/**
 * The smallest bucket width (milliseconds of real time) the column can take that gives at most
 * `TRAJECTORY_TARGET_POINTS` buckets over the range; the widest width when none does.
 */
export function chooseTrajectoryBucketMs(rangeMs: number, axis: TimeAxis): number {
    const choices = widthChoicesMs(axis);
    for (const step of choices) {
        if (Math.ceil(rangeMs / step) <= TRAJECTORY_TARGET_POINTS) return step;
    }
    return choices[choices.length - 1];
}

export interface TrajectoryRequestParams {
    source: PositionSource;
    axis: TimeAxis;
    fromMs: number;
    toMs: number;
    frame?: string;
    /** A transform source: the direct edge to read (frame is then the parent). */
    pair?: { parent: string; child: string };
}

/** The path query and the layout to read its rows. */
export function buildTrajectoryRequest(params: TrajectoryRequestParams): {
    request: DataCatalogQueryRequest;
    layout: SeriesLayout;
    widthMs: number;
} {
    const { source, axis } = params;
    const widthMs = requestedWidthMs({
        axis,
        widthMs: chooseTrajectoryBucketMs(params.toMs - params.fromMs, axis),
    });
    const { request, layout } = buildTimeSeriesRequest({
        table: source.table,
        timeRef: source.timeRef,
        axis,
        values: valueRefs(source),
        aggregates: ["avg"],
        fromMs: params.fromMs,
        toMs: params.toMs,
        widthMs,
        extraWhere: params.pair
            ? pairCondition(source, params.pair.parent, params.pair.child)
            : params.frame
            ? frameCondition(source, params.frame)
            : undefined,
    });
    // The time-series builder limits to the bucket ceiling; a path never needs more than its target.
    request.limit = Math.min(BUCKET_ROW_CEILING, TRAJECTORY_TARGET_POINTS + 1);
    return { request, layout, widthMs };
}
