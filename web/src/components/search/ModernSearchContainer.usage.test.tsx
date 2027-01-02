/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Favorites and usage in the search page (#3103): the request carries includeMetrics and
 * favoritesOnly, a failed favorites search (500) is reported as a failed search and never as no
 * results, a 404 (usage switch off) drops the controls and searches again without the filter, and the
 * controls are absent with the switch off.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import ModernSearchContainer from "./ModernSearchContainer";
import { appCache } from "../../services/appCache";
import { searchAssets } from "../../services/APIService";

jest.mock("../../services/appCache", () => ({ appCache: { getItem: jest.fn() } }));
jest.mock("../../services/APIService", () => ({
    searchAssets: jest.fn(),
    searchAssetsSimple: jest.fn(),
    fetchSearchMappings: jest.fn(),
    searchNlp: jest.fn(),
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
jest.mock("../../features/orchestration/components/ToastProvider", () => ({
    useToast: () => ({ error: jest.fn() }),
}));

const keywordRows = {
    hits: {
        total: { value: 1, relation: "eq" },
        hits: [
            {
                _id: "k1",
                _score: 1,
                _index_type: "asset",
                isFavorite: false,
                _source: { str_databaseid: "db-a", str_assetid: "k1", str_assetname: "Alpha" },
            },
        ],
    },
    aggregations: {},
    aggregationTotal: 1,
};

const clearPreferenceCookie = () => {
    document.cookie = "vams-search-preferences=; expires=Thu, 01 Jan 1970 00:00:00 UTC; path=/";
};

const renderContainer = () =>
    render(
        <MemoryRouter>
            <ModernSearchContainer mode="full" />
        </MemoryRouter>
    );

const toasts = (container: HTMLElement) =>
    createWrapper(container)
        .findFlashbar()
        ?.findItems()
        .map((item) => ({
            header: item.findHeader()?.getElement().textContent,
            content: item.findContent()?.getElement().textContent,
        })) ?? [];

jest.setTimeout(20000);

const lastBody = () => {
    const calls = (searchAssets as jest.Mock).mock.calls;
    return calls[calls.length - 1][0];
};

describe("ModernSearchContainer favorites and usage", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        clearPreferenceCookie();
        (appCache.getItem as jest.Mock).mockReturnValue({
            featuresEnabled: ["VECTORSEARCH", "USAGEMETRICS"],
        });
        (searchAssets as jest.Mock).mockResolvedValue([true, keywordRows]);
    });

    it("asks for the star on asset hits and offers the star column and Total Downloads", async () => {
        renderContainer();
        await screen.findByText("Alpha");
        expect(lastBody().includeMetrics).toBe(true);
        expect(lastBody().favoritesOnly).toBeUndefined();
        expect(screen.getByRole("columnheader", { name: /^Favorite/ })).toBeInTheDocument();
        expect(screen.getByRole("columnheader", { name: /Total Downloads/ })).toBeInTheDocument();
        expect(
            screen.getByRole("button", { name: "Add Alpha to your favorites" })
        ).toBeInTheDocument();
    });

    it("Favorites only sends favoritesOnly and the search runs again", async () => {
        renderContainer();
        await screen.findByText("Alpha");
        await userEvent.click(await screen.findByRole("checkbox", { name: /Favorites only/ }));
        await waitFor(() => expect(lastBody().favoritesOnly).toBe(true));
        expect(lastBody().from).toBe(0);
    });

    it("reports a failed favorites search as failed, not as no results", async () => {
        const { container } = renderContainer();
        await screen.findByText("Alpha");
        (searchAssets as jest.Mock).mockResolvedValue([false, "Internal server error", 500]);
        await userEvent.click(await screen.findByRole("checkbox", { name: /Favorites only/ }));
        await waitFor(() =>
            expect(toasts(container)).toContainEqual({
                header: "Search failed",
                content: "Internal server error",
            })
        );
        expect(screen.queryByText(/None of your favorite/)).toBeNull();
        // A failure is not a switch-off: the control stays.
        expect(screen.getByRole("checkbox", { name: /Favorites only/ })).toBeInTheDocument();
    });

    it("drops the controls and searches again without the filter on a 404", async () => {
        renderContainer();
        await screen.findByText("Alpha");
        (searchAssets as jest.Mock).mockImplementation(async (body: any) =>
            body.favoritesOnly ? [false, "Not found", 404] : [true, keywordRows]
        );
        await userEvent.click(await screen.findByRole("checkbox", { name: /Favorites only/ }));
        await waitFor(() =>
            expect(screen.queryByRole("checkbox", { name: /Favorites only/ })).toBeNull()
        );
        expect(lastBody().favoritesOnly).toBeUndefined();
        expect(lastBody().includeMetrics).toBeUndefined();
        expect(screen.queryByRole("columnheader", { name: /^Favorite/ })).toBeNull();
        expect(screen.getByText("Alpha")).toBeInTheDocument();
    });

    it("shows none of it, and asks for no metrics, with the switch off", async () => {
        (appCache.getItem as jest.Mock).mockReturnValue({ featuresEnabled: ["VECTORSEARCH"] });
        renderContainer();
        await screen.findByText("Alpha");
        expect(lastBody().includeMetrics).toBeUndefined();
        expect(screen.queryByRole("checkbox", { name: /Favorites only/ })).toBeNull();
        expect(screen.queryByRole("columnheader", { name: /^Favorite/ })).toBeNull();
        expect(screen.queryByRole("columnheader", { name: /Total Downloads/ })).toBeNull();
    });
});
