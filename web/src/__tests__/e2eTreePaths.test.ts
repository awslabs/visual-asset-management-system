/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Playwright helpers pick "a top-level file" of an asset through the API and then select it in
 * the File Manager tree. The two must agree on what top-level means, and the specs that prove it
 * need a deployment, so the path rule is pinned here.
 */

import fs from "fs";
import path from "path";
import { isTopLevelFilePath } from "../../e2e/support/treePaths";

describe("isTopLevelFilePath (web/e2e/support/treePaths.ts)", () => {
    it.each(["/x.glb", "x.glb", "/noext", "/.env", "/a b.txt"])(
        "reads %s as a top-level file",
        (relativePath) => {
            expect(isTopLevelFilePath(relativePath)).toBe(true);
        }
    );

    it.each(["//q.glb", "///q.glb", "//sub/q.glb"])(
        "does not read %s, a path with an empty first segment, as top-level",
        (relativePath) => {
            expect(isTopLevelFilePath(relativePath)).toBe(false);
        }
    );

    it.each(["/sub/x.glb", "sub/x.glb", "/sub//x.glb", "/sub/", "sub/", "/x.glb/"])(
        "does not read %s, a path below the top level or a folder, as a top-level file",
        (relativePath) => {
            expect(isTopLevelFilePath(relativePath)).toBe(false);
        }
    );

    it.each(["", "/", "//", null, undefined])("does not read %p as a file", (relativePath) => {
        expect(isTopLevelFilePath(relativePath)).toBe(false);
    });
});

describe("findAssetsWithFiles (web/e2e/support/fixtures.ts)", () => {
    const fixtures = fs.readFileSync(
        path.join(__dirname, "..", "..", "e2e", "support", "fixtures.ts"),
        "utf8"
    );
    const start = fixtures.indexOf("export async function findAssetsWithFiles(");
    const body = fixtures.slice(start, fixtures.indexOf("\n}\n", start));

    it("picks its file with the shared top-level rule", () => {
        expect(start).toBeGreaterThan(-1);
        expect(body).toContain("isTopLevelFilePath(relative)");
        // Stripping every leading slash is what read `//q.glb` as a top-level file.
        expect(body).not.toContain('replace(/^\\/+/, "")');
    });
});
