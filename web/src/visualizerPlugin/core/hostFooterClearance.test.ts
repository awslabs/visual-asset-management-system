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
import { HOST_FOOTER_TOP_PX, aboveHostFooter } from "./viewerLayers";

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

/** A style block that sets `bottom` to a literal pixel string and `right` on the next line. */
const LITERAL_BOTTOM_RIGHT = /bottom:[^\n]*"\d+px"[^\n]*\r?\n\s*right:/;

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

    it("finds the viewer sources", () => {
        expect(viewerSources.length).toBeGreaterThan(10);
    });

    it("no viewer anchors a right-side box at a literal bottom offset", () => {
        const offenders = viewerSources
            .filter((f) => LITERAL_BOTTOM_RIGHT.test(fs.readFileSync(f, "utf8")))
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
