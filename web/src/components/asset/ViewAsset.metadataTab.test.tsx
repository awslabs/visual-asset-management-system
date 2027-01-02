/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset Metadata belongs to the File Manager tab: it shows there, is hidden on every other tab
 * (but stays mounted, so unsaved edits survive), and a `?tab=` deep link to another tab hides it
 * from the first render.
 */

import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import * as APIService from "../../services/APIService";
import ViewAsset from "./ViewAsset";
import { __resetCache } from "../../features/orchestration/permissions/useAllowedRoutes";
import {
    ADMIN_ROUTES,
    allowedRoutesResponse,
} from "../../features/orchestration/permissions/templateRoleRoutes.testdata";

jest.mock("../../services/APIService", () => ({
    fetchAssetWithStatus: jest.fn(),
    fetchAssetLinks: jest.fn(() => Promise.resolve({})),
    fetchtagTypes: jest.fn(() => Promise.resolve([])),
    fetchAllowedApiRoutes: jest.fn(),
}));
jest.mock("../../services/AssetVersionService", () => ({
    fetchAllAssetVersions: jest.fn(() => Promise.resolve([true, { versions: [] }])),
}));
jest.mock("../../pages/AssetUpload/AssetUpload", () => ({ AssetDetail: {} }));
jest.mock("./AssetDetailsPane", () => ({ __esModule: true, default: () => null }));
jest.mock("./TabbedContainer", () => ({
    __esModule: true,
    default: function MockTabbedContainer(props: any) {
        const { useEffect: useEff } = jest.requireActual("react");
        useEff(() => {
            props.onActiveTabChange?.(props.requestedTabId || "file-manager");
            // eslint-disable-next-line react-hooks/exhaustive-deps
        }, []);
        return (
            <>
                <button type="button" onClick={() => props.onActiveTabChange("comments")}>
                    pick comments
                </button>
                <button type="button" onClick={() => props.onActiveTabChange("file-manager")}>
                    pick file manager
                </button>
            </>
        );
    },
}));
let mockMetadataMounts = 0;
jest.mock("../metadataV2", () => ({
    MetadataContainer: function MockMetadata() {
        const { useEffect: useEff } = jest.requireActual("react");
        useEff(() => {
            mockMetadataMounts += 1;
        }, []);
        return <div>metadata editor</div>;
    },
}));
jest.mock("../modals/AssetDeleteModal", () => ({ __esModule: true, default: () => null }));
jest.mock("../createupdate/UpdateAsset", () => ({ UpdateAsset: () => null }));

function renderAt(url: string) {
    render(
        <MemoryRouter initialEntries={[url]}>
            <Routes>
                <Route path="/databases/:databaseId/assets/:assetId" element={<ViewAsset />} />
            </Routes>
        </MemoryRouter>
    );
}

describe("Asset Metadata follows the File Manager tab", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        mockMetadataMounts = 0;
        (APIService.fetchAllowedApiRoutes as jest.Mock).mockResolvedValue(
            allowedRoutesResponse(ADMIN_ROUTES)
        );
        (APIService.fetchAssetWithStatus as jest.Mock).mockResolvedValue([
            true,
            { assetId: "a1", assetName: "Bracket", databaseId: "db1" },
        ]);
    });

    it("shows the metadata on the default tab and hides it on Comments without unmounting it", async () => {
        renderAt("/databases/db1/assets/a1");
        const section = await screen.findByTestId("asset-metadata-section");
        expect(section).toBeVisible();

        fireEvent.click(screen.getByRole("button", { name: "pick comments" }));
        await waitFor(() => expect(section).not.toBeVisible());
        expect(screen.getByText("metadata editor")).toBeInTheDocument();

        fireEvent.click(screen.getByRole("button", { name: "pick file manager" }));
        await waitFor(() => expect(section).toBeVisible());
        expect(mockMetadataMounts).toBe(1);
    });

    it("hides the metadata for a ?tab= deep link to another tab", async () => {
        renderAt("/databases/db1/assets/a1?tab=comments");
        const section = await screen.findByTestId("asset-metadata-section");
        expect(section).not.toBeVisible();
    });
});
