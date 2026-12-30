/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset details pane with the USAGEMETRICS switch (#3103): on, it reads the counters once and
 * shows the star (the usage row lives in the File Manager); off (or archived), it requests nothing and renders nothing.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { AssetDetailsPane } from "./AssetDetailsPane";
import { appCache } from "../../services/appCache";

jest.mock("react-router", () => ({ useNavigate: () => jest.fn() }));
jest.mock("../../services/APIService", () => ({
    downloadAsset: jest.fn(),
    fetchSubscriptionStatus: jest.fn().mockResolvedValue([false, { subscribed: false }]),
    createSubscription: jest.fn(),
    checkSubscription: jest.fn().mockResolvedValue([false, {}]),
    unsubscribeFromAsset: jest.fn(),
    deleteSubscription: jest.fn(),
    fetchAssetVersions: jest.fn().mockResolvedValue([true, []]),
}));
jest.mock("../common/StatusMessage", () => ({
    useStatusMessage: () => ({ showMessage: jest.fn() }),
}));
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, can: () => false }),
}));
jest.mock("../../services/ComplianceService", () => ({
    ...jest.requireActual("../../services/ComplianceService"),
    fetchComplianceState: jest.fn().mockResolvedValue([false, null]),
}));
const mockFetchMetrics = jest.fn();
jest.mock("../../services/UsageMetricsService", () => ({
    ...jest.requireActual("../../services/UsageMetricsService"),
    fetchAssetMetrics: (...args: any[]) => mockFetchMetrics(...args),
    setAssetFavorite: jest.fn(),
}));

const asset = { assetId: "a1", assetName: "Widget", databaseId: "db1", isDistributable: true };
const METRICS = {
    dl: { count: 7 },
    dlViewer: { count: 1 },
    ul: { count: 2 },
    wf: { count: 3 },
    fav: { count: 4 },
};

const renderPane = (props: any = {}) =>
    render(
        <AssetDetailsPane
            asset={asset}
            databaseId="db1"
            assetId="a1"
            onOpenUpdateAsset={jest.fn()}
            onOpenDeleteModal={jest.fn()}
            {...props}
        />
    );

beforeEach(() => {
    jest.clearAllMocks();
    mockFetchMetrics.mockResolvedValue([true, { metrics: METRICS, isFavorite: true }]);
});
afterEach(() => localStorage.clear());

describe("asset details usage", () => {
    it("shows the star, and no usage block, with the switch on, from one request", async () => {
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        renderPane();
        expect(
            await screen.findByRole("button", { name: /Remove Widget from your favorites/ })
        ).toHaveAttribute("aria-pressed", "true");
        // The usage row moved to the File Manager root node; the header carries only the star.
        await waitFor(() => expect(mockFetchMetrics).toHaveBeenCalledTimes(1));
        expect(screen.queryByTestId("asset-usage-panel")).toBeNull();
        expect(mockFetchMetrics).toHaveBeenCalledTimes(1);
        expect(mockFetchMetrics.mock.calls[0][0]).toMatchObject({
            databaseId: "db1",
            assetId: "a1",
        });
    });

    it("renders nothing and requests nothing with the switch off", async () => {
        appCache.setItem("config", { featuresEnabled: [] });
        renderPane();
        await screen.findByText("Widget");
        expect(mockFetchMetrics).not.toHaveBeenCalled();
        expect(screen.queryByTestId("asset-usage-panel")).toBeNull();
        expect(screen.queryByRole("button", { name: /your favorites/ })).toBeNull();
    });

    it("requests nothing for an archived asset", async () => {
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        renderPane({ isArchived: true });
        await screen.findByText("Widget");
        expect(mockFetchMetrics).not.toHaveBeenCalled();
        expect(screen.queryByTestId("asset-usage-panel")).toBeNull();
    });

    it("says why the star and the usage block are missing for an archived asset", async () => {
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        renderPane({ isArchived: true });
        expect(await screen.findByTestId("usage-archived-notice")).toHaveTextContent(/archived/i);
    });

    it("shows no archived notice with the switch off or for a live asset", async () => {
        appCache.setItem("config", { featuresEnabled: [] });
        const { unmount } = renderPane({ isArchived: true });
        await screen.findByText("Widget");
        expect(screen.queryByTestId("usage-archived-notice")).toBeNull();
        unmount();
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        renderPane();
        await screen.findByText("Widget");
        expect(screen.queryByTestId("usage-archived-notice")).toBeNull();
    });
});
