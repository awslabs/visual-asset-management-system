/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    availableColorModes,
    colorsAllZero,
    colorsForMode,
    defaultColorMode,
    heightRamp,
    intensityAllZero,
    startColorMode,
    usableColorModes,
} from "./pointColors";
import { parseTile } from "./tileParsing";
import { makeTileBytes } from "./labelsFixtures.testdata";

describe("colour modes", () => {
    it("offers what the layout stores, and height always", () => {
        expect(availableColorModes("xyz")).toEqual(["height"]);
        expect(availableColorModes("xyzrgb")).toEqual(["rgb", "height"]);
        expect(availableColorModes("xyzrgbi")).toEqual(["rgb", "intensity", "height"]);
        expect(defaultColorMode("xyz")).toBe("height");
        expect(defaultColorMode("xyzrgbi")).toBe("rgb");
    });

    const tile = parseTile(
        makeTileBytes("xyzrgbi", [
            [0, 0, 0, 1, 0, 0, 0.25],
            [0, 0, 10, 0, 1, 0, 1.5],
        ]),
        "xyzrgbi"
    );

    it("returns the tile's own colours in colour mode", () => {
        expect(colorsForMode(tile, "rgb", 0, 10)).toBe(tile.colors);
    });

    it("greys by intensity and clamps it", () => {
        expect(Array.from(colorsForMode(tile, "intensity", 0, 10))).toEqual([
            0.25, 0.25, 0.25, 1, 1, 1,
        ]);
    });

    it("ramps by height over the cloud's range, the same for every tile", () => {
        const colors = colorsForMode(tile, "height", 0, 10);
        expect(Array.from(colors.slice(0, 3))).toEqual(heightRamp(0).map(Math.fround));
        expect(Array.from(colors.slice(3, 6))).toEqual(heightRamp(1).map(Math.fround));
        expect(colors[0]).not.toBe(colors[3]);
    });

    it("falls back to height for a mode the tile cannot supply", () => {
        const plain = parseTile(makeTileBytes("xyz", [[0, 0, 5]]), "xyz");
        const expected = heightRamp(0.5);
        expect(Array.from(colorsForMode(plain, "rgb", 0, 10))).toEqual(
            expected.map((value) => Math.fround(value))
        );
        expect(Array.from(colorsForMode(plain, "intensity", 0, 10))).toEqual(
            expected.map((value) => Math.fround(value))
        );
    });

    it("uses the middle of the ramp for a flat cloud", () => {
        const flat = parseTile(makeTileBytes("xyz", [[0, 0, 5]]), "xyz");
        expect(Array.from(colorsForMode(flat, "height", 5, 5))).toEqual(
            heightRamp(0.5).map((value) => Math.fround(value))
        );
    });

    it("clamps the ramp and survives a NaN", () => {
        expect(heightRamp(-3)).toEqual(heightRamp(0));
        expect(heightRamp(7)).toEqual(heightRamp(1));
        expect(heightRamp(NaN)).toEqual(heightRamp(0));
    });
});

describe("starting colour mode", () => {
    const black = parseTile(makeTileBytes("xyzrgbi", [[0, 0, 0, 0, 0, 0, 0.5]]), "xyzrgbi");
    const lit = parseTile(makeTileBytes("xyzrgbi", [[0, 0, 0, 0, 0.1, 0, 0.5]]), "xyzrgbi");

    it("sees colour that is 0 throughout", () => {
        expect(colorsAllZero(black)).toBe(true);
        expect(colorsAllZero(lit)).toBe(false);
        expect(colorsAllZero({ colors: null })).toBe(false);
    });

    it("starts in colour unless the first tile's colour is all 0", () => {
        expect(startColorMode("xyzrgbi", lit)).toBe("rgb");
        expect(startColorMode("xyzrgbi")).toBe("rgb");
    });

    it("starts in intensity when the set has it, else height, and leaves colour selectable", () => {
        expect(startColorMode("xyzrgbi", black)).toBe("intensity");
        const blackRgb = parseTile(makeTileBytes("xyzrgb", [[0, 0, 0, 0, 0, 0]]), "xyzrgb");
        expect(startColorMode("xyzrgb", blackRgb)).toBe("height");
        expect(availableColorModes("xyzrgb")).toContain("rgb");
    });

    it("does not offer intensity that is 0 throughout", () => {
        const flat = parseTile(makeTileBytes("xyzrgbi", [[0, 0, 0, 0.2, 0.1, 0, 0]]), "xyzrgbi");
        expect(intensityAllZero(flat)).toBe(true);
        expect(intensityAllZero(lit)).toBe(false);
        expect(intensityAllZero({ intensity: null })).toBe(false);
        expect(usableColorModes("xyzrgbi", flat)).toEqual(["rgb", "height"]);
        expect(usableColorModes("xyzrgbi", lit)).toEqual(["rgb", "intensity", "height"]);
        expect(usableColorModes("xyzrgbi")).toEqual(["rgb", "intensity", "height"]);
    });

    it("starts in height when both colour and intensity are 0 throughout", () => {
        const dark = parseTile(makeTileBytes("xyzrgbi", [[0, 0, 0, 0, 0, 0, 0]]), "xyzrgbi");
        expect(startColorMode("xyzrgbi", dark)).toBe("height");
    });
});
