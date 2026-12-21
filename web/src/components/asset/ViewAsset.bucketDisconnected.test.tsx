/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * An asset on a disconnected bucket registration (#1769): the API answers `bucketStatus: "disconnected"`
 * and every action that needs the bucket answers 409. The page shows a warning alert, offers no Delete
 * or Unarchive, and leaves the records editor as the role's permissions allow it. The details pane and
 * the metadata editor are stubbed to record what the page hands them. The state is read from the API's
 * answer, not derived from a role.
 */

import React from "react";
import { render, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import * as APIService from "../../services/APIService";
import * as AssetVersionService from "../../services/AssetVersionService";
import ViewAsset from "./ViewAsset";
import { __resetCache } from "../../features/orchestration/permissions/useAllowedRoutes";
import {
    PERMISSIONS_FAILED_REASON,
    PERMISSIONS_LOADING_REASON,
} from "../../features/orchestration/permissions/routeDisabledReason";
import {
    ADMIN_ROUTES,
    DATABASE_READONLY_ROUTES,
    DATABASE_USER_ROUTES,
    allowedRoutesResponse,
} from "../../features/orchestration/permissions/templateRoleRoutes.testdata";
import Synonyms from "../../synonyms";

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

const mockPaneProps: any[] = [];
jest.mock("./AssetDetailsPane", () => ({
    __esModule: true,
    default: (props: any) => {
        mockPaneProps.push(props);
        return null;
    },
}));
const mockMetadataProps: any[] = [];
jest.mock("../metadataV2", () => ({
    MetadataContainer: (props: any) => {
        mockMetadataProps.push(props);
        return null;
    },
}));
jest.mock("./TabbedContainer", () => ({ __esModule: true, default: () => null }));
const mockDeleteModalProps: any[] = [];
jest.mock("../modals/AssetDeleteModal", () => ({
    __esModule: true,
    default: (props: any) => {
        mockDeleteModalProps.push(props);
        return null;
    },
}));
jest.mock("../modals/AssetUnarchiveModal", () => ({ __esModule: true, default: () => null }));
jest.mock("../createupdate/UpdateAsset", () => ({ UpdateAsset: () => null }));

const mockFetchAsset = APIService.fetchAssetWithStatus as jest.Mock;
const mockFetchAllowedApiRoutes = APIService.fetchAllowedApiRoutes as jest.Mock;

async function renderPage(asset: any) {
    mockFetchAsset.mockResolvedValue([true, { assetId: "a1", databaseId: "db1", ...asset }]);
    mockFetchAllowedApiRoutes.mockResolvedValue(allowedRoutesResponse(ADMIN_ROUTES));
    const view = render(
        <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
            <Routes>
                <Route path="/databases/:databaseId/assets/:assetId" element={<ViewAsset />} />
            </Routes>
        </MemoryRouter>
    );
    await waitFor(() => {
        const last = mockPaneProps[mockPaneProps.length - 1];
        expect(last).toBeDefined();
        expect(last.deleteDisabledReason).not.toBe(PERMISSIONS_LOADING_REASON);
    });
    return { view, pane: mockPaneProps[mockPaneProps.length - 1] };
}

describe("asset page on a disconnected bucket", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        mockPaneProps.length = 0;
        mockMetadataProps.length = 0;
        mockDeleteModalProps.length = 0;
    });

    it("shows the warning and offers no Delete", async () => {
        const { view, pane } = await renderPage({
            assetName: "Bracket",
            bucketStatus: "disconnected",
        });
        expect(view.getByTestId("bucket-disconnected-alert")).toHaveTextContent(
            "not connected to this deployment"
        );
        expect(pane.deleteDisabledReason).toMatch(/not connected to this deployment/);
    });

    it.each([["active"], [undefined]])("changes nothing for bucketStatus %s", async (status) => {
        const { view, pane } = await renderPage({ assetName: "Bracket", bucketStatus: status });
        expect(view.queryByTestId("bucket-disconnected-alert")).toBeNull();
        expect(pane.deleteDisabledReason).toBeUndefined();
    });
});
