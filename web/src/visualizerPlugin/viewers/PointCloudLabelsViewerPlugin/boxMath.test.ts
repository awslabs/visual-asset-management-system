/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    BOX_EDGES,
    boxCorners,
    MAX_DRAWN_BOXES,
    boxesBounds,
    capBoxes,
    defaultMinConfidence,
    filterBoxes,
    fitToBounds,
    fitToBox,
    labelCounts,
    localCenter,
    originForBoxes,
    sortByConfidence,
} from "./boxMath";
import { classColorHex } from "./classColors";
import { LabelBox } from "./labelsContract";

const box = (overrides: Partial<LabelBox> = {}): LabelBox => ({
    id: "b",
    label: "chair",
    labelIndex: 1,
    confidence: 0.8,
    center: [0, 0, 0],
    size: [2, 4, 6],
    heading: 0,
    status: "proposed",
    ...overrides,
});

const near = (actual: number[], expected: number[]) =>
    actual.forEach((value, i) => expect(value).toBeCloseTo(expected[i], 9));

describe("boxCorners", () => {
    it("lays an unrotated box out around its centre, bottom face first", () => {
        const corners = boxCorners(box({ center: [10, 20, 30] }), [0, 0, 0]);
        expect(corners).toHaveLength(8);
        expect(corners[0]).toEqual([9, 18, 27]);
        expect(corners[2]).toEqual([11, 22, 27]);
        expect(corners[4]).toEqual([9, 18, 33]);
        expect(corners[6]).toEqual([11, 22, 33]);
    });

    it("turns the footprint about the up axis by the heading and leaves heights alone", () => {
        const corners = boxCorners(box({ heading: Math.PI / 2 }), [0, 0, 0]);
        // (-1, -2) turned 90 degrees counter-clockwise is (2, -1).
        near(corners[0], [2, -1, -3]);
        near(corners[1], [2, 1, -3]);
        near(corners[4], [2, -1, 3]);
    });

    it("keeps the box's centre as the mean of its corners at any heading", () => {
        const corners = boxCorners(box({ center: [5, 6, 7], heading: 0.7 }), [0, 0, 0]);
        const mean = [0, 1, 2].map(
            (axis) => corners.reduce((sum, corner) => sum + corner[axis], 0) / 8
        );
        near(mean, [5, 6, 7]);
    });

    it("keeps each edge the length of its box side at any heading", () => {
        const corners = boxCorners(box({ heading: 1.1 }), [0, 0, 0]);
        const length = (a: number, b: number) =>
            Math.hypot(
                corners[a][0] - corners[b][0],
                corners[a][1] - corners[b][1],
                corners[a][2] - corners[b][2]
            );
        expect(length(0, 1)).toBeCloseTo(2, 9);
        expect(length(1, 2)).toBeCloseTo(4, 9);
        expect(length(0, 4)).toBeCloseTo(6, 9);
    });

    it("subtracts the origin before the cast, so UTM-size centres keep their precision", () => {
        const world = box({ center: [500123.456, 4100456.789, 12.5], size: [1, 1, 1] });
        const corners = boxCorners(world, [500000, 4100000, 0]);
        near(localCenter(world, [500000, 4100000, 0]), [123.456, 456.789, 12.5]);
        expect(corners[0][0]).toBeCloseTo(122.956, 9);
        // Through float32 the local value is still within 1e-5 of the exact one.
        expect(Math.abs(Math.fround(corners[0][0]) - 122.956)).toBeLessThan(1e-5);
        // Without the subtraction float32 loses more than a centimetre.
        expect(Math.abs(Math.fround(500123.456) - 500123.456)).toBeGreaterThan(1e-2);
    });

    it("names 12 edges between corners that exist", () => {
        expect(BOX_EDGES).toHaveLength(12);
        BOX_EDGES.forEach(([from, to]) => {
            expect(from).toBeGreaterThanOrEqual(0);
            expect(to).toBeLessThan(8);
            expect(from).not.toBe(to);
        });
    });
});

describe("bounds and origin", () => {
    it("has no bounds for no boxes and a zero origin", () => {
        expect(boxesBounds([])).toBeNull();
        expect(originForBoxes([])).toEqual([0, 0, 0]);
    });

    it("bounds every corner of every box", () => {
        const bounds = boxesBounds([
            box({ center: [0, 0, 0], size: [2, 2, 2] }),
            box({ center: [10, 0, 0], size: [2, 2, 2] }),
        ]);
        expect(bounds).toEqual({ min: [-1, -1, -1], max: [11, 1, 1] });
    });

    it("floors the origin to whole metres of the boxes' minimum", () => {
        expect(
            originForBoxes([box({ center: [500123.4, 4100000.9, 5.5], size: [1, 1, 1] })])
        ).toEqual([500122, 4100000, 5]);
    });
});

describe("filters", () => {
    const boxes = [
        box({ id: "a", label: "chair", confidence: 0.9 }),
        box({ id: "b", label: "table", confidence: 0.6 }),
        box({ id: "c", label: "chair", confidence: 0.3 }),
    ];

    it("keeps the boxes of the shown classes at or above the confidence", () => {
        expect(
            filterBoxes(boxes, { labels: new Set(["chair", "table"]), minConfidence: 0.6 }).map(
                (b) => b.id
            )
        ).toEqual(["a", "b"]);
        expect(
            filterBoxes(boxes, { labels: new Set(["chair"]), minConfidence: 0 }).map((b) => b.id)
        ).toEqual(["a", "c"]);
        expect(filterBoxes(boxes, { labels: new Set(), minConfidence: 0 })).toEqual([]);
    });

    it("counts boxes per label by name", () => {
        expect(labelCounts(boxes)).toEqual([
            { label: "chair", count: 2 },
            { label: "table", count: 1 },
        ]);
    });

    it("lists the most confident first", () => {
        expect(sortByConfidence(boxes).map((b) => b.id)).toEqual(["a", "b", "c"]);
        expect(boxes.map((b) => b.id)).toEqual(["a", "b", "c"]);
    });

    it("starts the slider at the run's confidence, clamped, else 0", () => {
        expect(defaultMinConfidence(0.5)).toBe(0.5);
        expect(defaultMinConfidence(null)).toBe(0);
        expect(defaultMinConfidence(1.5)).toBe(1);
        expect(defaultMinConfidence(-1)).toBe(0);
    });
});

describe("camera fit", () => {
    it("looks at the centre from outside the bounding sphere", () => {
        const fit = fitToBounds({ min: [0, 0, 0], max: [10, 10, 10] }, 60, 1);
        expect(fit.target).toEqual([5, 5, 5]);
        const radius = Math.hypot(10, 10, 10) / 2;
        expect(fit.distance).toBeCloseTo(radius / Math.sin(Math.PI / 6), 9);
    });

    it("gives a region with no extent a unit distance", () => {
        expect(fitToBounds({ min: [1, 1, 1], max: [1, 1, 1] }, 60).distance).toBe(1);
    });

    it("frames a box around its centre and keeps a floor on the distance", () => {
        const tiny = fitToBox(
            box({ center: [100, 100, 100], size: [0.01, 0.01, 0.01] }),
            [0, 0, 0],
            60
        );
        expect(tiny.target[0]).toBeCloseTo(100, 6);
        expect(tiny.distance).toBe(1);
        const large = fitToBox(box({ size: [10, 10, 10] }), [0, 0, 0], 60);
        expect(large.distance).toBeGreaterThan(10);
    });
});

describe("classColorHex", () => {
    it("gives one label one colour, always", () => {
        expect(classColorHex("chair")).toBe(classColorHex("chair"));
        expect(classColorHex("chair")).toMatch(/^#[0-9a-f]{6}$/);
    });

    it("tells most classes of the ScanNet list apart", () => {
        const labels = ["chair", "table", "sofa", "bed", "door", "window", "bin", "desk"];
        expect(new Set(labels.map(classColorHex)).size).toBeGreaterThan(4);
    });
});

describe("capBoxes", () => {
    const many = (n: number): LabelBox[] =>
        Array.from({ length: n }, (_, i) => box({ id: `b${i}`, confidence: 1 - i / n }));

    it("keeps a list at or under the cap whole", () => {
        expect(capBoxes(many(MAX_DRAWN_BOXES)).hidden).toBe(0);
        expect(capBoxes([]).shown).toEqual([]);
    });

    it("keeps the first boxes of a confidence-ordered list and counts the rest", () => {
        const result = capBoxes(many(MAX_DRAWN_BOXES + 5));
        expect(result.shown).toHaveLength(MAX_DRAWN_BOXES);
        expect(result.shown[0].id).toBe("b0");
        expect(result.hidden).toBe(5);
        expect(MAX_DRAWN_BOXES).toBe(2000);
    });
});
