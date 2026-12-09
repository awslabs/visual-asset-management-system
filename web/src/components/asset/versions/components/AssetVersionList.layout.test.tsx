/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The version table wraps its other columns and pins the Actions column as its last column, so a
 * long comment cannot push a row's third button (Revert or Unarchive) past the table's right edge.
 */

import React from "react";
import { render } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { AssetVersionContext } from "../AssetVersionManager";
import { AssetVersionList } from "./AssetVersionList";
import { ArchivedAssetContext } from "../../../../context/ArchivedAssetContext";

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

const mockTableProps: any[] = [];
jest.mock("@cloudscape-design/components/table", () => {
    const StandIn = (props: any) => {
        mockTableProps.push(props);
        return null;
    };
    return { __esModule: true, default: StandIn };
});

const version = {
    Version: "0",
    DateModified: "2026-01-02T00:00:00Z",
    Comment: "Initial asset creation - Version 0 (No Files, No Metadata)",
    description: "",
    specifiedPipelines: [],
    createdBy: "user",
    isCurrent: false,
    isArchived: false,
    fileCount: 1,
};

function renderList(assetArchived: boolean) {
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
        refreshVersions: noop,
    };
    render(
        <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
            <Routes>
                <Route
                    path="/databases/:databaseId/assets/:assetId"
                    element={
                        <ArchivedAssetContext.Provider value={assetArchived}>
                            <AssetVersionContext.Provider value={value}>
                                <AssetVersionList
                                    onRevertVersion={noop}
                                    onVersionSelect={noop}
                                    onEditVersion={noop}
                                    onArchiveVersion={noop}
                                />
                            </AssetVersionContext.Provider>
                        </ArchivedAssetContext.Provider>
                    }
                />
            </Routes>
        </MemoryRouter>
    );
    return mockTableProps[mockTableProps.length - 1];
}

beforeEach(() => {
    mockTableProps.length = 0;
    jest.spyOn(console, "log").mockImplementation(() => undefined);
});

afterEach(() => jest.restoreAllMocks());

describe("the version table keeps each row's actions on screen", () => {
    it("wraps the other columns and pins the Actions column as the last column", () => {
        const props = renderList(false);

        expect(props.wrapLines).toBe(true);
        expect(props.stickyColumns).toEqual({ first: 0, last: 1 });
        const ids = props.columnDefinitions.map((column: any) => column.id);
        expect(ids[ids.length - 1]).toBe("actions");
    });

    it("keeps the wrapping Comment column wide enough to read, so a narrow window scrolls", () => {
        const props = renderList(false);

        const comment = props.columnDefinitions.find((column: any) => column.id === "comment");
        expect(comment.minWidth).toBeGreaterThanOrEqual(200);
        expect(comment.minWidth).toBeLessThanOrEqual(240);
    });

    it("pins no column on an archived asset, whose table has no Actions column", () => {
        const props = renderList(true);

        expect(props.columnDefinitions.map((column: any) => column.id)).not.toContain("actions");
        expect(props.stickyColumns).toBeUndefined();
    });
});
