/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 *
 * @jest-environment node
 */

/**
 * The Needle USD viewer's script bundle (`usd-viewer-bundle.js`) is built from the package.json and
 * package-lock.json committed in web/customInstalls/needletools-usd-viewer/, installed with `npm ci`,
 * so the same commit builds the same bundle (#3253). This keeps the versions exact, the lockfile in
 * step with package.json, and the install script on `npm ci` with those files.
 *
 * Durable guard (root CLAUDE.md Rule 13): a caret range, a stale lockfile or a generated package.json
 * would bring back a bundle that changes from one build day to the next.
 */

import fs from "fs";
import path from "path";

const VIEWER_DIR = path.resolve(
    __dirname,
    "..",
    "..",
    "..",
    "customInstalls",
    "needletools-usd-viewer"
);
const readJson = (name: string) => JSON.parse(fs.readFileSync(path.join(VIEWER_DIR, name), "utf8"));

const manifest = readJson("package.json");
const lock = readJson("package-lock.json");
const declared: Record<string, string> = {
    ...(manifest.dependencies ?? {}),
    ...(manifest.devDependencies ?? {}),
};

const EXACT_VERSION = /^\d+\.\d+\.\d+$/;

describe("Needle USD viewer bundle build dependencies (#3253)", () => {
    it("declares three, webpack and webpack-cli", () => {
        expect(Object.keys(declared).sort()).toEqual(["three", "webpack", "webpack-cli"]);
    });

    it.each(Object.entries(declared))("pins %s to an exact version", (_name, version) => {
        expect(version).toMatch(EXACT_VERSION);
    });

    it("[control] the exact-version check refuses a range", () => {
        expect("^0.160.0").not.toMatch(EXACT_VERSION);
        expect("5.x").not.toMatch(EXACT_VERSION);
    });

    it("has a lockfile in step with package.json", () => {
        expect(lock.lockfileVersion).toBe(3);
        const root = lock.packages[""];
        expect(root.dependencies ?? {}).toEqual(manifest.dependencies ?? {});
        expect(root.devDependencies ?? {}).toEqual(manifest.devDependencies ?? {});
        for (const [name, version] of Object.entries(declared)) {
            expect(lock.packages[`node_modules/${name}`]?.version).toBe(version);
        }
    });

    it("installs the committed files with npm ci", () => {
        const script = fs.readFileSync(path.join(VIEWER_DIR, "usdViewerInstall.js"), "utf8");
        expect(script).toMatch(/execSync\(\s*["'`]npm ci\b/);
        expect(script).toMatch(
            /bundleProjectFiles = \["package\.json", "package-lock\.json", "\.npmrc"\]/
        );
        // The bundle project's package.json comes from the committed file, never a generated one.
        expect(script).not.toMatch(/writeJson\(/);
    });
});
