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

/** The most tiles one index makes the viewer request: the overview and its detail tiles. */
export const MAX_PLANNED_TILES = 64;

/** The most points the pipeline puts in one tile, by level (the overview is level 0). */
export const OVERVIEW_POINT_LIMIT = 1_000_000;
export const DETAIL_POINT_LIMIT = 500_000;

/** The most points a tile may hold for its level; an index `pointCount` over it is refused. */
export function tilePointLimit(tile: Pick<TileEntry, "level">): number {
    return tile.level === 0 ? OVERVIEW_POINT_LIMIT : DETAIL_POINT_LIMIT;
}

export const TILE_TOO_LARGE_MESSAGE =
    "A point tile is larger than the pipeline writes, so it was not loaded.";

export interface TilePoints {
    /** x, y, z per point, local to the tile set's origin */
    positions: Float32Array;
    /** r, g, b per point in 0..1, or null when the layout has no colour */
    colors: Float32Array | null;
    /** intensity per point in 0..1, or null when the layout has none */
    intensity: Float32Array | null;
    count: number;
    /** points left out because a coordinate was NaN or infinite */
    dropped: number;
}

/** Thrown for tile bytes that do not fit the layout the index names. */
export class TileFormatError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "TileFormatError";
    }
}

/** True on a little-endian host, where a Float32Array view reads the tile's bytes as they are. */
export const HOST_IS_LITTLE_ENDIAN = new Uint8Array(new Uint16Array([1]).buffer)[0] === 1;

/**
 * Splits one tile's bytes into positions, colours and intensity. The file is little-endian. On a
 * little-endian host the bytes are read through a Float32Array view (copied first when the view's
 * offset is not a multiple of 4); on a big-endian host each value is read through a DataView. Both
 * paths give the same result. The length must be a whole number of points, and must match
 * `expectedCount` when the index gives one.
 *
 * A point with a NaN or infinite coordinate is dropped and counted in `dropped`, because one such
 * point would make the camera fit and the bounds meaningless. A NaN or infinite colour or intensity
 * reads as 0.
 */
export function parseTile(
    input: ArrayBuffer | Uint8Array,
    format: PointFormat,
    expectedCount?: number,
    littleEndianHost: boolean = HOST_IS_LITTLE_ENDIAN
): TilePoints {
    const bytes = input instanceof Uint8Array ? input : new Uint8Array(input);
    const stride = POINT_FORMAT_STRIDE[format];
    const bytesPerPoint = stride * 4;
    if (bytes.byteLength % bytesPerPoint !== 0) {
        throw new TileFormatError("A point tile does not hold a whole number of points.");
    }
    const count = bytes.byteLength / bytesPerPoint;
    if (expectedCount !== undefined && count !== expectedCount) {
        throw new TileFormatError("A point tile holds a different number of points than listed.");
    }
    let read: (point: number, field: number) => number;
    if (littleEndianHost) {
        const aligned = bytes.byteOffset % 4 === 0 ? bytes : bytes.slice();
        const floats = new Float32Array(aligned.buffer, aligned.byteOffset, count * stride);
        read = (point, field) => floats[point * stride + field];
    } else {
        const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
        read = (point, field) => view.getFloat32((point * stride + field) * 4, true);
    }
    let positions = new Float32Array(count * 3);
    let colors = stride >= 6 ? new Float32Array(count * 3) : null;
    let intensity = stride === 7 ? new Float32Array(count) : null;
    let kept = 0;
    for (let point = 0; point < count; point++) {
        const x = read(point, 0);
        const y = read(point, 1);
        const z = read(point, 2);
        if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) continue;
        positions[kept * 3] = x;
        positions[kept * 3 + 1] = y;
        positions[kept * 3 + 2] = z;
        if (colors) {
            for (let channel = 0; channel < 3; channel++) {
                const value = read(point, 3 + channel);
                colors[kept * 3 + channel] = Number.isFinite(value) ? value : 0;
            }
        }
        if (intensity) {
            const value = read(point, 6);
            intensity[kept] = Number.isFinite(value) ? value : 0;
        }
        kept += 1;
    }
    if (kept < count) {
        positions = positions.slice(0, kept * 3);
        colors = colors ? colors.slice(0, kept * 3) : null;
        intensity = intensity ? intensity.slice(0, kept) : null;
    }
    return { positions, colors, intensity, count: kept, dropped: count - kept };
}

export interface TilePlan {
    tile: TileEntry;
    /** false when the tile will not be loaded: it is over its limit or would pass the budget */
    withinBudget: boolean;
    /** true when the index's point count is over the limit for the tile's level */
    overLimit: boolean;
}

/**
 * Which tiles to load, in the order to load them: the overview first, then the detail tiles in the
 * order the index lists them, each only while the points held stay within `budget`. A tile that
 * would pass it is skipped, and a later, smaller one may still fit. A tile whose point count is over
 * the limit for its level (`tilePointLimit`) is refused before it is read, the overview included.
 */
export function planTiles(index: TileIndex, budget: number = POINT_BUDGET): TilePlan[] {
    const overview = index.tiles.filter((tile) => tile.level === 0).slice(0, 1);
    const detail = index.tiles.filter((tile) => tile.level !== 0);
    const plan: TilePlan[] = [];
    let held = 0;
    let loaded = 0;
    for (const tile of [...overview, ...detail]) {
        const overLimit = tile.pointCount > tilePointLimit(tile);
        const fits = !overLimit && loaded < MAX_PLANNED_TILES && held + tile.pointCount <= budget;
        plan.push({ tile, withinBudget: fits, overLimit });
        if (fits) {
            held += tile.pointCount;
            loaded += 1;
        }
    }
    return plan;
}

/** The tiles `planTiles` keeps, and how many points they hold. */
export function plannedLoad(plan: TilePlan[]): { tiles: TileEntry[]; points: number } {
    const tiles = plan.filter((entry) => entry.withinBudget).map((entry) => entry.tile);
    return { tiles, points: tiles.reduce((sum, tile) => sum + tile.pointCount, 0) };
}
