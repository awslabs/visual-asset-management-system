/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Playwright helpers pick "a top-level file" of an asset through the API and then select it in
 * the File Manager tree. The two must agree on what top-level means, and the specs that prove it
 * need a deployment, so the path rule is pinned here.
 */

import {
    isArchivedTopLevelFile,
    isLiveTopLevelFile,
    isTopLevelFilePath,
} from "../../e2e/support/treePaths";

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

// The finders in `fixtures.ts` and `zipdownloads.spec.ts` hand these predicates to `files.find`, so
// each row is judged with the path the API listed.
describe("isLiveTopLevelFile (web/e2e/support/treePaths.ts)", () => {
    it("picks the first current top-level file and skips a //x file listed before it", () => {
        const files = [
            { relativePath: "//q.glb", isFolder: false, isArchived: false },
            { relativePath: "/sub/", isFolder: true },
            { relativePath: "/sub/x.glb" },
            { relativePath: "/old.glb", isArchived: true },
            { relativePath: "/x.glb", isFolder: false, isArchived: false },
        ];
        expect(files.find(isLiveTopLevelFile)).toBe(files[4]);
    });

    it("finds nothing in an asset whose only file is at //q.glb", () => {
        expect([{ relativePath: "//q.glb" }].find(isLiveTopLevelFile)).toBeUndefined();
    });

    it.each([
        [{ relativePath: "/x.glb" }, true],
        [{ relativePath: "x.glb", isFolder: false, isArchived: false }, true],
        [{ relativePath: "/x.glb", isArchived: true }, false],
        [{ relativePath: "/x", isFolder: true }, false],
        [{ relativePath: "//q.glb" }, false],
        [{ relativePath: "/sub/x.glb" }, false],
        [{ relativePath: "" }, false],
        [{}, false],
        [null, false],
        [undefined, false],
    ])("reads %p as %p", (file, expected) => {
        expect(isLiveTopLevelFile(file)).toBe(expected);
    });
});

describe("isArchivedTopLevelFile (web/e2e/support/treePaths.ts)", () => {
    it("picks the archived top-level file and skips an archived //x file listed before it", () => {
        const files = [
            { relativePath: "//q.glb", isArchived: true },
            { relativePath: "/x.glb", isArchived: false },
            { relativePath: "/sub/old.glb", isArchived: true },
            { relativePath: "/old.glb", isArchived: true },
        ];
        expect(files.find(isArchivedTopLevelFile)).toBe(files[3]);
    });

    it.each([
        [{ relativePath: "/old.glb", isArchived: true }, true],
        [{ relativePath: "/old.glb" }, false],
        [{ relativePath: "/old.glb", isArchived: false }, false],
        [{ relativePath: "/old", isFolder: true, isArchived: true }, false],
        [{ relativePath: "//q.glb", isArchived: true }, false],
        [null, false],
    ])("reads %p as %p", (file, expected) => {
        expect(isArchivedTopLevelFile(file)).toBe(expected);
    });
});
