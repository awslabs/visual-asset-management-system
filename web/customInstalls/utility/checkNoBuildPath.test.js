/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

const fs = require("fs");
const os = require("os");
const path = require("path");
const { findBuildPaths, assertNoBuildPath } = require("./checkNoBuildPath");

const withFiles = (files) => {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), "viewer-"));
    for (const [name, content] of Object.entries(files)) {
        fs.mkdirSync(path.dirname(path.join(directory, name)), { recursive: true });
        fs.writeFileSync(path.join(directory, name), content);
    }
    return directory;
};

describe("checkNoBuildPath", () => {
    it("finds the file URL webpack writes for import.meta.url", () => {
        const directory = withFiles({
            "bundle.js": 'let s="file:///home/builder/project/node_modules/engine/script.js";',
        });
        const found = findBuildPaths(directory);
        expect(found).toHaveLength(1);
        expect(found[0].url).toBe("file:///home/builder/project/node_modules/engine/script.js");
    });

    it("finds a Windows drive path in a nested file", () => {
        const directory = withFiles({ "chunks/a.js": "x='file:///C:/Users/me/app/index.js'" });
        expect(findBuildPaths(directory)).toHaveLength(1);
    });

    it("allows a bare file:/// that the engine builds URLs from", () => {
        const directory = withFiles({ "bundle.js": 'const u=new URL("file:///");u.pathname=cwd;' });
        expect(findBuildPaths(directory)).toEqual([]);
    });

    it("allows the virtual node_modules paths of the Monaco editor", () => {
        const directory = withFiles({
            "robotics/1525.js": "let p=`file:///node_modules/@types/${n}/index.d.ts`;",
        });
        expect(findBuildPaths(directory)).toEqual([]);
    });

    it("still finds a home path in a file that also holds the Monaco paths", () => {
        const directory = withFiles({
            "robotics/1525.js":
                'a="file:///node_modules/@types/x/index.d.ts";b="file:///home/builder/app/x.js";',
        });
        const found = findBuildPaths(directory);
        expect(found).toHaveLength(1);
        expect(found[0].url).toBe("file:///home/builder/app/x.js");
    });

    it("ignores files of other types and a missing directory", () => {
        const directory = withFiles({ "notes.txt": "file:///home/builder/x" });
        expect(findBuildPaths(directory)).toEqual([]);
        expect(findBuildPaths(path.join(directory, "absent"))).toEqual([]);
    });

    it("throws naming the viewer and the file", () => {
        const directory = withFiles({ "b.js": "file:///home/builder/x.js" });
        expect(() => assertNoBuildPath(directory, "PlayCanvas")).toThrow(/PlayCanvas.*b\.js/s);
    });
});
