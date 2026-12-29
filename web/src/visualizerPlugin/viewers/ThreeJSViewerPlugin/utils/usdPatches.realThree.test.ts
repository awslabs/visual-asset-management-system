/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 *
 * @jest-environment node
 */

/**
 * The build-time patch of three's USD parser (#2901, inlined double vectors in USDCParser), applied by `customInstalls/threejs/usdPatches.js`.
 *
 * The first block checks the patch guards on small sources and always runs. The second block applies
 * the patches to the real three.js source the viewer bundle is built from, loads the small fixture
 * in `customInstalls/threejs/fixtures/` with the unpatched and the patched parser in Node, and so
 * shows both that the files fail without the patch and that they load with it. It needs the bundle's
 * dependencies (`node ./customInstalls/threejs/install.js`, or `npm ci` in `customInstalls/threejs`):
 * without them it skips with a `SKIPPED` warning, and with REQUIRE_THREEJS_BUNDLE=1 (CI) it fails.
 */

import { execFileSync } from "child_process";
import fs from "fs";
import os from "os";
import path from "path";

const THREEJS_DIR = path.resolve(__dirname, "../../../../../customInstalls/threejs");
// eslint-disable-next-line @typescript-eslint/no-require-imports
const { applyUsdPatches, PATCHED_THREE_VERSION } = require(path.join(THREEJS_DIR, "usdPatches.js"));

const PARSER = "/x/node_modules/three/examples/jsm/loaders/usd/USDCParser.js";

const SMALL_PARSER = `
	_readInlinedValue( valueRep ) {
		switch ( type ) {
			case TypeEnum.Vec2f:
			case TypeEnum.Vec2i: {
				return 1;
			}
			case TypeEnum.Vec3f:
			case TypeEnum.Vec3i: {
				return 2;
			}
			case TypeEnum.Vec4f:
			case TypeEnum.Vec4i: {
				return 3;
			}
		}
	}
	_readTimeSamples( valueRep ) {
		case TypeEnum.Vec3d: return 4;
	}
`;

describe("usdPatches guards", () => {
    it("adds the double vector cases next to the float ones in _readInlinedValue only", () => {
        const out: string = applyUsdPatches(PARSER, SMALL_PARSER, PATCHED_THREE_VERSION);
        for (const v of ["Vec2", "Vec3", "Vec4"]) {
            expect(out).toMatch(
                new RegExp(
                    `case TypeEnum\\.${v}f:\\s*case TypeEnum\\.${v}d:\\s*case TypeEnum\\.${v}i:`
                )
            );
        }
        // the scalar reader after _readTimeSamples is untouched
        expect(out.split("TypeEnum.Vec3d").length - 1).toBe(2);
    });

    it("fails the build when three already handles an inlined double vector", () => {
        const fixed = SMALL_PARSER.replace(
            "case TypeEnum.Vec3f:",
            "case TypeEnum.Vec3d:\n\t\t\tcase TypeEnum.Vec3f:"
        );
        expect(() => applyUsdPatches(PARSER, fixed, PATCHED_THREE_VERSION)).toThrow(
            /fixed upstream/
        );
    });

    it("fails the build when an anchor is missing", () => {
        expect(() =>
            applyUsdPatches(
                PARSER,
                "_readInlinedValue( valueRep ) {}\n_readTimeSamples( valueRep ) {",
                PATCHED_THREE_VERSION
            )
        ).toThrow(/found 0 times/);
    });

    it("refuses another three version and leaves other files alone", () => {
        expect(() => applyUsdPatches(PARSER, SMALL_PARSER, "0.999.0")).toThrow(
            /PATCHED_THREE_VERSION/
        );
        expect(
            applyUsdPatches("/x/node_modules/three/src/core/Object3D.js", "abc", "0.999.0")
        ).toBe("abc");
    });
});

const REAL_THREE = path.join(THREEJS_DIR, "node_modules", "three");
const hasThree = fs.existsSync(path.join(REAL_THREE, "package.json"));
if (!hasThree) {
    if (process.env.REQUIRE_THREEJS_BUNDLE === "1") {
        throw new Error(
            "REQUIRE_THREEJS_BUNDLE=1 but customInstalls/threejs/node_modules/three is missing"
        );
    }
    console.warn(
        "SKIPPED: real three.js USD patch tests (run customInstalls/threejs/install.js to enable)"
    );
}
const describeReal = hasThree ? describe : describe.skip;

const RUNNER = `
import fs from "fs";
import { USDLoader } from "./jsm/loaders/USDLoader.js";
const out = {};
for (const file of process.argv.slice(3)) {
    const bytes = fs.readFileSync(file);
    const input = file.endsWith(".usdc")
        ? bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength)
        : bytes.toString("utf8");
    try {
        const group = new USDLoader().parse(input);
        const nodes = [];
        group.traverse((o) => nodes.push({
            type: o.type, name: o.name, position: o.position.toArray(),
            vertices: o.geometry && o.geometry.attributes.position ? o.geometry.attributes.position.count : 0,
            isPoints: !!o.isPoints, isLine: !!o.isLine, isMesh: !!o.isMesh,
            pointSize: o.isPoints ? o.material.size : undefined,
        }));
        out[file] = { nodes };
    } catch (e) { out[file] = { error: String(e && e.message) }; }
}
console.log(JSON.stringify(out));
`;

describeReal("USD patches applied to the real three.js source", () => {
    let tmp: string;
    const fixtures = (name: string) => path.join(THREEJS_DIR, "fixtures", name);

    function stage(patched: boolean): string {
        const dir = path.join(tmp, patched ? "patched" : "plain");
        const version = JSON.parse(
            fs.readFileSync(path.join(REAL_THREE, "package.json"), "utf8")
        ).version;
        const src = path.join(REAL_THREE, "examples", "jsm");
        fs.mkdirSync(path.join(dir, "jsm", "loaders", "usd"), { recursive: true });
        fs.mkdirSync(path.join(dir, "jsm", "libs"), { recursive: true });
        fs.mkdirSync(path.join(dir, "node_modules"), { recursive: true });
        fs.symlinkSync(REAL_THREE, path.join(dir, "node_modules", "three"), "dir");
        fs.writeFileSync(path.join(dir, "package.json"), '{"type":"module"}');
        fs.copyFileSync(
            path.join(src, "libs", "fflate.module.js"),
            path.join(dir, "jsm", "libs", "fflate.module.js")
        );
        fs.copyFileSync(
            path.join(src, "loaders", "USDLoader.js"),
            path.join(dir, "jsm", "loaders", "USDLoader.js")
        );
        for (const f of ["USDAParser.js", "USDCParser.js", "USDComposer.js"]) {
            const original = fs.readFileSync(path.join(src, "loaders", "usd", f), "utf8");
            const text = patched
                ? applyUsdPatches(
                      path.join(REAL_THREE, "examples/jsm/loaders/usd", f),
                      original,
                      version
                  )
                : original;
            fs.writeFileSync(path.join(dir, "jsm", "loaders", "usd", f), text);
        }
        fs.writeFileSync(path.join(dir, "run.mjs"), RUNNER);
        return dir;
    }

    function run(patched: boolean): Record<string, any> {
        const dir = stage(patched);
        const files = [fixtures("inlined_double3.usdc")];
        const stdout = execFileSync(
            process.execPath,
            ["run.mjs", patched ? "patched" : "plain", ...files],
            { cwd: dir, encoding: "utf8" }
        );
        const raw = JSON.parse(stdout);
        return Object.fromEntries(Object.entries(raw).map(([k, v]) => [path.basename(k), v]));
    }

    beforeAll(() => {
        tmp = fs.mkdtempSync(path.join(os.tmpdir(), "vams-usd-patch-"));
    });
    afterAll(() => {
        fs.rmSync(tmp, { recursive: true, force: true });
    });

    it("fails without the patch (the bug reproduces)", () => {
        expect(run(false)["inlined_double3.usdc"].error).toMatch(/isVector3/);
    });

    it("loads an inlined double3 translate with the patch", () => {
        const usdc = run(true)["inlined_double3.usdc"];
        expect(usdc.error).toBeUndefined();
        const root = usdc.nodes.find((n: any) => n.name === "Root");
        expect(root.position).toEqual([0, 0, 5]);
        expect(usdc.nodes.some((n: any) => n.isMesh)).toBe(true);
    });
});
