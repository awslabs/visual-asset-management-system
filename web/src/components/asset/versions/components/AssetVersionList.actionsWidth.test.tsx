/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Versions table's Actions column has a minimum width (#1242). Without one it took what the
 * other columns left, which broke the button labels inside their words.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { AssetVersionContext } from "../AssetVersionManager";
import { AssetVersionList } from "./AssetVersionList";

jest.mock("../../../../services/AssetVersionService", () => ({
    fetchAssetVersion: jest.fn(),
    unarchiveAssetVersion: jest.fn(),
}));
jest.mock("../../../../services/APIService", () => ({ fetchAssetS3Files: jest.fn() }));
// The version context lives in AssetVersionManager, whose file list and comparison view load the
// viewer registry; neither is rendered here.
jest.mock("./FileVersionsList", () => ({ FileVersionsList: () => null }));
jest.mock("../AssetVersionComparison", () => ({
    __esModule: true,
    default: () => null,
    AssetVersionComparison: () => null,
    EnhancedAssetVersionComparison: () => null,
}));

const version = (Version: string, extra: Record<string, unknown> = {}) => ({
    Version,
    DateModified: "2026-01-02T00:00:00Z",
    Comment: `version ${Version}`,
    description: "",
    specifiedPipelines: [],
    createdBy: "user",
    isCurrent: false,
    isArchived: false,
    fileCount: 1,
    ...extra,
});

const VERSIONS = [version("3", { isCurrent: true }), version("2", { versionAlias: "beta" })];

function renderList(selectedVersion: unknown = null) {
    const noop = () => undefined;
    const value: any = {
        loading: false,
        error: null,
        versions: VERSIONS,
        selectedVersion,
        selectedVersionDetails: null,
        totalVersions: VERSIONS.length,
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
        refreshVersions: noop,
    };
    return render(
        <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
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
            </Routes>
        </MemoryRouter>
    );
}

describe("the Versions table's Actions column width (#1242)", () => {
    it("gives the Actions column a minimum width", () => {
        const { container } = renderList();
        const header = Array.from(container.querySelectorAll("thead th")).find(
            (th) => (th.textContent || "").trim() === "Actions"
        ) as HTMLElement;
        expect(header).toBeDefined();
        expect(parseInt(header.style.minWidth, 10)).toBeGreaterThanOrEqual(420);
    });
});
