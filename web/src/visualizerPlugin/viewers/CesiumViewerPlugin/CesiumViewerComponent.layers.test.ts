/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Cesium viewer's overlays take their stacking from the shared viewer layer scale and keep the
 * left edge to the scene panel (#1159): the controls hint and the measurement text sit at the
 * bottom right. The live layout check is the Playwright case in viewers.spec.ts; jsdom does no
 * layout, so this pins the source rules.
 */

import { readFileSync } from "fs";
import { join } from "path";

const source = readFileSync(join(__dirname, "CesiumViewerComponent.tsx"), "utf8");

describe("Cesium viewer overlays", () => {
    it("uses the shared layer scale, not raw z-index numbers", () => {
        expect(source).not.toMatch(/zIndex:\s*\d+/);
        expect(source).toContain("VIEWER_LAYER.panel");
        expect(source).toContain("VIEWER_LAYER.info");
    });

    it("places the controls hint and the measurement text on the right, clear of the panel", () => {
        const hint = source.slice(source.indexOf("{/* Tileset info panel */}"));
        expect(hint.slice(0, 400)).toContain('right: "10px"');
        const measurement = source.slice(source.indexOf("{/* Measurement Instructions */}"));
        expect(measurement.slice(0, 400)).toContain('right: "10px"');
        expect(measurement.slice(0, 400)).not.toContain('left: "10px"');
    });
});
