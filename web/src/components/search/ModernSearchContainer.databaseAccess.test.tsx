/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The assets page of one database asks the API whether the role may read that database. When the API
 * refuses (403) or has no such database (404) the page shows one generic no-access message in place
 * of the results, not "No matches" with a Clear filter action (#1300). The decision is the API's.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import ModernSearchContainer from "./ModernSearchContainer";
import { appCache } from "../../services/appCache";
import { fetchDatabaseWithStatus, searchAssets } from "../../services/APIService";
import Synonyms from "../../synonyms";

jest.mock("../../services/appCache", () => ({ appCache: { getItem: jest.fn() } }));
jest.mock("../../services/APIService", () => ({
    searchAssets: jest.fn(),
    searchAssetsSimple: jest.fn(),
    fetchSearchMappings: jest.fn(),
    searchNlp: jest.fn(),
    fetchDatabaseWithStatus: jest.fn(),
    fetchAllDatabases: jest.fn().mockResolvedValue([{ databaseId: "db-a" }]),
    fetchTags: jest.fn().mockResolvedValue([]),
    fetchtagTypes: jest.fn().mockResolvedValue([]),
    fetchAsset: jest.fn(),
    fetchFileInfo: jest.fn(),
    downloadAsset: jest.fn(),
}));
jest.mock("../../visualizerPlugin", () => ({
    initializePluginRegistry: jest.fn().mockResolvedValue(undefined),
}));
jest.mock("../../visualizerPlugin/core/PluginRegistry", () => ({
    PluginRegistry: {
        getInstance: () => ({
            isInitialized: () => true,
            initialize: jest.fn().mockResolvedValue(undefined),
            getCompatibleViewers: () => [],
        }),
    },
    getFileExtension: (filename: string) => filename.slice(filename.lastIndexOf(".")).toLowerCase(),
    getFileExtensions: () => [],
}));
jest.mock("./SearchPageMapView", () => ({ __esModule: true, default: () => null }));
jest.mock("./SearchLayout/GeoFilterMapSelector", () => ({ __esModule: true, default: () => null }));
jest.mock("./SearchResults/MapThumbnail", () => ({ __esModule: true, default: () => null }));
jest.mock("../filemanager/modals/FileViewerModal", () => ({
    __esModule: true,
    default: () => null,
}));
jest.mock("../filemanager/modals/AssetPreviewModal", () => ({
    __esModule: true,
    default: () => null,
}));
jest.mock("../modals/AssetDeleteModal", () => ({ __esModule: true, default: () => null }));
jest.mock("../modals/AssetUnarchiveModal", () => ({ __esModule: true, default: () => null }));

jest.setTimeout(20000);

const emptyAnswer = {
    hits: { total: { value: 0, relation: "eq" }, hits: [] },
    aggregations: {},
    aggregationTotal: 0,
};

const renderForDatabase = () =>
    render(
        <MemoryRouter initialEntries={["/databases/db-x/assets"]}>
            <Routes>
                <Route
                    path="/databases/:databaseId/assets"
                    element={<ModernSearchContainer mode="full" />}
                />
            </Routes>
        </MemoryRouter>
    );

const NO_ACCESS = `This ${Synonyms.database} does not exist or your role cannot read it.`;

describe("ModernSearchContainer for a database the role cannot read", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        document.cookie = "vams-search-preferences=; expires=Thu, 01 Jan 1970 00:00:00 UTC; path=/";
        (appCache.getItem as jest.Mock).mockReturnValue({ featuresEnabled: [] });
        (searchAssets as jest.Mock).mockResolvedValue([true, emptyAnswer]);
    });

    it.each([403, 404])(
        "shows the no-access message and no Clear filter for a %s",
        async (status) => {
            (fetchDatabaseWithStatus as jest.Mock).mockResolvedValue([false, "refused", status]);
            renderForDatabase();
            expect(await screen.findByText(NO_ACCESS)).toBeInTheDocument();
            expect(screen.queryByRole("button", { name: "Clear filter" })).toBeNull();
            expect(screen.queryByText("No matches")).toBeNull();
        }
    );

    it("keeps the results for a readable database", async () => {
        (fetchDatabaseWithStatus as jest.Mock).mockResolvedValue([true, { databaseId: "db-x" }]);
        renderForDatabase();
        await waitFor(() => expect(fetchDatabaseWithStatus).toHaveBeenCalled());
        await screen.findByText("No matches");
        expect(screen.queryByText(NO_ACCESS)).toBeNull();
    });

    it("keeps the results when the read fails for another reason", async () => {
        (fetchDatabaseWithStatus as jest.Mock).mockResolvedValue([false, "busy", 500]);
        renderForDatabase();
        await screen.findByText("No matches");
        expect(screen.queryByText(NO_ACCESS)).toBeNull();
    });
});
