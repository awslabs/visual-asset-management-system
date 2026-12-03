/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { dependencyDownloadKey, pathInAsset, storedKeyPathInAsset } from "./assetPaths";

// The single-file asset's rule, as the backend states it (relative_path_in in backend/common/assetLocations.py,
// TestKeysNamedLikeTheFile). The web helper answers the backend's path without its leading "/", which is the
// shape its callers read (dependencyDownloadKey puts the "/" back for the download route).
const LOCATION = "projects/model.glb";

describe("pathInAsset — a single-file asset's companion files (#2212)", () => {
    // [key, path in the asset] — one row per backend row. A companion entry named exactly like the object is
    // listed one level down; every other key keeps the path after the file key.
    it.each([
        ["projects/model.glb", "model.glb"],
        ["projects/model.glb.previewFile.png", "model.glb.previewFile.png"],
        ["projects/model.glb/", "/"],
        ["projects/model.glb/sub/x.obj", "sub/x.obj"],
        // The issue's reproduction: the companion registered at {file key}/{file name}
        ["projects/model.glb/model.glb", "model.glb/model.glb"],
        ["projects/model.glb/model.glb.previewFile.png", "model.glb/model.glb.previewFile.png"],
        // A real key one level further down shifts with the chain
        ["projects/model.glb/model.glb/model.glb", "model.glb/model.glb/model.glb"],
        [
            "projects/model.glb/model.glb/model.glb.previewFile.gif",
            "model.glb/model.glb/model.glb.previewFile.gif",
        ],
        // Every other key keeps the path after the file key
        ["projects/model.glb/model.glb/sub.txt", "model.glb/sub.txt"],
        ["projects/model.glb/model.glb/", "model.glb/"],
        ["projects/model.glb/model.glb.bak", "model.glb.bak"],
        ["projects/model.glb/sub/model.glb", "sub/model.glb"],
    ])("reads %s as %s", (key, expected) => {
        expect(pathInAsset(key, LOCATION)).toBe(expected);
    });

    it("names the companion file, not the asset's own file, on the download route", () => {
        // What the viewers send for the companion file: the route reads a "/" path against the location, so
        // this is the object the viewer opens. Before the fix it was /model.glb: the asset's own file.
        const companion = pathInAsset("projects/model.glb/model.glb", LOCATION);
        expect(dependencyDownloadKey(companion, LOCATION)).toBe("/model.glb/model.glb");
    });

    it("gives every key of the asset its own path", () => {
        // The invariant the backend tests: no two keys of one asset share a path, or one of them is
        // unreachable behind the other.
        const keys = [
            "projects/model.glb",
            "projects/model.glb/",
            "projects/model.glb/sub/x.obj",
            "projects/model.glb/model.glb",
            "projects/model.glb/model.glb/",
            "projects/model.glb/model.glb/sub.txt",
            "projects/model.glb/model.glb.bak",
            "projects/model.glb/sub/model.glb",
        ];
        const paths = keys.map((key) => pathInAsset(key, LOCATION));
        expect(new Set(paths).size).toBe(keys.length);
    });

    it("reads a root-level single file the same way", () => {
        expect(pathInAsset("model.glb", "model.glb")).toBe("model.glb");
        // The companion entry named like the file, one level down, as under any folder prefix.
        expect(pathInAsset("model.glb/model.glb", "model.glb")).toBe("model.glb/model.glb");
        expect(pathInAsset("model.glb/tex/a.png", "model.glb")).toBe("tex/a.png");
    });

    it("keeps a key the location does not hold whole", () => {
        expect(pathInAsset("projects/model.glbx/inner.txt", LOCATION)).toBe(
            "projects/model.glbx/inner.txt"
        );
        expect(pathInAsset("other/model.glb/model.glb", LOCATION)).toBe(
            "other/model.glb/model.glb"
        );
    });
});

describe("storedKeyPathInAsset — a single-file asset's companion files", () => {
    // The same rule as pathInAsset, with the leading "/" this helper adds, and null for a key the location does
    // not hold, as the backend's relative_path_in answers None. Before the fix the companion registered at
    // {file key}/{file name} read as the asset's own file, so a workflow execution's input showed that path.
    const STORED_LOCATION = "fr-t1/db1/x1/model.glb";

    it.each([
        ["fr-t1/db1/x1/model.glb", "/model.glb"],
        ["fr-t1/db1/x1/model.glb.previewFile.png", "/model.glb.previewFile.png"],
        ["fr-t1/db1/x1/model.glb/", "/"],
        ["fr-t1/db1/x1/model.glb/tex/a.png", "/tex/a.png"],
        // The companion entry named exactly like the file is listed one level down
        ["fr-t1/db1/x1/model.glb/model.glb", "/model.glb/model.glb"],
        ["fr-t1/db1/x1/model.glb/model.glb/", "/model.glb/"],
        [
            "fr-t1/db1/x1/model.glb/model.glb.previewFile.png",
            "/model.glb/model.glb.previewFile.png",
        ],
        // Every other key under the companion keeps the path after the file key
        ["fr-t1/db1/x1/model.glb/model.glb/sub.txt", "/model.glb/sub.txt"],
        ["fr-t1/db1/x1/model.glb/model.glb.bak", "/model.glb.bak"],
        ["fr-t1/db1/x1/model.glb/tex/model.glb", "/tex/model.glb"],
    ])("reads %s as %s", (key, expected) => {
        expect(storedKeyPathInAsset(`/${key}`, STORED_LOCATION)).toBe(expected);
        expect(storedKeyPathInAsset(key, STORED_LOCATION)).toBe(expected);
    });

    it("is null for a key the location does not hold", () => {
        expect(
            storedKeyPathInAsset("/fr-t1/db1/x1/model.glbx/inner.txt", STORED_LOCATION)
        ).toBeNull();
        expect(storedKeyPathInAsset("/fr-t1/db1/x1/other.glb", STORED_LOCATION)).toBeNull();
        expect(
            storedKeyPathInAsset("/fr-t1/db1/x1/model.glb.previewFile", STORED_LOCATION)
        ).toBeNull();
    });
});
