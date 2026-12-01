/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Physna viewer looks a file up by its path in the asset (#2166). The Physna file sync registers a file at
 * `{databaseId}/{assetId}/{path in asset}`; the viewer sent the file's full key, which the route stripped of a
 * leading `{assetId}/` only, so an asset under a base prefix or on the `{databaseId}/{assetId}` layout matched no
 * Physna record. The viewer now reads the key against the asset's stored location.
 */

import React from "react";
import { render, waitFor } from "@testing-library/react";
import PhysnaViewerComponent from "./PhysnaViewerComponent";
import { physnaRelativePath } from "./physnaRelativePath";
import { fetchPhysnaViewerMetadata } from "../../../services/addons/physnaAPIService";
import { fetchAsset } from "../../../services/APIService";

jest.mock("../../../services/addons/physnaAPIService", () => ({
    fetchPhysnaViewerMetadata: jest.fn(),
}));
jest.mock("../../../services/APIService", () => ({ fetchAsset: jest.fn() }));

const requestedPath = async (assetKey: string, location: string | null) => {
    (fetchAsset as jest.Mock).mockResolvedValue(
        location === null ? false : { assetId: "a1", assetLocation: { Key: location } }
    );
    (fetchPhysnaViewerMetadata as jest.Mock).mockResolvedValue([
        true,
        { status: "not_synced", message: "not yet" },
    ]);
    render(
        <PhysnaViewerComponent
            assetId="a1"
            databaseId="db1"
            assetKey={assetKey}
            viewerMode="collapse"
            onViewerModeChange={jest.fn()}
        />
    );
    await waitFor(() => expect(fetchPhysnaViewerMetadata).toHaveBeenCalled());
    return (fetchPhysnaViewerMetadata as jest.Mock).mock.calls[0][0].relativePath;
};

describe("PhysnaViewerComponent: the Physna lookup names the file's path in its asset (#2166)", () => {
    beforeEach(() => jest.clearAllMocks());

    it.each([
        ["under a base prefix", "team1/a1/models/x.glb", "team1/a1/"],
        ["on the {databaseId}/{assetId} layout", "db1/a1/models/x.glb", "db1/a1/"],
        [
            "on the database layout under a base prefix",
            "team1/db1/a1/models/x.glb",
            "team1/db1/a1/",
        ],
    ])("sends the path in the asset %s", async (_label, assetKey, location) => {
        expect(await requestedPath(assetKey, location)).toBe("/models/x.glb");
        expect(fetchAsset).toHaveBeenCalledWith(
            expect.objectContaining({ databaseId: "db1", assetId: "a1" })
        );
    });

    it("sends a single-file asset's own file by its name", async () => {
        expect(await requestedPath("team1/model.glb", "team1/model.glb")).toBe("/model.glb");
    });

    it("[control] sends the full key form at the root of an {assetId} registration", async () => {
        expect(await requestedPath("a1/models/x.glb", "a1/")).toBe("/a1/models/x.glb");
    });

    it("[control] sends the key as it is when the asset's location cannot be read", async () => {
        expect(await requestedPath("team1/a1/models/x.glb", null)).toBe("/team1/a1/models/x.glb");
    });
});

describe("physnaRelativePath", () => {
    it("reads a full key and a path in the asset against the location", () => {
        expect(physnaRelativePath("team1/a1/x.glb", "a1", "team1/a1/")).toBe("/x.glb");
        expect(physnaRelativePath("/models/x.glb", "a1", "team1/a1/")).toBe("/models/x.glb");
        expect(physnaRelativePath("db1/a1/a1/x.glb", "a1", "db1/a1/")).toBe("/a1/x.glb");
    });

    it("keeps a folder named like the asset at the root of an {assetId} registration", () => {
        expect(physnaRelativePath("a1/a1/x.glb", "a1", "a1/")).toBe("/a1/a1/x.glb");
        expect(physnaRelativePath("/models/x.glb", "a1", "/a1/")).toBe("/a1/models/x.glb");
    });

    it("sends the key with a leading slash when the location is unknown", () => {
        expect(physnaRelativePath("team1/a1/x.glb", "a1", null)).toBe("/team1/a1/x.glb");
        expect(physnaRelativePath("/x.glb", "a1", undefined)).toBe("/x.glb");
    });
});
