/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Downloading an asset version opens the download page with every file named by its path in the
 * asset with its leading "/", the form the download page sends to the API (#2210). A snapshot stores
 * the path without its "/"; the page reads "x" and "/x" alike and keeps "//x" whole.
 */

import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import * as AssetVersionService from "../../../../services/AssetVersionService";
import { AssetVersionContext } from "../AssetVersionManager";
import { AssetVersionList } from "./AssetVersionList";

jest.mock("../../../../services/AssetVersionService", () => ({
    fetchAssetVersion: jest.fn(),
    unarchiveAssetVersion: jest.fn(),
}));
jest.mock("../../../../services/APIService", () => ({ fetchAssetS3Files: jest.fn() }));
jest.mock("./FileVersionsList", () => ({ FileVersionsList: () => null }));
jest.mock("../AssetVersionComparison", () => ({
    __esModule: true,
    default: () => null,
    AssetVersionComparison: () => null,
    EnhancedAssetVersionComparison: () => null,
}));

const version = {
    Version: "2",
    DateModified: "2026-01-02T00:00:00Z",
    Comment: "second",
    description: "",
    specifiedPipelines: [],
    createdBy: "user",
    isCurrent: true,
    isArchived: false,
    fileCount: 3,
};

function DownloadPageProbe() {
    const location = useLocation();
    return <pre data-testid="download-state">{JSON.stringify(location.state)}</pre>;
}

function renderList() {
    const noop = () => undefined;
    const value: any = {
        loading: false,
        error: null,
        versions: [version],
        selectedVersion: null,
        selectedVersionDetails: null,
        totalVersions: 1,
        currentPage: 1,
        pageSize: 5,
        setCurrentPage: noop,
        setPageSize: noop,
        setSelectedVersion: noop,
        compareMode: false,
        setCompareMode: noop,
        versionToCompare: null,
        setVersionToCompare: noop,
        versionsForComparison: [],
        handleVersionSelectionForComparison: noop,
        filterText: "",
        setFilterText: noop,
        sortingColumn: { sortingField: "dateModified", isDescending: true },
        setSortingColumn: noop,
        showComparisonOptions: false,
        comparisonType: "two-versions",
        showArchivedVersions: false,
        setShowArchivedVersions: noop,
    };
    render(
        <MemoryRouter initialEntries={["/databases/db1/assets/..model"]}>
            <Routes>
                <Route
                    path="/databases/:databaseId/assets/:assetId"
                    element={
                        <AssetVersionContext.Provider value={value}>
                            <AssetVersionList
                                onRevertVersion={noop}
                                onVersionSelect={noop}
                                onEditVersion={noop}
                                onArchiveVersion={noop}
                            />
                        </AssetVersionContext.Provider>
                    }
                />
                <Route
                    path="/databases/:databaseId/assets/:assetId/download"
                    element={<DownloadPageProbe />}
                />
            </Routes>
        </MemoryRouter>
    );
}

describe("downloading an asset version", () => {
    it("names every file by its path in the asset", async () => {
        (AssetVersionService.fetchAssetVersion as jest.Mock).mockResolvedValue([
            true,
            {
                files: [
                    { relativeKey: "sub/a.glb", size: 1, versionId: "va" },
                    { relativeKey: "/b.glb", size: 1, versionId: "vb" },
                    { relativeKey: "//c.glb", size: 1, versionId: "vc" },
                ],
            },
        ]);
        renderList();

        fireEvent.click(screen.getByRole("button", { name: /^Download 3 / }));
        const confirm = await screen.findAllByRole("button", { name: "Download" });
        await waitFor(() => expect(confirm[confirm.length - 1]).toBeEnabled());
        fireEvent.click(confirm[confirm.length - 1]);

        const state = JSON.parse((await screen.findByTestId("download-state")).textContent ?? "");
        const files = state.fileTree.subTree;
        expect(files.map((f: any) => f.relativePath)).toEqual(["/sub/a.glb", "/b.glb", "//c.glb"]);
        expect(files.map((f: any) => f.keyPrefix)).toEqual(["/sub/a.glb", "/b.glb", "//c.glb"]);
    });
});
