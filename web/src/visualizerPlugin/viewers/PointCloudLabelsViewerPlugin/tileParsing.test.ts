/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { parseTileIndex } from "./labelsContract";
import { makeIndex, makeTileBytes } from "./labelsFixtures.testdata";
import {
    MAX_PLANNED_TILES,
    POINT_BUDGET,
    TileFormatError,
    parseTile,
    planTiles,
    plannedLoad,
    tilePointLimit,
} from "./tileParsing";

describe("parseTile", () => {
    it("reads stride 3 (xyz)", () => {
        const tile = parseTile(
            makeTileBytes("xyz", [
                [1, 2, 3],
                [4, 5, 6],
            ]),
            "xyz"
        );
        expect(tile.count).toBe(2);
        expect(Array.from(tile.positions)).toEqual([1, 2, 3, 4, 5, 6]);
        expect(tile.colors).toBeNull();
        expect(tile.intensity).toBeNull();
    });

    it("reads stride 6 (xyzrgb)", () => {
        const tile = parseTile(makeTileBytes("xyzrgb", [[1, 2, 3, 0.25, 0.5, 1]]), "xyzrgb");
        expect(Array.from(tile.positions)).toEqual([1, 2, 3]);
        expect(Array.from(tile.colors as Float32Array)).toEqual([0.25, 0.5, 1]);
        expect(tile.intensity).toBeNull();
    });

    it("reads stride 7 (xyzrgbi)", () => {
        const tile = parseTile(
            makeTileBytes("xyzrgbi", [
                [1, 2, 3, 0, 0.5, 1, 0.75],
                [4, 5, 6, 1, 0, 0, 0.125],
            ]),
            "xyzrgbi"
        );
        expect(Array.from(tile.intensity as Float32Array)).toEqual([0.75, 0.125]);
        expect(Array.from(tile.colors as Float32Array)).toEqual([0, 0.5, 1, 1, 0, 0]);
    });

    it("reads little-endian values whatever the host is", () => {
        const buffer = new ArrayBuffer(12);
        new DataView(buffer).setFloat32(0, 1.5, true);
        new DataView(buffer).setFloat32(4, -2.5, true);
        new DataView(buffer).setFloat32(8, 8, true);
        expect(Array.from(parseTile(buffer, "xyz").positions)).toEqual([1.5, -2.5, 8]);
    });

    it("keeps UTM-size coordinates exact once the origin is subtracted", () => {
        // World 500123.456 minus the whole-metre origin 500000 is 123.456, which float32 holds to
        // about 1e-5. The same world value as a float32 would be off by about 0.03.
        const world = 500123.456;
        const local = world - 500000;
        const tile = parseTile(makeTileBytes("xyz", [[local, 0, 0]]), "xyz");
        expect(Math.abs(tile.positions[0] + 500000 - world)).toBeLessThan(1e-4);
        expect(Math.abs(Math.fround(world) - world)).toBeGreaterThan(1e-2);
    });

    it("refuses bytes that are not a whole number of points", () => {
        expect(() => parseTile(new ArrayBuffer(13), "xyz")).toThrow(TileFormatError);
        expect(() => parseTile(new ArrayBuffer(12), "xyzrgb")).toThrow(TileFormatError);
    });

    it("refuses a count that differs from the index", () => {
        expect(() => parseTile(makeTileBytes("xyz", [[1, 2, 3]]), "xyz", 2)).toThrow(
            TileFormatError
        );
    });

    it("reads an empty tile", () => {
        expect(parseTile(new ArrayBuffer(0), "xyz").count).toBe(0);
    });
});

describe("planTiles", () => {
    const indexWith = (counts: number[]) =>
        parseTileIndex(
            makeIndex({
                tiles: counts.map((pointCount, position) => ({
                    tileId: `t${position}`,
                    level: position === 0 ? 0 : 1,
                    file: `t${position}.bin`,
                    pointCount,
                    boundsMin: [0, 0, 0],
                    boundsMax: [1, 1, 1],
                })),
            })
        );

    it("plans the overview first and then the detail tiles in index order", () => {
        const plan = planTiles(indexWith([100, 50, 60]));
        expect(plan.map((entry) => entry.tile.file)).toEqual(["t0.bin", "t1.bin", "t2.bin"]);
        expect(plan.every((entry) => entry.withinBudget)).toBe(true);
    });

    it("leaves out a detail tile that would pass the budget and keeps a smaller later one", () => {
        const plan = planTiles(indexWith([100, 80, 80, 10]), 200);
        expect(plan.map((entry) => entry.withinBudget)).toEqual([true, true, false, true]);
        expect(plannedLoad(plan)).toEqual({
            tiles: expect.any(Array),
            points: 190,
        });
    });

    it("refuses an overview that alone passes the budget, and still plans a detail tile that fits", () => {
        const plan = planTiles(indexWith([300, 10]), 200);
        expect(plan[0]).toMatchObject({ withinBudget: false, overLimit: false });
        expect(plan[1].withinBudget).toBe(true);
    });

    it("refuses a tile whose count is over the limit for its level before it is read", () => {
        const plan = planTiles(indexWith([1_000_001, 500_001, 500_000]));
        expect(plan.map((entry) => entry.overLimit)).toEqual([true, true, false]);
        expect(plan.map((entry) => entry.withinBudget)).toEqual([false, false, true]);
        expect(tilePointLimit({ level: 0 })).toBe(1_000_000);
        expect(tilePointLimit({ level: 1 })).toBe(500_000);
    });

    it("keeps a refused tile's points out of the budget", () => {
        const plan = planTiles(indexWith([1_000_000, 500_001, 500_000]), 1_500_000);
        expect(plan.map((entry) => entry.withinBudget)).toEqual([true, false, true]);
    });

    it("plans nothing for an index with no tiles", () => {
        expect(planTiles(indexWith([]))).toEqual([]);
    });

    it("states the budget the viewer holds", () => {
        expect(POINT_BUDGET).toBe(5_000_000);
    });
});

describe("planTiles request bound", () => {
    it("plans no more than MAX_PLANNED_TILES tiles to load and counts the rest as skipped", () => {
        const tiles = Array.from({ length: MAX_PLANNED_TILES + 30 }, (_, position) => ({
            tileId: `t${position}`,
            level: position === 0 ? 0 : 1,
            file: `t${position}.bin`,
            pointCount: 1,
            boundsMin: [0, 0, 0],
            boundsMax: [1, 1, 1],
        }));
        const plan = planTiles(parseTileIndex(makeIndex({ tiles })));
        expect(plan.filter((entry) => entry.withinBudget)).toHaveLength(MAX_PLANNED_TILES);
        expect(plannedLoad(plan).tiles).toHaveLength(MAX_PLANNED_TILES);
        // The overview is first, so it is always among the tiles that load.
        expect(plan[0].withinBudget).toBe(true);
        expect(plan.filter((entry) => !entry.withinBudget && !entry.overLimit)).toHaveLength(30);
    });
});

describe("parseTile paths and non-finite values", () => {
    const rows = [
        [1.5, -2.5, 3, 0.25, 0.5, 1, 0.75],
        [4, 5, 6, 1, 0, 0.125, 0.5],
    ];

    it("gives the same result on the little-endian and the big-endian path", () => {
        const bytes = makeTileBytes("xyzrgbi", rows);
        const little = parseTile(bytes, "xyzrgbi", 2, true);
        const big = parseTile(bytes, "xyzrgbi", 2, false);
        expect(Array.from(big.positions)).toEqual(Array.from(little.positions));
        expect(Array.from(big.colors as Float32Array)).toEqual(
            Array.from(little.colors as Float32Array)
        );
        expect(Array.from(big.intensity as Float32Array)).toEqual(
            Array.from(little.intensity as Float32Array)
        );
        expect(Array.from(little.positions)).toEqual([1.5, -2.5, 3, 4, 5, 6]);
    });

    it("copies a view whose offset is not a multiple of 4", () => {
        const bytes = new Uint8Array(makeTileBytes("xyzrgbi", rows));
        const shifted = new Uint8Array(bytes.length + 1);
        shifted.set(bytes, 1);
        const view = shifted.subarray(1);
        expect(view.byteOffset % 4).toBe(1);
        const tile = parseTile(view, "xyzrgbi", 2, true);
        expect(Array.from(tile.positions)).toEqual([1.5, -2.5, 3, 4, 5, 6]);
        expect(Array.from(tile.intensity as Float32Array)).toEqual([0.75, 0.5]);
    });

    it("drops a point with a non-finite coordinate and counts it", () => {
        const tile = parseTile(
            makeTileBytes("xyz", [
                [1, 2, 3],
                [NaN, 2, 3],
                [4, Infinity, 6],
                [7, 8, 9],
            ]),
            "xyz",
            4
        );
        expect(tile.count).toBe(2);
        expect(tile.dropped).toBe(2);
        expect(Array.from(tile.positions)).toEqual([1, 2, 3, 7, 8, 9]);
    });

    it("reads a non-finite colour or intensity as 0 and keeps the point", () => {
        const tile = parseTile(
            makeTileBytes("xyzrgbi", [[1, 2, 3, NaN, 0.5, Infinity, NaN]]),
            "xyzrgbi"
        );
        expect(tile.count).toBe(1);
        expect(Array.from(tile.colors as Float32Array)).toEqual([0, 0.5, 0]);
        expect(Array.from(tile.intensity as Float32Array)).toEqual([0]);
    });

    it("drops the same points on the big-endian path", () => {
        const bytes = makeTileBytes("xyz", [
            [NaN, 0, 0],
            [1, 1, 1],
        ]);
        expect(parseTile(bytes, "xyz", 2, false).count).toBe(1);
    });
});
