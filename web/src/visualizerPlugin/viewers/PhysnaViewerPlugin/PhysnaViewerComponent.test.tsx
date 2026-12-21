/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Physna viewer looks a file up by its path in the asset (#2166). The Physna file sync registers a file at
 * `{databaseId}/{assetId}/{path in asset}`; the viewer reads the file's key against the asset's stored location
 * and sends only that path, which the route takes as it is. When the location cannot be read the viewer says so
 * and sends nothing.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import PhysnaViewerComponent, { PHYSNA_LOCATION_UNREADABLE_MESSAGE } from "./PhysnaViewerComponent";
import { physnaRelativePath } from "./physnaRelativePath";
import { fetchPhysnaViewerMetadata } from "../../../services/addons/physnaAPIService";
import { fetchAsset } from "../../../services/APIService";

jest.mock("../../../services/addons/physnaAPIService", () => ({
    fetchPhysnaViewerMetadata: jest.fn(),
}));
jest.mock("../../../services/APIService", () => ({ fetchAsset: jest.fn() }));

const renderViewer = (assetKey: string, location: string | null) => {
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
};

const requestedPath = async (assetKey: string, location: string) => {
    renderViewer(assetKey, location);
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
        ["at the root of an {assetId} registration", "a1/models/x.glb", "a1/"],
    ])("sends the path in the asset %s", async (_label, assetKey, location) => {
        expect(await requestedPath(assetKey, location)).toBe("/models/x.glb");
        expect(fetchAsset).toHaveBeenCalledWith(
            expect.objectContaining({ databaseId: "db1", assetId: "a1" })
        );
    });

    it("sends a path that repeats the asset's own folders as it is", async () => {
        expect(await requestedPath("db1/a1/db1/a1/x.glb", "db1/a1/")).toBe("/db1/a1/x.glb");
    });

    it("sends a folder named like the asset at the root of an {assetId} registration", async () => {
        expect(await requestedPath("a1/a1/x.glb", "a1/")).toBe("/a1/x.glb");
    });

    it("sends a single-file asset's own file by its name", async () => {
        expect(await requestedPath("team1/model.glb", "team1/model.glb")).toBe("/model.glb");
    });

    it("says it cannot read the asset's location and sends no lookup", async () => {
        renderViewer("team1/a1/models/x.glb", null);
        expect(await screen.findByText(PHYSNA_LOCATION_UNREADABLE_MESSAGE)).toBeInTheDocument();
        expect(fetchPhysnaViewerMetadata).not.toHaveBeenCalled();
    });
});

describe("physnaRelativePath", () => {
    it("reads a full key and a path in the asset against the location", () => {
        expect(physnaRelativePath("team1/a1/x.glb", "team1/a1/")).toBe("/x.glb");
        expect(physnaRelativePath("/models/x.glb", "team1/a1/")).toBe("/models/x.glb");
        expect(physnaRelativePath("db1/a1/a1/x.glb", "db1/a1/")).toBe("/a1/x.glb");
        expect(physnaRelativePath("a1/a1/x.glb", "a1/")).toBe("/a1/x.glb");
    });

    it("gives no path when the location is unknown", () => {
        expect(physnaRelativePath("team1/a1/x.glb", null)).toBeNull();
        expect(physnaRelativePath("/x.glb", undefined)).toBeNull();
    });
});
