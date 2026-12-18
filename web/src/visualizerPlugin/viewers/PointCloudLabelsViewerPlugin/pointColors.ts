/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 *
 * Colour modes after viewer/pointCloud.ts of aws-samples/sample-point-cloud-object-detection-on-aws
 * (MIT-0).
 */

import { PointFormat } from "./labelsContract";
import { TilePoints } from "./tileParsing";

export type ColorMode = "rgb" | "intensity" | "height";

export const COLOR_MODE_LABELS: Record<ColorMode, string> = {
    rgb: "Colour",
    intensity: "Intensity",
    height: "Height",
};

/** The modes the point layout supports: height always, colour and intensity when stored. */
export function availableColorModes(format: PointFormat): ColorMode[] {
    if (format === "xyzrgbi") return ["rgb", "intensity", "height"];
    if (format === "xyzrgb") return ["rgb", "height"];
    return ["height"];
}

export function defaultColorMode(format: PointFormat): ColorMode {
    return availableColorModes(format)[0];
}

/** Blue, cyan, green, yellow, red from the lowest to the highest point. */
const HEIGHT_STOPS: Array<[number, number, number]> = [
    [0.15, 0.25, 0.85],
    [0.1, 0.75, 0.85],
    [0.2, 0.8, 0.3],
    [0.95, 0.85, 0.15],
    [0.9, 0.2, 0.15],
];

/** The ramp colour at `t` in 0..1 (clamped). */
export function heightRamp(t: number): [number, number, number] {
    const clamped = Number.isFinite(t) ? Math.min(1, Math.max(0, t)) : 0;
    const scaled = clamped * (HEIGHT_STOPS.length - 1);
    const lower = Math.min(Math.floor(scaled), HEIGHT_STOPS.length - 2);
    const fraction = scaled - lower;
    const a = HEIGHT_STOPS[lower];
    const b = HEIGHT_STOPS[lower + 1];
    return [
        a[0] + (b[0] - a[0]) * fraction,
        a[1] + (b[1] - a[1]) * fraction,
        a[2] + (b[2] - a[2]) * fraction,
    ];
}

/** Whether a tile has stored colour and every value of it is 0 (an 8-bit LAS colour shifted away). */
export function colorsAllZero(tile: Pick<TilePoints, "colors">): boolean {
    if (!tile.colors) return false;
    for (let i = 0; i < tile.colors.length; i++) if (tile.colors[i] !== 0) return false;
    return true;
}

/**
 * The mode to start in: colour when the layout has it, unless the first tile's colour is all 0, then
 * intensity when the set has it, else height. Colour stays selectable.
 */
export function startColorMode(
    format: PointFormat,
    firstTile?: Pick<TilePoints, "colors">
): ColorMode {
    const modes = availableColorModes(format);
    if (modes[0] === "rgb" && firstTile && colorsAllZero(firstTile)) {
        return modes.includes("intensity") ? "intensity" : "height";
    }
    return modes[0];
}

/**
 * The colour array for a tile in `mode`, three floats per point. Colour mode returns the tile's own
 * array. A mode the tile cannot supply falls back to height. `zMin` and `zMax` are the cloud's
 * height range in the tile's local coordinates, so every tile uses the same ramp.
 */
export function colorsForMode(
    tile: TilePoints,
    mode: ColorMode,
    zMin: number,
    zMax: number
): Float32Array {
    if (mode === "rgb" && tile.colors) return tile.colors;
    const out = new Float32Array(tile.count * 3);
    if (mode === "intensity" && tile.intensity) {
        for (let point = 0; point < tile.count; point++) {
            const value = Math.min(1, Math.max(0, tile.intensity[point]));
            out[point * 3] = value;
            out[point * 3 + 1] = value;
            out[point * 3 + 2] = value;
        }
        return out;
    }
    const range = zMax - zMin;
    for (let point = 0; point < tile.count; point++) {
        const t = range > 0 ? (tile.positions[point * 3 + 2] - zMin) / range : 0.5;
        const [r, g, b] = heightRamp(t);
        out[point * 3] = r;
        out[point * 3 + 1] = g;
        out[point * 3 + 2] = b;
    }
    return out;
}
