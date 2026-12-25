/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #3095: without a search engine a database's asset page is this list. When the API answers the
 * database read with 403 or 404, the page shows the search view's no-access message instead of an
 * empty table, so a database the role cannot read does not look like an empty one. The answer is
 * the API's: any other status keeps the list.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import AssetListProviderComponent from "./AssetListProviderComponent";
import {
    fetchAllAssets,
    fetchDatabaseAssets,
    fetchDatabaseWithStatus,
} from "../../../services/APIService";
import Synonyms from "../../../synonyms";

jest.mock("../../../services/APIService", () => ({
    fetchAllAssets: jest.fn(),
    fetchDatabaseAssets: jest.fn(),
    fetchDatabaseWithStatus: jest.fn(),
}));
jest.mock("../../../components/modals/AssetDeleteModal", () => ({
    __esModule: true,
    default: () => null,
}));
jest.mock("../../../components/modals/AssetUnarchiveModal", () => ({
    __esModule: true,
    default: () => null,
}));

const NO_ACCESS = `This ${Synonyms.database} does not exist or your role cannot read it.`;
const ASSET = {
    assetId: "a1",
    assetName: "Readable asset",
    databaseId: "db1",
    description: "d",
    assetType: "glb",
    tags: [],
};

const renderAt = (path: string) =>
    render(
        <MemoryRouter initialEntries={[path]}>
            <Routes>
                <Route path="/assets" element={<AssetListProviderComponent isActive />} />
                <Route
                    path="/databases/:databaseId/assets"
                    element={<AssetListProviderComponent isActive databaseId="db1" />}
                />
            </Routes>
        </MemoryRouter>
    );

describe("AssetListProviderComponent: a database the role cannot read", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        (fetchDatabaseAssets as jest.Mock).mockResolvedValue([]);
        (fetchAllAssets as jest.Mock).mockResolvedValue([ASSET]);
    });

    it.each([403, 404])(
        "shows the no-access message when the database read answers %s",
        async (status) => {
            (fetchDatabaseWithStatus as jest.Mock).mockResolvedValue([
                false,
                "Not Authorized",
                status,
            ]);
            renderAt("/databases/db1/assets");
            expect(await screen.findByText(NO_ACCESS)).toBeInTheDocument();
            expect(screen.getByText("No access")).toBeInTheDocument();
            expect(screen.queryByText(/No assets to display/i)).not.toBeInTheDocument();
            expect(screen.queryByRole("button", { name: /Create/ })).not.toBeInTheDocument();
            expect(fetchDatabaseWithStatus).toHaveBeenCalledWith({ databaseId: "db1" });
        }
    );

    it.each([
        ["the database is readable", [true, { databaseId: "db1" }, 200]],
        ["the read fails for another reason", [false, "Internal error", 500]],
        ["the request was blocked before the API", [false, "Blocked", undefined]],
    ])("keeps the list when %s", async (_case, answer) => {
        (fetchDatabaseWithStatus as jest.Mock).mockResolvedValue(answer);
        (fetchDatabaseAssets as jest.Mock).mockResolvedValue([ASSET]);
        renderAt("/databases/db1/assets");
        expect(await screen.findByText("Readable asset")).toBeInTheDocument();
        await waitFor(() => expect(fetchDatabaseWithStatus).toHaveBeenCalled());
        expect(screen.queryByText(NO_ACCESS)).not.toBeInTheDocument();
    });

    it("does not read a database on the all-assets page", async () => {
        renderAt("/assets");
        expect(await screen.findByText("Readable asset")).toBeInTheDocument();
        expect(fetchDatabaseWithStatus).not.toHaveBeenCalled();
    });
});
