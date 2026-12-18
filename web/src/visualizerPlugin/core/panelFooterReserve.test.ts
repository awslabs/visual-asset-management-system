/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #1163: on a narrow viewer container the open scene panel must end above the host's wide and
 * fullscreen buttons. jsdom does no layout, so this checks the three places that make it work:
 * the host stylesheet sets the reserve, every panel's bottom offset uses it, and the reserve
 * clears the footer's top edge.
 */
import fs from "fs";
import path from "path";
import { PANEL_BOTTOM } from "./viewerLayers";

const SRC = path.resolve(__dirname, "../..");
const scss = fs.readFileSync(path.join(SRC, "styles", "index.scss"), "utf8");
const viewersDir = path.join(SRC, "visualizerPlugin", "viewers");

const panelFiles = fs
    .readdirSync(viewersDir)
    .filter((d) => fs.statSync(path.join(viewersDir, d)).isDirectory())
    .flatMap((d) =>
        fs.readdirSync(path.join(viewersDir, d)).map((f) => path.join(viewersDir, d, f))
    )
    .filter((f) => /(Panel|CesiumViewerComponent)\.tsx$/.test(f));

describe("viewer panels clear the host footer on a narrow container (#1163)", () => {
    it("finds the eight scene panels (seven panel files and the Cesium viewer)", () => {
        expect(panelFiles.length).toBe(8);
    });

    it.each(panelFiles.map((f) => [path.basename(f), f]))("%s uses PANEL_BOTTOM", (_n, file) => {
        const src = fs.readFileSync(file, "utf8");
        expect(src).toContain("bottom: PANEL_BOTTOM");
        expect(src).not.toContain('bottom: "20px"');
    });

    it("no viewer file anchors a fixed panel at a literal 20px bottom", () => {
        const offenders = fs
            .readdirSync(viewersDir)
            .filter((d) => fs.statSync(path.join(viewersDir, d)).isDirectory())
            .flatMap((d) =>
                fs.readdirSync(path.join(viewersDir, d)).map((f) => path.join(viewersDir, d, f))
            )
            .filter((f) => /\.tsx$/.test(f) && !/\.test\./.test(f))
            .filter((f) => {
                const src = fs.readFileSync(f, "utf8");
                return src.includes('position: "fixed"') && src.includes('bottom: "20px"');
            });
        expect(offenders).toEqual([]);
    });

    it("PANEL_BOTTOM keeps 20px and adds the reserve variable defaulting to 0", () => {
        expect(PANEL_BOTTOM).toBe("calc(20px + var(--vams-viewer-footer-reserve, 0px))");
    });

    it("the host sets the reserve on narrow containers, above the footer's top edge", () => {
        const m =
            /@container \(max-width: (\d+)px\)\s*\{\s*\.visualizer-container-canvases\s*\{\s*--vams-viewer-footer-reserve:\s*(\d+)px/.exec(
                scss
            );
        expect(m).not.toBeNull();
        // footer: bottom 15 + padding 5+5 + height 34 = 59px top edge; panel bottom = 20 + reserve
        expect(20 + Number(m![2])).toBeGreaterThan(59);
        // the panel (left 10 + max 320) reaches the footer's column below ~420px
        expect(Number(m![1]) + 1).toBeGreaterThanOrEqual(440);
        expect(scss).toMatch(/\.visualizer-container\s*\{\s*container-type:\s*inline-size/);
    });
});
