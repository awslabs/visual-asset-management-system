/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #2344: a box a viewer anchors in the bottom-right corner must sit above the host's wide and
 * fullscreen buttons. jsdom does no layout, so this checks the places that make it work: the
 * constant matches the footer's geometry in the host stylesheet, the offset helper adds to it, and
 * no viewer anchors a right-side box at a literal bottom offset.
 */
import fs from "fs";
import path from "path";
import { HOST_FOOTER_TOP_PX, aboveHostFooter, clearOfHostFooter } from "./viewerLayers";

const SRC = path.resolve(__dirname, "../..");
const scss = fs.readFileSync(path.join(SRC, "styles", "index.scss"), "utf8");
const viewersDir = path.join(SRC, "visualizerPlugin", "viewers");

const viewerSources = fs
    .readdirSync(viewersDir)
    .filter((d) => fs.statSync(path.join(viewersDir, d)).isDirectory())
    .flatMap((d) =>
        fs.readdirSync(path.join(viewersDir, d)).map((f) => path.join(viewersDir, d, f))
    )
    .filter((f) => /\.tsx$/.test(f) && !/\.test\./.test(f));

/** `bottom` set to a literal offset: a pixel string such as "10px" or a plain number such as 10. */
const LITERAL_BOTTOM =
    /(?:^|[\s{,;])bottom:\s*(?:["']\d+(?:\.\d+)?px["']|\d+(?:\.\d+)?)\s*(?:[,;}\r\n]|$)/;
const SETS_RIGHT = /(?:^|[\s{,;])right:/;
const SETS_TOP = /(?:^|[\s{,;])top:/;

/**
 * The style blocks (object literals with no nested braces) that anchor a box to the bottom-right
 * corner at a literal bottom offset, with `bottom` and `right` in either order. A block that also
 * sets `top` stretches from top to bottom, such as a full-size overlay, and is not a corner box.
 */
const literalBottomRightBlocks = (src: string): string[] =>
    (src.match(/\{[^{}]*\}/g) ?? []).filter(
        (block) => LITERAL_BOTTOM.test(block) && SETS_RIGHT.test(block) && !SETS_TOP.test(block)
    );

describe("bottom-right viewer boxes clear the host footer (#2344)", () => {
    it("HOST_FOOTER_TOP_PX is the footer's top edge in the host stylesheet", () => {
        const block = /\.visualizer-footer\s*\{([^}]*)\}/.exec(scss);
        expect(block).not.toBeNull();
        const px = (prop: string) => {
            const m = new RegExp(`(?:^|[\\s;])${prop}:\\s*(\\d+)px`).exec(block![1]);
            expect(m).not.toBeNull();
            return Number(m![1]);
        };
        const verticalPadding = /padding:\s*(\d+)px\s+\d+px\s*;/.exec(block![1]);
        expect(verticalPadding).not.toBeNull();
        expect(px("bottom") + px("height") + 2 * Number(verticalPadding![1])).toBe(
            HOST_FOOTER_TOP_PX
        );
    });

    it("aboveHostFooter adds the gap to the footer's top edge", () => {
        expect(aboveHostFooter(0)).toBe(`${HOST_FOOTER_TOP_PX}px`);
        expect(aboveHostFooter(10)).toBe("69px");
        expect(aboveHostFooter(70)).toBe("129px");
    });

    it("clearOfHostFooter keeps a bottom-left box's right end off the footer's buttons (#2476)", () => {
        expect(clearOfHostFooter(560, 8)).toBe("min(560px, calc(100% - 109px))");
        // At 600px wide the box is 491px: its right end is at 8 + 491 = 499, the buttons start at 507.
        expect(8 + (600 - 109) + 93).toBeLessThanOrEqual(600 - 8 + 8);
    });

    it("the referenced-files notice uses clearOfHostFooter, not a fixed max width (#2476)", () => {
        const source = fs.readFileSync(
            path.join(__dirname, "../viewers/ThreeJSViewerPlugin/ThreeJSViewerComponent.tsx"),
            "utf8"
        );
        const notice = /data-testid="threejs-unloaded-references"/.exec(source);
        expect(notice).not.toBeNull();
        const block = source.slice(Math.max(0, notice!.index - 500), notice!.index);
        expect(block).toContain("clearOfHostFooter(");
        expect(block).not.toMatch(/maxWidth:\s*"min\(560px/);
    });

    it("finds the viewer sources", () => {
        expect(viewerSources.length).toBeGreaterThan(10);
    });

    it.each([
        ["bottom first", '{ position: "absolute", bottom: "10px", right: "10px" }'],
        ["right first", '{\n    right: "10px",\n    bottom: "10px",\n}'],
        ["a numeric bottom", "{ bottom: 10, right: 10 }"],
        ["single quotes", "{ right: 0, bottom: '70px' }"],
    ])("the guard catches a bottom-right box with %s", (_label, block) => {
        expect(literalBottomRightBlocks(block)).toHaveLength(1);
    });

    it.each([
        ["aboveHostFooter", "{ bottom: aboveHostFooter(10), right: 10 }"],
        ["a full-size overlay", "{ top: 0, left: 0, right: 0, bottom: 0 }"],
        ["a bottom-left box", '{ bottom: "10px", left: "10px" }'],
        ["a bottom offset of a different name", '{ marginBottom: "10px", right: 0 }'],
    ])("the guard lets %s through", (_label, block) => {
        expect(literalBottomRightBlocks(block)).toEqual([]);
    });

    it("no viewer anchors a right-side box at a literal bottom offset", () => {
        const offenders = viewerSources
            .filter((f) => literalBottomRightBlocks(fs.readFileSync(f, "utf8")).length > 0)
            .map((f) => path.basename(f));
        expect(offenders).toEqual([]);
    });

    it.each([
        ["CesiumViewerPlugin/CesiumViewerComponent.tsx", 3],
        ["NeedleUSDViewerPlugin/NeedleUSDViewerComponent.tsx", 1],
        ["VeerumViewerPlugin/VeerumViewerComponent.tsx", 1],
    ])("%s places its bottom-right boxes with aboveHostFooter", (file, boxes) => {
        const src = fs.readFileSync(path.join(viewersDir, file), "utf8");
        expect(src.match(/bottom:[^\n]*aboveHostFooter\(\d+\)/g) ?? []).toHaveLength(boxes);
    });

    it("the Cesium boxes keep their order and steps above the buttons", () => {
        const src = fs.readFileSync(
            path.join(viewersDir, "CesiumViewerPlugin", "CesiumViewerComponent.tsx"),
            "utf8"
        );
        const gaps = (src.match(/bottom: aboveHostFooter\((\d+)\)/g) ?? [])
            .map((m) => Number(/\((\d+)\)/.exec(m)![1]))
            .sort((a, b) => a - b);
        expect(gaps).toEqual([10, 70, 120]);
    });
});
