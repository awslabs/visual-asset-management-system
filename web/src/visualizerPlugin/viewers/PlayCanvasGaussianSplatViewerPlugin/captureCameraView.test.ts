/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    CaptureCameraView,
    fileExtension,
    initialViewFromSidecar,
    NEAR_PLANE_RANGE,
    OrbitView,
    orbitFor,
} from "./captureCameraView";
import type { Vec3 } from "./splatOrientation";

// The map the Splat Toolbox export applies to .ply and .sog outputs: (x, y, z) -> (-x, -z, -y).
const PLY_MAP = [
    [-1, 0, 0],
    [0, 0, -1],
    [0, -1, 0],
];

const sidecar = (overrides: Record<string, unknown> = {}) => ({
    schema: "vams.splat.cameras",
    version: 1,
    frame: "model",
    up: [0, 0, 1],
    nearPlane: 0.01,
    files: { ".sog": { matrix: PLY_MAP }, ".ply": { matrix: PLY_MAP } },
    initialView: { camera: 1, target: [1, 2, 3] },
    cameras: [
        { image: "a.png", position: [0, 0, 0], forward: [1, 0, 0], up: [0, 0, 1] },
        { image: "b.png", position: [4, 5, 6], forward: [0, 1, 0], up: [0, 0, 1], fovY: 38.5 },
    ],
    ...overrides,
});

describe("fileExtension", () => {
    it("is the lower-case extension of the viewed file, which selects its map", () => {
        expect(fileExtension("/run-1/scene.sog")).toBe(".sog");
        expect(fileExtension("imports/a1/run-1/scene.PLY")).toBe(".ply");
        expect(fileExtension("/run-1/scene.viewer.sog")).toBe(".sog");
    });

    it("is empty for a key without an extension", () => {
        expect(fileExtension("/run.1/scene")).toBe("");
    });
});

describe("initialViewFromSidecar", () => {
    it("maps the initial camera into the stored coordinates of the viewed format", () => {
        const view = initialViewFromSidecar(sidecar(), ".sog") as CaptureCameraView;
        expect(view.position).toEqual([-4, -6, -5]);
        expect(view.target).toEqual([-1, -3, -2]);
        expect(view.fovY).toBe(38.5);
        expect(view.nearPlane).toBe(0.01);
    });

    it("has no view for a format the file does not map", () => {
        expect(initialViewFromSidecar(sidecar(), ".spz")).toBeNull();
    });

    it.each([
        ["another schema", { schema: "something.else" }],
        ["a later version", { version: 2 }],
        ["a camera index out of range", { initialView: { camera: 5, target: [1, 2, 3] } }],
        ["a target that is not three numbers", { initialView: { camera: 1, target: [1, 2] } }],
        ["a matrix with a non-numeric entry", { files: { ".sog": { matrix: [[1, 0, "x"]] } } }],
    ])("rejects %s", (_label, overrides) => {
        expect(initialViewFromSidecar(sidecar(overrides), ".sog")).toBeNull();
    });

    it("rejects a document that is not an object", () => {
        expect(initialViewFromSidecar(null, ".sog")).toBeNull();
        expect(initialViewFromSidecar("cameras", ".sog")).toBeNull();
    });

    it("drops a field of view outside (0, 180)", () => {
        const doc = sidecar();
        (doc.cameras[1] as any).fovY = 200;
        expect(initialViewFromSidecar(doc, ".sog")?.fovY).toBeUndefined();
    });

    it.each([
        // A value far past the trained one would clip away the scene the camera looks at.
        [100, NEAR_PLANE_RANGE.max],
        [0.5, NEAR_PLANE_RANGE.max],
        [1e-9, NEAR_PLANE_RANGE.min],
        [0.01, 0.01],
        [0.05, 0.05],
    ])("keeps a near plane of %p inside the accepted range (%p)", (nearPlane, expected) => {
        expect(initialViewFromSidecar(sidecar({ nearPlane }), ".sog")?.nearPlane).toBe(expected);
    });

    it.each([0, -1, "0.01", null])("drops a near plane of %p", (nearPlane) => {
        const view = initialViewFromSidecar(sidecar({ nearPlane }), ".sog") as CaptureCameraView;
        expect(view).not.toBeNull();
        expect(view.nearPlane).toBeUndefined();
    });
});

describe("orbitFor", () => {
    const placed = (target: Vec3, distance: number, yaw: number, pitch: number): Vec3 => [
        target[0] + distance * Math.sin(yaw) * Math.cos(pitch),
        target[1] + distance * Math.sin(pitch),
        target[2] + distance * Math.cos(yaw) * Math.cos(pitch),
    ];

    it.each([
        [[0.78, 0.17, -0.89] as Vec3, [-0.47, -0.15, -0.65] as Vec3],
        [[3, -2, 1] as Vec3, [0, 0, 0] as Vec3],
        [[-1, 4, -6] as Vec3, [2, 1, 0.5] as Vec3],
    ])("places the orbit camera back at %j looking at %j", (position, target) => {
        const orbit = orbitFor(position, target) as OrbitView;
        const back = placed(orbit.target, orbit.distance, orbit.yaw, orbit.pitch);
        back.forEach((value, axis) => expect(value).toBeCloseTo(position[axis], 6));
    });

    it("keeps the pitch inside the orbit controls' limit", () => {
        const orbit = orbitFor([0, 10, 0], [0, 0, 0]) as OrbitView;
        expect(orbit.pitch).toBeLessThan(Math.PI / 2);
    });

    it("has no orbit when the camera sits on its target", () => {
        expect(orbitFor([1, 1, 1], [1, 1, 1])).toBeNull();
    });
});
