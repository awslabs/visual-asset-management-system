/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { listAssetFilesPage } from "./assets";

jest.mock("../../../services/APIService", () => ({
    ...jest.requireActual("../../../services/APIService"),
    fetchAssetS3FilesPage: jest.fn(),
}));

const { fetchAssetS3FilesPage } = jest.requireMock("../../../services/APIService");

describe("listAssetFilesPage", () => {
    beforeEach(() => jest.clearAllMocks());

    it("derives the asset-relative path from the full key when the listing is scoped by a prefix", async () => {
        // Scoped by prefix, the API reports relativePath relative to the PREFIX ("/b000.txt"); the key
        // still carries the asset id and the folder, which is what the picker must send.
        fetchAssetS3FilesPage.mockResolvedValue({
            success: true,
            items: [
                { key: "asset1/bulk/b000.txt", relativePath: "/b000.txt", isFolder: false },
                {
                    key: "asset1/bulk/deeper/b001.txt",
                    relativePath: "/deeper/b001.txt",
                    isFolder: false,
                },
            ],
            nextToken: null,
        });
        const [ok, page] = await listAssetFilesPage("db1", "asset1", { prefix: "/bulk/" });
        expect(ok).toBe(true);
        expect((page as any).items.map((f: any) => f.relativePath)).toEqual([
            "/bulk/b000.txt",
            "/bulk/deeper/b001.txt",
        ]);
        expect(fetchAssetS3FilesPage).toHaveBeenCalledWith(
            expect.objectContaining({ prefix: "/bulk/" })
        );
    });

    // The asset's folder is `{assetId}/` only at the root of an `{assetId}` registration (#2087).
    const page = async (prefix: string | undefined, items: Array<[string, string]>) => {
        fetchAssetS3FilesPage.mockResolvedValue({
            success: true,
            items: items.map(([key, relativePath]) => ({ key, relativePath, isFolder: false })),
            nextToken: null,
        });
        const [ok, result] = await listAssetFilesPage("db1", "asset1", prefix ? { prefix } : {});
        expect(ok).toBe(true);
        return (result as any).items.map((f: any) => f.relativePath);
    };

    it("names a folder's files by their path in an asset under a base prefix", async () => {
        expect(
            await page("/models/", [
                ["team1/asset1/models/a.obj", "/a.obj"],
                ["team1/asset1/models/deeper/b.obj", "/deeper/b.obj"],
            ])
        ).toEqual(["/models/a.obj", "/models/deeper/b.obj"]);
    });

    it("names a folder's files by their path in an asset on the {databaseId}/{assetId} layout", async () => {
        expect(
            await page("/models/", [
                ["db1/asset1/models/a.obj", "/a.obj"],
                ["team1/db1/asset1/models/deeper/b.obj", "/deeper/b.obj"],
            ])
        ).toEqual(["/models/a.obj", "/models/deeper/b.obj"]);
    });

    it("reads both forms the listing writes for a folder given without a trailing slash", async () => {
        // Scoped by "models", the key after the folder is "/a.obj" (listed as is) or "X/b.obj"
        // (listed after one "/"); the key tells the two apart.
        expect(
            await page("models", [
                ["team1/asset1/models/a.obj", "/a.obj"],
                ["db1/asset1/modelsX/b.obj", "/X/b.obj"],
            ])
        ).toEqual(["/models/a.obj", "/modelsX/b.obj"]);
    });

    it("keeps an unscoped path whose database is named like the asset", async () => {
        // A direct write `teamA/teamA/f.glb` on the database layout makes asset teamA in database teamA.
        fetchAssetS3FilesPage.mockResolvedValue({
            success: true,
            items: [{ key: "teamA/teamA/models/f.glb", relativePath: "/models/f.glb" }],
            nextToken: null,
        });
        const [ok, result] = await listAssetFilesPage("teamA", "teamA");
        expect(ok).toBe(true);
        expect((result as any).items.map((f: any) => f.relativePath)).toEqual(["/models/f.glb"]);
    });

    it("[control] keeps an unscoped path under a base prefix and on the database layout", async () => {
        expect(
            await page(undefined, [
                ["team1/asset1/models/a.obj", "/models/a.obj"],
                ["db1/asset1/b.obj", "/b.obj"],
            ])
        ).toEqual(["/models/a.obj", "/b.obj"]);
    });

    it("[control] keeps the listed path of a single-file asset's companion files", async () => {
        // A single-file location lists paths in the asset whatever the folder filter.
        expect(await page("/x/", [["team1/asset1/model.glb/x/y.png", "/x/y.png"]])).toEqual([
            "/x/y.png",
        ]);
    });

    it("keeps an unscoped listing's relativePath and drops folders and the asset root", async () => {
        fetchAssetS3FilesPage.mockResolvedValue({
            success: true,
            items: [
                { key: "asset1/a1.txt", relativePath: "/a1.txt", isFolder: false },
                { key: "asset1/docs/", relativePath: "/docs/", isFolder: true },
                { key: "asset1/", relativePath: "/", isFolder: false },
                { key: "other/x.txt", relativePath: "x.txt", isFolder: false },
            ],
            nextToken: "t2",
        });
        const [ok, page] = await listAssetFilesPage("db1", "asset1");
        expect(ok).toBe(true);
        expect((page as any).items.map((f: any) => f.relativePath)).toEqual(["/a1.txt", "/x.txt"]);
        expect((page as any).nextToken).toBe("t2");
    });
});
