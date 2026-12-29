/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    DEFAULT_CLOUD_VIEW,
    describeCloud,
    heightColour,
    MAX_ZOOM,
    MIN_ZOOM,
    moveView,
    projectCloud,
} from "./cloudProjection";
import { LAS_COLOUR_BASE64, LAS_PLAIN_BASE64 } from "./lasFixtures.testdata";
import { readLas, type LasPoints } from "./lasReader";

const load = (base64: string): LasPoints => {
    const b = Buffer.from(base64, "base64");
    return readLas(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength));
};

describe("cloud projection", () => {
    it("keeps every point of a real cloud inside the canvas at zoom 1", () => {
        const cloud = load(LAS_PLAIN_BASE64);
        const projected = projectCloud(cloud, DEFAULT_CLOUD_VIEW, 480, 320);
        expect(projected.count).toBe(4);
        for (let i = 0; i < projected.count; i++) {
            expect(projected.data[i * 3]).toBeGreaterThanOrEqual(0);
            expect(projected.data[i * 3]).toBeLessThan(480);
            expect(projected.data[i * 3 + 1]).toBeLessThan(320);
            expect(projected.data[i * 3 + 2]).toBeGreaterThanOrEqual(0);
            expect(projected.data[i * 3 + 2]).toBeLessThanOrEqual(1);
        }
    });

    it("drops points that a zoom pushes off the canvas and handles empty input", () => {
        const cloud = load(LAS_COLOUR_BASE64);
        const zoomed = projectCloud(cloud, { ...DEFAULT_CLOUD_VIEW, zoom: MAX_ZOOM }, 480, 320);
        expect(zoomed.count).toBeLessThan(cloud.count);
        expect(projectCloud(cloud, DEFAULT_CLOUD_VIEW, 0, 0).count).toBe(0);
        const empty: LasPoints = { ...cloud, count: 0, xyz: new Float32Array(0) };
        expect(projectCloud(empty, DEFAULT_CLOUD_VIEW, 480, 320).count).toBe(0);
    });

    it("keeps a flat cloud's height share at one half instead of dividing by zero", () => {
        const flat: LasPoints = {
            xyz: new Float32Array([0, 0, 3, 1, 1, 3]),
            count: 2,
            total: 2,
            min: [0, 0, 3],
            max: [1, 1, 3],
        };
        const projected = projectCloud(flat, DEFAULT_CLOUD_VIEW, 100, 100);
        expect(projected.data[2]).toBe(0.5);
    });

    it("moves the view within its limits", () => {
        const wrapped = moveView(DEFAULT_CLOUD_VIEW, { yaw: 7 });
        expect(Math.abs(wrapped.yaw)).toBeLessThan(2 * Math.PI);
        expect(moveView(DEFAULT_CLOUD_VIEW, { pitch: -10 }).pitch).toBe(0);
        expect(moveView(DEFAULT_CLOUD_VIEW, { pitch: 10 }).pitch).toBeCloseTo(Math.PI / 2);
        expect(moveView(DEFAULT_CLOUD_VIEW, { zoomFactor: 1e6 }).zoom).toBe(MAX_ZOOM);
        expect(moveView(DEFAULT_CLOUD_VIEW, { zoomFactor: 1e-6 }).zoom).toBe(MIN_ZOOM);
    });

    it("describes the cloud in words and colours heights", () => {
        const cloud = load(LAS_PLAIN_BASE64);
        expect(describeCloud(cloud, cloud.count)).toMatch(/^4 points\. X from -7\.50 to 10\.00/);
        expect(describeCloud({ ...cloud, total: 9 }, 4)).toContain("9 points, 4 drawn");
        expect(heightColour(0)).toBe("hsl(240, 80%, 55%)");
        expect(heightColour(5)).toBe("hsl(0, 80%, 55%)");
    });
});
