/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 *
 * Tile layout after viewer/pointCloud.ts of aws-samples/sample-point-cloud-object-detection-on-aws
 * (MIT-0), rewritten for the VAMS tile contract: little-endian Float32, interleaved, no header,
 * local coordinates.
 */

import { POINT_FORMAT_STRIDE, PointFormat, TileEntry, TileIndex } from "./labelsContract";

/**
 * The most points the viewer holds in memory at once, the overview included. It equals the cap the
 * pipeline puts on a tile set (`MAX_TILED_POINTS` in
 * `backendPipelines/analysis/pointCloudLabeling/container/src/vams_pointcloud_labeling/viewer_tiles.py`),
 * so a set the pipeline wrote always loads whole; a larger set skips the detail tiles that do not fit.
 *
 * Memory at the full budget, in the browser's JavaScript heap, per point: positions 12 bytes, stored
 * colour 12, intensity 4, and a 12 byte colour buffer for the intensity and height modes (colour mode
 * reuses the stored array). That is 28 bytes in colour mode and at most 40 bytes, so up to 140 MB and
 * at most 200 MB at 5,000,000 points; the GPU holds a further 24 bytes per point (120 MB). The levels
 * are disjoint, so the overview and the detail tiles are drawn together without drawing a point twice.
 */
export const POINT_BUDGET = 5_000_000;

export interface TilePoints {
    /** x, y, z per point, local to the tile set's origin */
    positions: Float32Array;
    /** r, g, b per point in 0..1, or null when the layout has no colour */
    colors: Float32Array | null;
    /** intensity per point in 0..1, or null when the layout has none */
    intensity: Float32Array | null;
    count: number;
}

/** Thrown for tile bytes that do not fit the layout the index names. */
export class TileFormatError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "TileFormatError";
    }
}

/**
 * Splits one tile's bytes into positions, colours and intensity. The file is little-endian whatever
 * the host is, so each value is read through a DataView. The length must be a whole number of
 * points, and must match `expectedCount` when the index gives one.
 */
export function parseTile(
    buffer: ArrayBuffer,
    format: PointFormat,
    expectedCount?: number
): TilePoints {
    const stride = POINT_FORMAT_STRIDE[format];
    const bytesPerPoint = stride * 4;
    if (buffer.byteLength % bytesPerPoint !== 0) {
        throw new TileFormatError("A point tile does not hold a whole number of points.");
    }
    const count = buffer.byteLength / bytesPerPoint;
    if (expectedCount !== undefined && count !== expectedCount) {
        throw new TileFormatError("A point tile holds a different number of points than listed.");
    }
    const view = new DataView(buffer);
    const positions = new Float32Array(count * 3);
    const colors = stride >= 6 ? new Float32Array(count * 3) : null;
    const intensity = stride === 7 ? new Float32Array(count) : null;
    for (let point = 0; point < count; point++) {
        const base = point * bytesPerPoint;
        for (let axis = 0; axis < 3; axis++) {
            positions[point * 3 + axis] = view.getFloat32(base + axis * 4, true);
        }
        if (colors) {
            for (let channel = 0; channel < 3; channel++) {
                colors[point * 3 + channel] = view.getFloat32(base + (3 + channel) * 4, true);
            }
        }
        if (intensity) intensity[point] = view.getFloat32(base + 24, true);
    }
    return { positions, colors, intensity, count };
}

export interface TilePlan {
    tile: TileEntry;
    /** false when loading it would pass the budget */
    withinBudget: boolean;
}

/**
 * Which tiles to load, in the order to load them: the overview first, then the detail tiles in the
 * order the index lists them, each only while the points held stay within `budget`. A tile that
 * would pass it is skipped, and a later, smaller one may still fit. The overview is always planned,
 * since without it nothing is drawn.
 */
export function planTiles(index: TileIndex, budget: number = POINT_BUDGET): TilePlan[] {
    const overview = index.tiles.filter((tile) => tile.level === 0);
    const detail = index.tiles.filter((tile) => tile.level !== 0);
    const plan: TilePlan[] = [];
    let held = 0;
    for (const tile of overview.slice(0, 1)) {
        plan.push({ tile, withinBudget: true });
        held += tile.pointCount;
    }
    for (const tile of detail) {
        const fits = held + tile.pointCount <= budget;
        plan.push({ tile, withinBudget: fits });
        if (fits) held += tile.pointCount;
    }
    return plan;
}

/** The tiles `planTiles` keeps, and how many points they hold. */
export function plannedLoad(plan: TilePlan[]): { tiles: TileEntry[]; points: number } {
    const tiles = plan.filter((entry) => entry.withinBudget).map((entry) => entry.tile);
    return { tiles, points: tiles.reduce((sum, tile) => sum + tile.pointCount, 0) };
}
