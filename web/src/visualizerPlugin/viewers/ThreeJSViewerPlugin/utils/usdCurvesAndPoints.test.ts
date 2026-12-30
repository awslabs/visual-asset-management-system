/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The web test environment has no three.js, so the three.js objects are a stub that records what
 * was built. The segment math is asserted on its own numbers; the composer hook against a stand-in
 * with the one method it wraps, `applyTransform(obj, fields, attrs)`. The real three.js composer is
 * exercised in `usdCurvesAndPoints.realThree.test.ts`.
 */

import {
    basisCurvesSegments,
    buildUsdCurvesOrPoints,
    installUsdCurvesAndPoints,
    MAX_SAMPLED_CURVE_VERTICES,
    pointsWidth,
    resetUsdCurvesAndPointsWarnings,
    SAMPLES_PER_CUBIC_SEGMENT,
} from "./usdCurvesAndPoints";

class StubObject3D {
    type = "Object3D";
    name = "";
    children: any[] = [];
    userData: Record<string, any> = {};
    add(child: any) {
        this.children.push(child);
    }
}

class StubAttribute {
    constructor(public array: number[], public itemSize: number) {}
}

class StubGeometry {
    attributes: Record<string, StubAttribute> = {};
    setAttribute(name: string, attribute: StubAttribute) {
        this.attributes[name] = attribute;
    }
}

class StubColor {
    rgb: number[] = [];
    space = "";
    setRGB(r: number, g: number, b: number, space: string) {
        this.rgb = [r, g, b];
        this.space = space;
    }
}

const THREE = {
    BufferGeometry: StubGeometry,
    Float32BufferAttribute: StubAttribute,
    Color: StubColor,
    LinearSRGBColorSpace: "srgb-linear",
    LineBasicMaterial: class {
        constructor(public options: any) {}
    },
    PointsMaterial: class {
        constructor(public options: any) {}
    },
    LineSegments: class extends StubObject3D {
        type = "LineSegments";
        constructor(public geometry: any, public material: any) {
            super();
        }
    },
    Points: class extends StubObject3D {
        type = "Points";
        constructor(public geometry: any, public material: any) {
            super();
        }
    },
};

/** Segment end points as [x, y, z] triples. */
function vertices(positions: number[]): number[][] {
    const out: number[][] = [];
    for (let i = 0; i < positions.length; i += 3) {
        out.push(positions.slice(i, i + 3).map((v) => Math.round(v * 1e6) / 1e6 + 0));
    }
    return out;
}

describe("basisCurvesSegments", () => {
    it("draws each linear curve as its polyline, one segment per pair of points", () => {
        const segments = basisCurvesSegments({
            type: "linear",
            curveVertexCounts: [3, 2],
            points: [0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 0, 1, 0, 1, 1],
        });
        expect(vertices(segments!.positions)).toEqual([
            [0, 0, 0],
            [1, 0, 0],
            [1, 0, 0],
            [1, 1, 0],
            [0, 0, 1],
            [0, 1, 1],
        ]);
        expect(segments!.colors).toBeUndefined();
    });

    it("closes a periodic linear curve and carries one colour per point", () => {
        const segments = basisCurvesSegments({
            type: "linear",
            wrap: "periodic",
            curveVertexCounts: [3],
            points: [0, 0, 0, 1, 0, 0, 1, 1, 0],
            "primvars:displayColor": [1, 0, 0, 0, 1, 0, 0, 0, 1],
        });
        expect(vertices(segments!.positions).slice(-2)).toEqual([
            [1, 1, 0],
            [0, 0, 0],
        ]);
        expect(vertices(segments!.colors!).slice(-2)).toEqual([
            [0, 0, 1],
            [1, 0, 0],
        ]);
    });

    it("evaluates a cubic curve with the default bezier basis through its end points", () => {
        // USD's defaults: type cubic, basis bezier, wrap nonperiodic. Seven points are two segments.
        const segments = basisCurvesSegments({
            curveVertexCounts: [7],
            points: [0, 0, 0, 1, 1, 0, 2, 1, 0, 3, 0, 0, 4, -1, 0, 5, -1, 0, 6, 0, 0],
        });
        const v = vertices(segments!.positions);
        expect(v).toHaveLength(2 * SAMPLES_PER_CUBIC_SEGMENT * 2);
        expect(v[0]).toEqual([0, 0, 0]);
        expect(v[SAMPLES_PER_CUBIC_SEGMENT * 2 - 1]).toEqual([3, 0, 0]);
        expect(v[v.length - 1]).toEqual([6, 0, 0]);
        // The middle of the first segment: 0.125*P0 + 0.375*P1 + 0.375*P2 + 0.125*P3.
        expect(v[SAMPLES_PER_CUBIC_SEGMENT - 1]).toEqual([1.5, 0.75, 0]);
    });

    it("starts a pinned bspline at its first point and ends it at its last", () => {
        const segments = basisCurvesSegments({
            basis: "bspline",
            wrap: "pinned",
            curveVertexCounts: [4],
            points: [0, 0, 0, 1, 1, 0, 2, 1, 0, 3, 0, 0],
        });
        const v = vertices(segments!.positions);
        // Two phantom points make six controls, so three segments.
        expect(v).toHaveLength(3 * SAMPLES_PER_CUBIC_SEGMENT * 2);
        expect(v[0]).toEqual([0, 0, 0]);
        expect(v[v.length - 1]).toEqual([3, 0, 0]);
    });

    it("draws a nonperiodic catmullRom curve between its second and next-to-last points", () => {
        const segments = basisCurvesSegments({
            basis: "catmullRom",
            curveVertexCounts: [5],
            points: [0, 0, 0, 1, 1, 0, 2, 0, 0, 3, 1, 0, 4, 0, 0],
        });
        const v = vertices(segments!.positions);
        expect(v[0]).toEqual([1, 1, 0]);
        expect(v[v.length - 1]).toEqual([3, 1, 0]);
    });

    it("draws a periodic bezier curve back to its first point", () => {
        const segments = basisCurvesSegments({
            wrap: "periodic",
            curveVertexCounts: [6],
            points: [0, 0, 0, 1, 1, 0, 2, 1, 0, 3, 0, 0, 2, -1, 0, 1, -1, 0],
        });
        const v = vertices(segments!.positions);
        expect(v).toHaveLength(2 * SAMPLES_PER_CUBIC_SEGMENT * 2);
        expect(v[v.length - 1]).toEqual([0, 0, 0]);
    });

    it("draws a cubic curve with too few points, and an unknown basis, as the control polygon", () => {
        expect(
            vertices(
                basisCurvesSegments({ curveVertexCounts: [2], points: [0, 0, 0, 1, 0, 0] })!
                    .positions
            )
        ).toEqual([
            [0, 0, 0],
            [1, 0, 0],
        ]);
        expect(
            basisCurvesSegments({
                basis: "hermite",
                curveVertexCounts: [4],
                points: new Array(12).fill(0),
            })!.positions
        ).toHaveLength(3 * 6);
    });

    it("stops at the first curve count that runs past the points", () => {
        const segments = basisCurvesSegments({
            type: "linear",
            curveVertexCounts: [2, 99],
            points: [0, 0, 0, 1, 0, 0, 5, 5, 5],
        });
        expect(vertices(segments!.positions)).toEqual([
            [0, 0, 0],
            [1, 0, 0],
        ]);
    });

    it("bounds the samples of a cubic prim with very many segments", () => {
        const count = 4 + 3 * 200_000; // 200,001 bezier segments
        const segments = basisCurvesSegments({
            curveVertexCounts: [count],
            points: new Float32Array(count * 3),
        });
        expect(segments!.positions.length / 3).toBeLessThanOrEqual(MAX_SAMPLED_CURVE_VERTICES * 2);
    });

    it("has nothing to draw without points", () => {
        expect(basisCurvesSegments({ type: "linear", curveVertexCounts: [2] })).toBeUndefined();
        expect(basisCurvesSegments({ points: [0, 0, 0] })).toBeUndefined();
    });
});

describe("pointsWidth", () => {
    it("is the mean of the positive widths, or undefined when there are none", () => {
        expect(pointsWidth({ widths: [0.05, 0.15] })).toBeCloseTo(0.1);
        expect(pointsWidth({ widths: [0, -1] })).toBeUndefined();
        expect(pointsWidth({})).toBeUndefined();
    });
});

describe("buildUsdCurvesOrPoints", () => {
    it("builds LineSegments for curves, coloured by a single displayColor", () => {
        const drawn = buildUsdCurvesOrPoints(THREE, "BasisCurves", {
            type: "linear",
            points: [0, 0, 0, 1, 0, 0],
            "primvars:displayColor": [0, 0, 1],
        });
        expect(drawn.type).toBe("LineSegments");
        expect(drawn.geometry.attributes.position.array).toEqual([0, 0, 0, 1, 0, 0]);
        expect(drawn.material.options.color.rgb).toEqual([0, 0, 1]);
        expect(drawn.material.options.color.space).toBe("srgb-linear");
    });

    it("builds Points scaled with their widths, or two pixels without widths", () => {
        const sized = buildUsdCurvesOrPoints(THREE, "Points", {
            points: [0, 0, 0, 2, 2, 2],
            widths: [0.1, 0.1],
            "primvars:displayColor": [1, 0, 0, 0, 1, 0],
        });
        expect(sized.type).toBe("Points");
        expect(sized.material.options).toMatchObject({
            size: 0.1,
            sizeAttenuation: true,
            vertexColors: true,
        });
        expect(sized.geometry.attributes.color.array).toEqual([1, 0, 0, 0, 1, 0]);

        const plain = buildUsdCurvesOrPoints(THREE, "Points", { points: [0, 0, 0] });
        expect(plain.material.options).toMatchObject({ size: 2, sizeAttenuation: false });
    });

    it("builds nothing for another prim type or a prim without points", () => {
        expect(buildUsdCurvesOrPoints(THREE, "Mesh", { points: [0, 0, 0] })).toBeUndefined();
        expect(buildUsdCurvesOrPoints(THREE, "Points", {})).toBeUndefined();
    });
});

describe("installUsdCurvesAndPoints", () => {
    let warn: jest.SpyInstance;

    beforeEach(() => {
        resetUsdCurvesAndPointsWarnings();
        warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
    });

    afterEach(() => {
        warn.mockRestore();
    });

    function composerClass() {
        return class FakeComposer {
            calls = 0;
            applyTransform(...args: any[]) {
                this.calls += 1;
                args[0].transformed = true;
                return "composer result";
            }
        };
    }

    it("adds the drawn child to the composer's empty node after the transform is applied", () => {
        const Composer = composerClass();
        expect(installUsdCurvesAndPoints(Composer, THREE)).toBe(true);
        const node = new StubObject3D();
        node.name = "Lines";
        new Composer().applyTransform(
            node,
            { typeName: "BasisCurves" },
            { type: "linear", points: [0, 0, 0, 1, 0, 0] }
        );
        expect((node as any).transformed).toBe(true);
        expect(node.children).toHaveLength(1);
        expect(node.children[0]).toMatchObject({ type: "LineSegments", name: "Lines" });
    });

    it("leaves other prims, meshes and an already drawn node alone", () => {
        const Composer = composerClass();
        installUsdCurvesAndPoints(Composer, THREE);
        const composer = new Composer();
        const points = { points: [0, 0, 0] };

        const xform = new StubObject3D();
        composer.applyTransform(xform, { typeName: "Xform" }, points);
        expect(xform.children).toHaveLength(0);

        const mesh = Object.assign(new StubObject3D(), { type: "Mesh" });
        composer.applyTransform(mesh, { typeName: "Points" }, points);
        expect(mesh.children).toHaveLength(0);

        const node = new StubObject3D();
        composer.applyTransform(node, { typeName: "Points" }, points);
        composer.applyTransform(node, { typeName: "Points" }, points);
        expect(node.children).toHaveLength(1);
    });

    it("wraps the composer once however often it is called", () => {
        const Composer = composerClass();
        installUsdCurvesAndPoints(Composer, THREE);
        installUsdCurvesAndPoints(Composer, THREE);
        const composer = new Composer();
        composer.applyTransform(new StubObject3D(), {}, {});
        expect(composer.calls).toBe(1);
    });

    it("does nothing for a bundle with no composer, and warns once", () => {
        expect(installUsdCurvesAndPoints(undefined, THREE)).toBe(false);
        expect(installUsdCurvesAndPoints(class {}, THREE)).toBe(false);
        expect(warn).toHaveBeenCalledTimes(1);
        expect(warn.mock.calls[0][0]).toMatch(/USDComposer\.prototype\.applyTransform/);
    });

    it("does not warn when the composer is extended", () => {
        expect(installUsdCurvesAndPoints(composerClass(), THREE)).toBe(true);
        expect(warn).not.toHaveBeenCalled();
    });

    it("leaves a prim it cannot build as the composer made it, and warns once", () => {
        const failing = {
            ...THREE,
            BufferGeometry: class {
                setAttribute() {
                    throw new RangeError("Array buffer allocation failed");
                }
            },
        };
        const Composer = composerClass();
        installUsdCurvesAndPoints(Composer, failing);
        const composer = new Composer();

        const first = new StubObject3D();
        const result = composer.applyTransform(
            first,
            { typeName: "Points" },
            { points: [0, 0, 0] }
        );
        expect(result).toBe("composer result");
        expect((first as any).transformed).toBe(true);
        expect(first.children).toHaveLength(0);
        expect(first.userData.usdCurvesOrPoints).toBeUndefined();

        const second = new StubObject3D();
        expect(() =>
            composer.applyTransform(
                second,
                { typeName: "BasisCurves" },
                { type: "linear", points: [0, 0, 0, 1, 0, 0] }
            )
        ).not.toThrow();
        expect(second.children).toHaveLength(0);

        expect(warn).toHaveBeenCalledTimes(1);
        expect(warn.mock.calls[0][0]).toMatch(/Points prim could not be drawn.*allocation failed/);
    });
});
