/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    dependencyDownloadKey,
    pathInAsset,
    previewPathInAsset,
    readAssetLocationKey,
    storedKeyPathInAsset,
} from "./assetPaths";
import { fetchAsset } from "../services/APIService";

jest.mock("../services/APIService", () => ({ fetchAsset: jest.fn() }));

describe("pathInAsset", () => {
    it("reads a full key against the asset's folder, not the asset id (#2087)", () => {
        expect(pathInAsset("team1/a1/models/a.usd", "team1/a1/")).toBe("models/a.usd");
        expect(pathInAsset("db1/a1/models/a.usd", "db1/a1/")).toBe("models/a.usd");
        expect(pathInAsset("team1/db1/a1/a.usd", "/team1/db1/a1/")).toBe("a.usd");
        expect(pathInAsset("a1/models/a.usd", "a1/")).toBe("models/a.usd");
    });

    it("keeps a path in the asset", () => {
        expect(pathInAsset("/models/a.usd", "team1/a1/")).toBe("models/a.usd");
        expect(pathInAsset("data/pot.usd", "team1/a1/")).toBe("data/pot.usd");
        expect(pathInAsset("a1/part.usd", "db1/a1/")).toBe("a1/part.usd");
    });

    it("reads a single-file asset's file and its companion files", () => {
        expect(pathInAsset("team1/a1/scene.usd", "team1/a1/scene.usd")).toBe("scene.usd");
        expect(pathInAsset("team1/a1/scene.usd/tex/a.png", "team1/a1/scene.usd")).toBe("tex/a.png");
        // The companion entry named exactly like the file is listed one level down (#2212); the
        // single-file rule in full is in assetPaths.singleFile.test.ts.
        expect(pathInAsset("team1/a1/scene.usd/scene.usd", "team1/a1/scene.usd")).toBe(
            "scene.usd/scene.usd"
        );
    });

    it("keeps a full key whole when the location is unknown", () => {
        expect(pathInAsset("team1/a1/models/a.usd", null)).toBe("team1/a1/models/a.usd");
        expect(pathInAsset("team1/a1/models/a.usd", "")).toBe("team1/a1/models/a.usd");
    });
});

describe("storedKeyPathInAsset", () => {
    it.each([
        ["no prefix", "/x1/models/top.obj", "x1/", "/models/top.obj"],
        ["a base prefix", "/fr-t1/x1/top.obj", "fr-t1/x1/", "/top.obj"],
        ["the {databaseId}/{assetId} layout", "/db1/x1/top.obj", "db1/x1/", "/top.obj"],
        [
            "a base prefix and the database layout",
            "/fr-t1/db1/x1/a/b.obj",
            "fr-t1/db1/x1/",
            "/a/b.obj",
        ],
        [
            "a key stored without its leading slash",
            "fr-t1/db1/x1/top.obj",
            "/fr-t1/db1/x1/",
            "/top.obj",
        ],
    ])("reads the path in the asset under %s (#2139)", (_label, key, location, path) => {
        expect(storedKeyPathInAsset(key, location)).toBe(path);
    });

    it("gives the asset's folder itself as /", () => {
        expect(storedKeyPathInAsset("/fr-t1/db1/x1/", "fr-t1/db1/x1/")).toBe("/");
    });

    it("reads a single-file asset's object and its companion files", () => {
        expect(storedKeyPathInAsset("/fr-t1/x1/scene.usd", "fr-t1/x1/scene.usd")).toBe(
            "/scene.usd"
        );
        expect(storedKeyPathInAsset("/fr-t1/x1/scene.usd/tex/a.png", "fr-t1/x1/scene.usd")).toBe(
            "/tex/a.png"
        );
    });

    it("is null when the location is unknown or does not hold the key", () => {
        expect(storedKeyPathInAsset("/fr-t1/x1/top.obj", null)).toBeNull();
        expect(storedKeyPathInAsset("/fr-t1/x1/top.obj", "")).toBeNull();
        expect(storedKeyPathInAsset("/fr-t1/x10/top.obj", "fr-t1/x1/")).toBeNull();
        expect(storedKeyPathInAsset("/x1/top.obj", "fr-t1/x1/")).toBeNull();
        // The folder's name without its trailing "/" is another key, as the backend answers.
        expect(storedKeyPathInAsset("/fr-t1/db1/x1", "fr-t1/db1/x1/")).toBeNull();
    });
});

describe("dependencyDownloadKey", () => {
    it("names a referenced file by its path in the asset when the location is known", () => {
        // Without the "/", the route reads a path that starts like the location as a full key.
        expect(dependencyDownloadKey("team1/a1/part.usd", "team1/a1/")).toBe("/team1/a1/part.usd");
        expect(dependencyDownloadKey("data/pot.usd", "db1/a1/")).toBe("/data/pot.usd");
    });

    it("names a key with an empty segment by that key, not the key one slash short (#2442)", () => {
        const location = "projects/building-a/";
        const path = pathInAsset("projects/building-a//x", location);
        expect(path).toBe("/x");
        expect(dependencyDownloadKey(path, location)).toBe("//x");
        const file = "projects/model.glb";
        expect(dependencyDownloadKey(pathInAsset("projects/model.glb///x", file), file)).toBe(
            "///x"
        );
    });

    it("[control] sends the name as it is when the location is unknown", () => {
        expect(dependencyDownloadKey("team1/a1/models/a.usd", null)).toBe("team1/a1/models/a.usd");
    });
});

describe("previewPathInAsset", () => {
    it("names a file's preview by its path in the asset, whatever the location key holds", () => {
        expect(previewPathInAsset("/sub/x.glb", "db1/..model/sub/x.glb.previewFile.png")).toBe(
            "/sub/x.glb.previewFile.png"
        );
        expect(previewPathInAsset("/x.glb", "a..b/x.glb.previewFile.jpg")).toBe(
            "/x.glb.previewFile.jpg"
        );
        // A key with an empty segment right after the location ("A1//x") keeps it
        expect(previewPathInAsset("//x", "A1//x.previewFile.png")).toBe("//x.previewFile.png");
        // A file named like a preview has previews of its own
        expect(
            previewPathInAsset("/a.previewFile.b.glb", "A1/a.previewFile.b.glb.previewFile.png")
        ).toBe("/a.previewFile.b.glb.previewFile.png");
        // A preview's extension may itself hold the marker: the marker after the file's key decides (#2504)
        expect(
            previewPathInAsset("/sub/x.glb", "db1/a1/sub/x.glb.previewFile.png.previewFile.webp")
        ).toBe("/sub/x.glb.previewFile.png.previewFile.webp");
        expect(previewPathInAsset("/x.glb", "A1/x.glb.previewFile.previewFile.z")).toBe(
            "/x.glb.previewFile.previewFile.z"
        );
    });

    it("keeps a preview path that is already one", () => {
        expect(previewPathInAsset("/x.glb", "/x.glb.previewFile.png")).toBe(
            "/x.glb.previewFile.png"
        );
    });

    it("[control] answers null for a key that is not the preview of the file at that path", () => {
        expect(previewPathInAsset("/x.glb", "A1/y.glb.previewFile.png")).toBeNull();
        expect(previewPathInAsset("/x.glb", "A1/ax.glb.previewFile.png")).toBeNull();
        expect(previewPathInAsset("/x.glb", "A1/x.glb")).toBeNull();
        expect(previewPathInAsset("x.glb", "A1/x.glb.previewFile.png")).toBeNull();
        expect(previewPathInAsset("/sub/", "A1/sub/.previewFile.png")).toBeNull();
    });
});

describe("readAssetLocationKey", () => {
    beforeEach(() => (fetchAsset as jest.Mock).mockReset());

    it("reads the stored location of the asset, archived records included", async () => {
        (fetchAsset as jest.Mock).mockResolvedValue({ assetLocation: { Key: "team1/db1/a1/" } });
        await expect(readAssetLocationKey("db1", "a1")).resolves.toBe("team1/db1/a1/");
        expect(fetchAsset).toHaveBeenCalledWith({
            databaseId: "db1",
            assetId: "a1",
            showArchived: true,
        });
    });

    it("is null when the record cannot be read or has no location", async () => {
        (fetchAsset as jest.Mock).mockResolvedValueOnce(false);
        await expect(readAssetLocationKey("db1", "a1")).resolves.toBeNull();
        (fetchAsset as jest.Mock).mockResolvedValueOnce({ assetLocation: {} });
        await expect(readAssetLocationKey("db1", "a1")).resolves.toBeNull();
        (fetchAsset as jest.Mock).mockRejectedValueOnce(new Error("network"));
        await expect(readAssetLocationKey("db1", "a1")).resolves.toBeNull();
    });
});
