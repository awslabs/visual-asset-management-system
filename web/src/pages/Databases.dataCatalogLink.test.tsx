/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Databases list links to a database's Data Catalog page, beneath the name next to Compliance,
 * for a row whose API record allows the add-on's capability, while the add-on is on, and only when
 * the allowed-routes listing allows the page's schema route for that database.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import * as APIService from "../services/APIService";
import Databases from "./Databases";
import { __resetCache } from "../features/orchestration/permissions/useAllowedRoutes";
import {
    ADMIN_ROUTES,
    allowedRoutesResponse,
} from "../features/orchestration/permissions/templateRoleRoutes.testdata";
import {
    DATA_CATALOG_API_ROUTES,
    DATA_CATALOG_CAPABILITY_ID,
} from "../addons/assetDataCatalog/constants";

let mockFeatures: string[] = [];
jest.mock("../services/APIService", () => ({
    fetchAllDatabases: jest.fn(),
    fetchAllowedApiRoutes: jest.fn(),
}));
jest.mock("../services/appCache", () => ({
    appCache: { getItem: () => ({ featuresEnabled: mockFeatures }) },
}));
jest.mock("../components/createupdate/CreateDatabase", () => ({
    __esModule: true,
    default: () => null,
}));
jest.mock("../components/metadataV2/MetadataContainer", () => ({ MetadataContainer: () => null }));
jest.mock("../components/search/SearchResults/DatabaseMapThumbnail", () => ({
    __esModule: true,
    default: () => null,
}));

const mockFetchAllDatabases = APIService.fetchAllDatabases as jest.Mock;
const mockFetchAllowedApiRoutes = APIService.fetchAllowedApiRoutes as jest.Mock;
const SCHEMA_ROUTE = {
    path: DATA_CATALOG_API_ROUTES.databaseSchema,
    methods: ["GET"],
    category: "test",
};

const show = async (routes = [...ADMIN_ROUTES, SCHEMA_ROUTE]) => {
    mockFetchAllowedApiRoutes.mockResolvedValue(allowedRoutesResponse(routes));
    render(
        <MemoryRouter>
            <Databases />
        </MemoryRouter>
    );
    await waitFor(() => expect(screen.getByText("allowed")).toBeInTheDocument());
    // The row permissions resolve after the list.
    await waitFor(() => expect(mockFetchAllowedApiRoutes).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 50));
};

describe("Databases list: Data Catalog link", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        mockFeatures = ["ASSET_DATA_CATALOG_ADDON"];
        mockFetchAllDatabases.mockResolvedValue([
            { databaseId: "allowed", allowedAssetCapabilities: [DATA_CATALOG_CAPABILITY_ID] },
            { databaseId: "other", allowedAssetCapabilities: [] },
        ]);
    });

    it("shows the link, titled like its page, only for the row that allows the capability", async () => {
        await show();
        const links = await screen.findAllByRole("link", { name: "Data Catalog" });
        expect(links).toHaveLength(1);
        expect(links[0]).toHaveAttribute("href", "#/databases/allowed/data-catalog");
    });

    it("is absent when the add-on is off", async () => {
        mockFeatures = [];
        await show();
        expect(screen.queryByRole("link", { name: "Data Catalog" })).toBeNull();
    });

    it("is absent for a role the listing gives no schema route", async () => {
        await show(ADMIN_ROUTES);
        expect(screen.queryByRole("link", { name: "Data Catalog" })).toBeNull();
    });
});
