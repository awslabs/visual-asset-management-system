/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The search container hands the page's asset action reasons to the card view as it does to the
 * table view, so Create Asset and Delete Selected follow the same route decision in every view (#943).
 */
import React from "react";
import { render, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ModernSearchContainer from "./ModernSearchContainer";

const mockExecuteSearch = jest.fn();
const mockCardViewProps: any[] = [];
const mockListViewProps: any[] = [];

jest.mock("../../services/appCache", () => ({
    appCache: { getItem: () => ({ featuresEnabled: [] }) },
}));
jest.mock("./hooks/useSearchAPI", () => ({
    useSearchAPI: () => ({ executeSearch: mockExecuteSearch }),
}));
jest.mock("../../visualizerPlugin", () => ({
    initializePluginRegistry: () => Promise.resolve(),
}));
jest.mock("./SearchLayout", () => ({
    SearchTopBar: () => null,
    SearchSidebar: () => null,
}));
jest.mock("./SearchResults/CardView", () => ({
    __esModule: true,
    default: (props: any) => {
        mockCardViewProps.push(props);
        return null;
    },
}));
jest.mock("./SearchPageMapView", () => ({ __esModule: true, default: () => null }));
jest.mock("./SearchNotifications/ToastManager", () => ({ __esModule: true, default: () => null }));
jest.mock("../../pages/ListPage", () => ({ __esModule: true, default: () => null }));
jest.mock("../../services/APIService", () => ({
    fetchAllAssets: jest.fn(),
    fetchDatabaseAssets: jest.fn(),
}));
jest.mock("./SearchPageListView", () => ({
    __esModule: true,
    default: (props: any) => {
        mockListViewProps.push(props);
        return null;
    },
}));

const REASONS = {
    create: "Your role does not allow creating assets in this database.",
    delete: "Your role does not allow archiving or deleting assets.",
    permanentDelete: "Your role does not allow permanently deleting assets.",
    unarchive: "Your role does not allow unarchiving assets.",
};

beforeEach(() => {
    jest.clearAllMocks();
    mockCardViewProps.length = 0;
    mockListViewProps.length = 0;
    mockExecuteSearch.mockResolvedValue({ hits: { hits: [], total: { value: 0 } } });
    jest.spyOn(console, "log").mockImplementation(() => undefined);
});

afterEach(() => jest.restoreAllMocks());

describe("ModernSearchContainer card view actions", () => {
    it("passes the asset action reasons to the card view", async () => {
        render(
            <MemoryRouter>
                <ModernSearchContainer
                    mode="full"
                    allowedViews={["card"]}
                    assetActionDisabledReasons={REASONS}
                />
            </MemoryRouter>
        );
        await waitFor(() => expect(mockCardViewProps.length).toBeGreaterThan(0));
        const last = mockCardViewProps[mockCardViewProps.length - 1];
        expect(last.assetActionDisabledReasons).toEqual(REASONS);
        expect(typeof last.onCreateAsset).toBe("function");
        expect(mockListViewProps).toHaveLength(0);
    });

    it("passes the same reasons to the table view (control)", async () => {
        render(
            <MemoryRouter>
                <ModernSearchContainer
                    mode="full"
                    allowedViews={["table"]}
                    assetActionDisabledReasons={REASONS}
                />
            </MemoryRouter>
        );
        await waitFor(() => expect(mockListViewProps.length).toBeGreaterThan(0));
        expect(mockListViewProps[mockListViewProps.length - 1].assetActionDisabledReasons).toEqual(
            REASONS
        );
    });
});
