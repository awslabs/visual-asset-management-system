/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { dependencyDownloadKey, pathInAsset, storedKeyPathInAsset } from "./assetPaths";
import cases from "./assetPathCases.testdata.json";

// The asset path rule is stated once, for the backend and the web, in assetPathCases.testdata.json, which
// backend/tests/common/test_assetLocations.py reads too (#2375). Each case is one stored location and the
// keys it does or does not hold. A row's `path` is the path in the asset as the backend states it
// (relative_path_in in backend/backend/common/assetLocations.py), with its leading "/"; null means the
// location does not hold the key.
//
// The web helpers answer that path in the shape their own callers read: pathInAsset drops the leading
// "/", and leaves a key the location does not hold whole; storedKeyPathInAsset keeps the leading "/"
// and answers null for a key the location does not hold, as the backend's relative_path_in answers None.
//
// A row may carry a `webPathInAsset` or `webStoredPath`: a web helper's answer where it differs from the
// backend's. Each is marked KNOWN DIFFERENCE in the file with its evidence, and asserted as the web's own
// answer, so the difference stays visible until a maintainer decides which side is right (#2375).

type Key = {
    key: string;
    path: string | null;
    webPathInAsset?: string;
    webStoredPath?: string;
    why?: string;
};
type LocationCase = { name: string; location: string; keys: Key[] };
type Held = Key & { path: string };

const isHeld = (k: Key): k is Held => k.path !== null;

/** Every (case, held key): the rows the web's path answers are read on. */
const heldRows: [string, LocationCase, Held][] = cases.cases.flatMap((c) =>
    c.keys.filter(isHeld).map((k) => [`${c.name} › ${k.key}`, c, k] as [string, LocationCase, Held])
);

/** Every (case, key the location does not hold). */
const unheldRows: [string, LocationCase, Key][] = cases.cases.flatMap((c) =>
    c.keys
        .filter((k) => !isHeld(k))
        .map((k) => [`${c.name} › ${k.key}`, c, k] as [string, LocationCase, Key])
);

/** storedKeyPathInAsset from a key with and without its leading "/": the API stores both. */
const storedPath = (key: string, location: string): string | null => {
    const withSlash = storedKeyPathInAsset(`/${key}`, location);
    expect(storedKeyPathInAsset(key, location)).toBe(withSlash);
    return withSlash;
};

/** The web's pathInAsset for a held row: its own named answer where the row gives one, else the backend's
 *  path with its leading "/" dropped (the folder marker keeps its "/"). */
const webPathInAsset = (k: Held): string =>
    k.webPathInAsset ?? (k.path === "/" ? "/" : k.path.slice(1));

describe.each(heldRows)("a held key: %s", (_id, c, k) => {
    it('pathInAsset answers the backend\'s path without its leading "/"', () => {
        expect(pathInAsset(k.key, c.location)).toBe(webPathInAsset(k));
    });

    it("storedKeyPathInAsset answers the backend's path", () => {
        expect(storedPath(k.key, c.location)).toBe(k.webStoredPath ?? k.path);
    });
});

describe.each(unheldRows)("a key the location does not hold: %s", (_id, c, k) => {
    it("pathInAsset leaves the key whole", () => {
        expect(pathInAsset(k.key, c.location)).toBe(k.key);
    });

    it("storedKeyPathInAsset is null, as the backend answers None, unless the row names its own answer", () => {
        expect(storedPath(k.key, c.location)).toBe(k.webStoredPath ?? null);
    });
});

describe("pathInAsset — a single-file asset's companion files (#2212)", () => {
    it("names the companion file, not the asset's own file, on the download route", () => {
        // What the viewers send for the companion file: the route reads a "/" path against the location, so
        // this is the object the viewer opens. Before the fix it was /model.glb: the asset's own file.
        const companion = pathInAsset("projects/model.glb/model.glb", "projects/model.glb");
        expect(dependencyDownloadKey(companion, "projects/model.glb")).toBe("/model.glb/model.glb");
    });

    it("gives every key of the asset its own path", () => {
        // The invariant the backend tests: no two keys of one asset share a path, or one of them is
        // unreachable behind the other.
        const LOCATION = "projects/model.glb";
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
});
