/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 *
 * @jest-environment node
 */

/**
 * `usdCurvesAndPoints.ts` against the real three.js `USDComposer` the viewer bundle is built from
 * (#2904), so that a three.js upgrade that changes `applyTransform`'s arguments or the
 * `fields.typeName` it passes fails here instead of in the viewer.
 *
 * three.js ships as ES modules, so a small runner parses a `.usda` string in a Node child process,
 * once with the bundle's composer as it is and once after `installUsdCurvesAndPoints()`, and
 * reports the scene it built. The module is transpiled with the web package's TypeScript for that
 * runner. It needs the bundle's dependencies (`node ./customInstalls/threejs/install.js`, or
 * `npm ci` in `customInstalls/threejs`): without them it skips with a `SKIPPED` warning, and with
 * REQUIRE_THREEJS_BUNDLE=1 (CI) it fails.
 */

import { execFileSync } from "child_process";
import fs from "fs";
import os from "os";
import path from "path";
import { pathToFileURL } from "url";

const THREEJS_DIR = path.resolve(__dirname, "../../../../../customInstalls/threejs");
const REAL_THREE = path.join(THREEJS_DIR, "node_modules", "three");
const hasThree = fs.existsSync(path.join(REAL_THREE, "package.json"));
if (!hasThree) {
    if (process.env.REQUIRE_THREEJS_BUNDLE === "1") {
        throw new Error(
            "REQUIRE_THREEJS_BUNDLE=1 but customInstalls/threejs/node_modules/three is missing"
        );
    }
    console.warn(
        "SKIPPED: real three.js USD curves and points tests (run customInstalls/threejs/install.js to enable)"
    );
}
const describeReal = hasThree ? describe : describe.skip;

const SCENE = `#usda 1.0
(
    defaultPrim = "Root"
    upAxis = "Y"
)

def Xform "Root"
{
    def BasisCurves "Polyline"
    {
        uniform token type = "linear"
        int[] curveVertexCounts = [3]
        point3f[] points = [(0, 0, 0), (1, 0, 0), (1, 1, 0)]
        color3f[] primvars:displayColor = [(1, 0, 0)]
    }

    def BasisCurves "Bezier"
    {
        uniform token type = "cubic"
        uniform token basis = "bezier"
        int[] curveVertexCounts = [4]
        point3f[] points = [(0, 0, 0), (1, 1, 0), (2, 1, 0), (3, 0, 0)]
    }

    def Points "Dots"
    {
        double3 xformOp:translate = (0, 0, 5)
        uniform token[] xformOpOrder = ["xformOp:translate"]
        point3f[] points = [(0, 0, 0), (0, 2, 0)]
        float[] widths = [0.5, 0.5]
    }

    def Mesh "Triangle"
    {
        int[] faceVertexCounts = [3]
        int[] faceVertexIndices = [0, 1, 2]
        point3f[] points = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
    }
}
`;

const RUNNER = `
import fs from "fs";
const [threeUrl, loaderUrl, composerUrl, moduleUrl, scenePath, mode] = process.argv.slice(2);
const THREE = await import(threeUrl);
const { USDLoader } = await import(loaderUrl);
const { USDComposer } = await import(composerUrl);
const curves = await import(moduleUrl);
const installed = mode === "installed" ? curves.installUsdCurvesAndPoints(USDComposer, THREE) : null;
const group = new USDLoader().parse(fs.readFileSync(scenePath, "utf8"));
const nodes = [];
group.traverse((o) => nodes.push({
    type: o.type,
    name: o.name,
    parent: o.parent ? o.parent.name : null,
    children: o.children.length,
    worldZ: o.getWorldPosition(new THREE.Vector3()).z,
    vertices: o.geometry && o.geometry.attributes.position ? o.geometry.attributes.position.count : 0,
    colors: o.geometry && o.geometry.attributes.color ? o.geometry.attributes.color.count : 0,
    pointSize: o.isPoints ? o.material.size : undefined,
}));
console.log(JSON.stringify({ installed, nodes }));
`;

describeReal("usdCurvesAndPoints with the real three.js USDComposer", () => {
    let tmp: string;

    beforeAll(() => {
        tmp = fs.mkdtempSync(path.join(os.tmpdir(), "vams-usd-curves-"));
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const ts = require("typescript");
        const source = fs.readFileSync(path.join(__dirname, "usdCurvesAndPoints.ts"), "utf8");
        const { outputText } = ts.transpileModule(source, {
            compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2020 },
        });
        fs.writeFileSync(path.join(tmp, "usdCurvesAndPoints.mjs"), outputText);
        fs.writeFileSync(path.join(tmp, "run.mjs"), RUNNER);
        fs.writeFileSync(path.join(tmp, "scene.usda"), SCENE);
    });

    afterAll(() => {
        fs.rmSync(tmp, { recursive: true, force: true });
    });

    function run(mode: "plain" | "installed"): { installed: boolean | null; nodes: any[] } {
        const url = (p: string) => pathToFileURL(p).href;
        const loaders = path.join(REAL_THREE, "examples", "jsm", "loaders");
        const stdout = execFileSync(
            process.execPath,
            [
                path.join(tmp, "run.mjs"),
                url(path.join(REAL_THREE, "build", "three.module.js")),
                url(path.join(loaders, "USDLoader.js")),
                url(path.join(loaders, "usd", "USDComposer.js")),
                url(path.join(tmp, "usdCurvesAndPoints.mjs")),
                path.join(tmp, "scene.usda"),
                mode,
            ],
            { cwd: tmp, encoding: "utf8" }
        );
        return JSON.parse(stdout);
    }

    const named = (nodes: any[], name: string) => nodes.filter((n) => n.name === name);

    it("leaves curves and points as empty nodes without the module (the bug reproduces)", () => {
        const { nodes } = run("plain");
        for (const name of ["Polyline", "Bezier", "Dots"]) {
            expect(named(nodes, name)).toEqual([
                expect.objectContaining({ type: "Object3D", children: 0 }),
            ]);
        }
    });

    it("draws curves as LineSegments and points as Points under the composer's nodes", () => {
        const { installed, nodes } = run("installed");
        expect(installed).toBe(true);

        const [polylineNode, polyline] = named(nodes, "Polyline");
        expect(polylineNode).toMatchObject({ type: "Object3D", children: 1 });
        // two segments, two end points each
        expect(polyline).toMatchObject({ type: "LineSegments", parent: "Polyline", vertices: 4 });

        const [, bezier] = named(nodes, "Bezier");
        expect(bezier.type).toBe("LineSegments");
        expect(bezier.vertices).toBeGreaterThan(4);

        const [dotsNode, dots] = named(nodes, "Dots");
        expect(dotsNode.worldZ).toBe(5);
        expect(dots).toMatchObject({ type: "Points", parent: "Dots", vertices: 2, pointSize: 0.5 });
        // the prim's transform applies to the drawn points
        expect(dots.worldZ).toBe(5);
    });

    it("leaves meshes as the composer builds them", () => {
        const plain = named(run("plain").nodes, "Triangle");
        const installed = named(run("installed").nodes, "Triangle");
        expect(installed).toEqual(plain);
        expect(installed.some((n: any) => n.type === "Mesh" && n.vertices > 0)).toBe(true);
    });
});
