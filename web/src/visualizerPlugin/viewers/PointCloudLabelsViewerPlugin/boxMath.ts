/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { LabelBox, Vec3 } from "./labelsContract";

/** The 12 edges of a box as pairs of indexes into `boxCorners`. */
export const BOX_EDGES: ReadonlyArray<readonly [number, number]> = [
    [0, 1],
    [1, 2],
    [2, 3],
    [3, 0],
    [4, 5],
    [5, 6],
    [6, 7],
    [7, 4],
    [0, 4],
    [1, 5],
    [2, 6],
    [3, 7],
];

/**
 * The 8 corners of an oriented box in the scene's coordinates: the world centre minus the render
 * origin, with the size laid out along the box's axes after a turn of `heading` radians about the
 * up (z) axis. Corners 0 to 3 are the bottom face in order round it, 4 to 7 the top face above them.
 * The subtraction is done in 64-bit floats, so a UTM-size centre keeps its precision.
 */
export function boxCorners(
    box: Pick<LabelBox, "center" | "size" | "heading">,
    origin: Vec3
): Vec3[] {
    const cos = Math.cos(box.heading);
    const sin = Math.sin(box.heading);
    const cx = box.center[0] - origin[0];
    const cy = box.center[1] - origin[1];
    const cz = box.center[2] - origin[2];
    const hx = box.size[0] / 2;
    const hy = box.size[1] / 2;
    const hz = box.size[2] / 2;
    const footprint: Array<[number, number]> = [
        [-hx, -hy],
        [hx, -hy],
        [hx, hy],
        [-hx, hy],
    ];
    const corners: Vec3[] = [];
    for (const z of [-hz, hz]) {
        for (const [x, y] of footprint) {
            corners.push([cx + x * cos - y * sin, cy + x * sin + y * cos, cz + z]);
        }
    }
    return corners;
}

/** Box centre in scene coordinates. */
export function localCenter(box: Pick<LabelBox, "center">, origin: Vec3): Vec3 {
    return [box.center[0] - origin[0], box.center[1] - origin[1], box.center[2] - origin[2]];
}

export interface Bounds {
    min: Vec3;
    max: Vec3;
}

/** The world-coordinate bounds that hold every corner of every box, or null for no boxes. */
export function boxesBounds(boxes: LabelBox[]): Bounds | null {
    if (boxes.length === 0) return null;
    const min: Vec3 = [Infinity, Infinity, Infinity];
    const max: Vec3 = [-Infinity, -Infinity, -Infinity];
    const zero: Vec3 = [0, 0, 0];
    for (const box of boxes) {
        for (const corner of boxCorners(box, zero)) {
            for (let axis = 0; axis < 3; axis++) {
                min[axis] = Math.min(min[axis], corner[axis]);
                max[axis] = Math.max(max[axis], corner[axis]);
            }
        }
    }
    return { min, max };
}

/**
 * The origin boxes are drawn against when no tile set gives one: the whole-metre floor of the boxes'
 * minimum, which keeps the numbers handed to the 32-bit GPU small.
 */
export function originForBoxes(boxes: LabelBox[]): Vec3 {
    const bounds = boxesBounds(boxes);
    if (!bounds) return [0, 0, 0];
    return [Math.floor(bounds.min[0]), Math.floor(bounds.min[1]), Math.floor(bounds.min[2])];
}

export interface BoxFilter {
    /** labels that are shown; an empty set shows none */
    labels: ReadonlySet<string>;
    minConfidence: number;
}

export function filterBoxes(boxes: LabelBox[], filter: BoxFilter): LabelBox[] {
    return boxes.filter(
        (box) => filter.labels.has(box.label) && box.confidence >= filter.minConfidence
    );
}

/** Each label with how many boxes carry it, sorted by name. */
export function labelCounts(boxes: LabelBox[]): Array<{ label: string; count: number }> {
    const counts = new Map<string, number>();
    boxes.forEach((box) => counts.set(box.label, (counts.get(box.label) ?? 0) + 1));
    return Array.from(counts, ([label, count]) => ({ label, count })).sort((a, b) =>
        a.label.localeCompare(b.label)
    );
}

/** The most boxes drawn and listed at once; the rest stay out until a filter narrows the set. */
export const MAX_DRAWN_BOXES = 2000;

/** The first `limit` boxes of a list already in confidence order, and how many were left out. */
export function capBoxes(
    sorted: LabelBox[],
    limit: number = MAX_DRAWN_BOXES
): { shown: LabelBox[]; hidden: number } {
    return sorted.length <= limit
        ? { shown: sorted, hidden: 0 }
        : { shown: sorted.slice(0, limit), hidden: sorted.length - limit };
}

/** Boxes in list order: the most confident first, ties by id. */
export function sortByConfidence(boxes: LabelBox[]): LabelBox[] {
    return [...boxes].sort((a, b) => b.confidence - a.confidence || a.id.localeCompare(b.id));
}

/**
 * The slider's starting value: the run's own threshold when the sidecar has one, clamped to 0..1,
 * else 0 so every box shows.
 */
export function defaultMinConfidence(runConfidence: number | null): number {
    if (runConfidence === null) return 0;
    return Math.min(1, Math.max(0, runConfidence));
}

export interface CameraFit {
    target: Vec3;
    /** how far from the target to stand, along the view direction */
    distance: number;
}

/**
 * Where to put the camera to see a region: look at its centre from far enough that its bounding
 * sphere fits the vertical field of view (degrees), with a margin. A region with no extent gets a
 * unit distance.
 */
export function fitToBounds(bounds: Bounds, fovDegrees: number, margin = 1.3): CameraFit {
    const target: Vec3 = [
        (bounds.min[0] + bounds.max[0]) / 2,
        (bounds.min[1] + bounds.max[1]) / 2,
        (bounds.min[2] + bounds.max[2]) / 2,
    ];
    const radius =
        Math.hypot(
            bounds.max[0] - bounds.min[0],
            bounds.max[1] - bounds.min[1],
            bounds.max[2] - bounds.min[2]
        ) / 2;
    if (!(radius > 0)) return { target, distance: 1 };
    const halfFov = (Math.max(1, Math.min(170, fovDegrees)) * Math.PI) / 360;
    return { target, distance: (radius / Math.sin(halfFov)) * margin };
}

/** The camera fit for one box, with a floor so a tiny box is not approached to its surface. */
export function fitToBox(
    box: Pick<LabelBox, "center" | "size" | "heading">,
    origin: Vec3,
    fovDegrees: number
): CameraFit {
    const corners = boxCorners(box, origin);
    const min: Vec3 = [Infinity, Infinity, Infinity];
    const max: Vec3 = [-Infinity, -Infinity, -Infinity];
    for (const corner of corners) {
        for (let axis = 0; axis < 3; axis++) {
            min[axis] = Math.min(min[axis], corner[axis]);
            max[axis] = Math.max(max[axis], corner[axis]);
        }
    }
    const fit = fitToBounds({ min, max }, fovDegrees, 2.2);
    return { target: fit.target, distance: Math.max(fit.distance, 1) };
}
