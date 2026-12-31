/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset list with usage metrics on (#3103): the star column and usage columns, the Favorites only
 * toggle (which restarts the list), null values shown as unavailable, the star toggle updating the row
 * in place, the column defaults, and the controls gone with the switch off or a 404.
 */

import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import AssetListProviderComponent from "./AssetListProviderComponent";
import { fetchAllAssets } from "../../../services/APIService";
import { FAVORITES_OFF_MESSAGE } from "../../../common/constants/usageMetricsLabels";

jest.mock("../../../services/APIService", () => ({
    fetchAllAssets: jest.fn(),
    fetchDatabaseAssets: jest.fn(),
    fetchDatabaseWithStatus: jest.fn(() => Promise.resolve([true, {}, 200])),
}));

let mockUsageOn = true;
jest.mock("../../../components/usageMetrics/usageMetricsView", () => ({
    ...jest.requireActual("../../../components/usageMetrics/usageMetricsView"),
    usageMetricsEnabled: () => mockUsageOn,
}));

const mockSetFavorite = jest.fn();
jest.mock("../../../services/UsageMetricsService", () => ({
    ...jest.requireActual("../../../services/UsageMetricsService"),
    setAssetFavorite: (...args: any[]) => mockSetFavorite(...args),
}));
const mockToastError = jest.fn();
jest.mock("../../../features/orchestration/components/ToastProvider", () => ({
    useToast: () => ({ error: mockToastError }),
}));
jest.mock("../../../components/modals/AssetDeleteModal", () => ({
    __esModule: true,
    default: () => null,
}));
jest.mock("../../../components/modals/AssetUnarchiveModal", () => ({
    __esModule: true,
    default: () => null,
}));

const base = { databaseId: "db1", description: "d", assetType: "glb", tags: [] };
const starred = {
    ...base,
    assetId: "a-star",
    assetName: "Starred asset",
    isFavorite: true,
    favCount: 3,
    metrics: { dl: { count: 12, lastAt: "2026-12-20T10:00:00.000Z" }, ul: { count: 2 } },
};
const plain = {
    ...base,
    assetId: "a-plain",
    assetName: "Plain asset",
    isFavorite: false,
    favCount: 0,
    metrics: { dl: { count: 5 } },
};
const unreadable = {
    ...base,
    assetId: "a-null",
    assetName: "Unreadable asset",
    isFavorite: null,
    favCount: null,
    metrics: null,
};

const renderProvider = () =>
    render(
        <MemoryRouter>
            <AssetListProviderComponent isActive />
        </MemoryRouter>
    );

beforeEach(() => {
    jest.clearAllMocks();
    mockUsageOn = true;
    (fetchAllAssets as jest.Mock).mockImplementation(async ({ favoritesOnly }: any) =>
        favoritesOnly ? [starred] : [starred, plain, unreadable]
    );
});

describe("asset list with usage metrics", () => {
    it("asks for the metrics and shows the star and Total Downloads by default", async () => {
        renderProvider();
        await screen.findByText("Starred asset");
        expect(fetchAllAssets).toHaveBeenLastCalledWith({
            showArchived: false,
            includeMetrics: true,
        });
        expect(screen.getByRole("columnheader", { name: /Favorite/ })).toBeInTheDocument();
        expect(screen.getByRole("columnheader", { name: /Total Downloads/ })).toBeInTheDocument();
        // The other usage columns start in the column preferences.
        expect(screen.queryByRole("columnheader", { name: /Total Uploads/ })).toBeNull();
        expect(screen.queryByRole("columnheader", { name: /Total Favorites/ })).toBeNull();
        expect(screen.queryByRole("columnheader", { name: /Total Workflow Runs/ })).toBeNull();
        expect(
            screen.getByRole("button", { name: "Remove Starred asset from your favorites" })
        ).toHaveAttribute("aria-pressed", "true");
        expect(
            screen.getByRole("button", { name: "Add Plain asset to your favorites" })
        ).toHaveAttribute("aria-pressed", "false");
        expect(screen.getByText("12")).toBeInTheDocument();
    });

    it("shows a large count in its short form with the full number for a screen reader", async () => {
        (fetchAllAssets as jest.Mock).mockImplementation(async () => [
            { ...starred, metrics: { dl: { count: 5500 } } },
            plain,
        ]);
        renderProvider();
        const row = (await screen.findByText("Starred asset")).closest("tr") as HTMLElement;
        const count = within(row).getByTestId("compact-count");
        expect(count).toHaveTextContent("5.5k");
        expect(count).toHaveAttribute("data-full-value", (5500).toLocaleString());
        // A count under 1,000 is plain text, with nothing to expand.
        const plainRow = screen.getByText("Plain asset").closest("tr") as HTMLElement;
        expect(within(plainRow).queryByTestId("compact-count")).toBeNull();
        expect(within(plainRow).getByText("5")).toBeInTheDocument();
    });

    it("shows a value the API could not read as unavailable, never zero or not a favorite", async () => {
        renderProvider();
        const row = (await screen.findByText("Unreadable asset")).closest("tr") as HTMLElement;
        expect(within(row).getByText("Usage not available")).toBeInTheDocument();
        expect(
            within(row).getByText("Your favorite state for Unreadable asset is not known")
        ).toBeInTheDocument();
        expect(within(row).queryByRole("button")).toBeNull();
        expect(within(row).queryByText("0")).toBeNull();
    });

    it("updates the star in place after the API accepts the change, with no refetch", async () => {
        mockSetFavorite.mockResolvedValue([true, { isFavorite: true, changed: true }]);
        renderProvider();
        await screen.findByText("Plain asset");
        await userEvent.click(
            screen.getByRole("button", { name: "Add Plain asset to your favorites" })
        );
        expect(mockSetFavorite).toHaveBeenCalledWith({
            databaseId: "db1",
            assetId: "a-plain",
            favorite: true,
        });
        expect(
            await screen.findByRole("button", { name: "Remove Plain asset from your favorites" })
        ).toHaveAttribute("aria-pressed", "true");
        expect(fetchAllAssets).toHaveBeenCalledTimes(1);
    });

    it("keeps the star and shows a toast when the change is refused", async () => {
        mockSetFavorite.mockResolvedValue([false, "Favorites are busy.", 429]);
        renderProvider();
        await screen.findByText("Plain asset");
        await userEvent.click(
            screen.getByRole("button", { name: "Add Plain asset to your favorites" })
        );
        await waitFor(() => expect(mockToastError).toHaveBeenCalled());
        expect(
            screen.getByRole("button", { name: "Add Plain asset to your favorites" })
        ).toHaveAttribute("aria-pressed", "false");
    });

    it("Favorites only refetches with favoritesOnly and says so when nothing is starred", async () => {
        renderProvider();
        await screen.findByText("Plain asset");
        await userEvent.click(screen.getByRole("checkbox", { name: "Favorites only" }));
        await waitFor(() =>
            expect(fetchAllAssets).toHaveBeenLastCalledWith({
                showArchived: false,
                includeMetrics: true,
                favoritesOnly: true,
            })
        );
        await waitFor(() => expect(screen.queryByText("Plain asset")).toBeNull());
        expect(screen.getByText("Starred asset")).toBeInTheDocument();

        (fetchAllAssets as jest.Mock).mockResolvedValue([]);
        await userEvent.click(screen.getByRole("checkbox", { name: "Favorites only" }));
        await userEvent.click(screen.getByRole("checkbox", { name: "Favorites only" }));
        expect(await screen.findByText("No favorites")).toBeInTheDocument();
    });

    it("shows the failure, not an empty list, when the favorites list does not load", async () => {
        renderProvider();
        await screen.findByText("Plain asset");
        (fetchAllAssets as jest.Mock).mockResolvedValue("Internal server error");
        await userEvent.click(screen.getByRole("checkbox", { name: "Favorites only" }));
        expect(await screen.findByText("Internal server error")).toBeInTheDocument();
        expect(screen.queryByText("No favorites")).toBeNull();
    });

    it("drops the controls and reads the plain list when the API answers 404 (switch off)", async () => {
        renderProvider();
        await screen.findByText("Plain asset");
        (fetchAllAssets as jest.Mock).mockImplementation(async ({ favoritesOnly }: any) =>
            favoritesOnly ? FAVORITES_OFF_MESSAGE : [{ ...base, assetId: "a1", assetName: "Plain" }]
        );
        await userEvent.click(screen.getByRole("checkbox", { name: "Favorites only" }));
        await waitFor(() =>
            expect(screen.queryByRole("checkbox", { name: "Favorites only" })).toBeNull()
        );
        expect(await screen.findByText("Plain")).toBeInTheDocument();
        expect(screen.queryByRole("columnheader", { name: /Favorite/ })).toBeNull();
        expect(fetchAllAssets).toHaveBeenLastCalledWith({ showArchived: false });
    });

    it("keeps the controls and shows the error for a favorites 404 that is not the switch-off answer", async () => {
        renderProvider();
        await screen.findByText("Plain asset");
        // An unknown database answers its own message; the fetcher returns it as the error string.
        (fetchAllAssets as jest.Mock).mockResolvedValue("Database not found");
        await userEvent.click(screen.getByRole("checkbox", { name: "Favorites only" }));
        expect(await screen.findByText("Database not found")).toBeInTheDocument();
        expect(screen.getByRole("checkbox", { name: "Favorites only" })).toBeInTheDocument();
        expect(screen.getByRole("columnheader", { name: /Favorite/ })).toBeInTheDocument();
    });

    it("starts again on the first page, asking for no continuation, when Favorites only changes", async () => {
        const many = Array.from({ length: 25 }, (_, index) => ({
            ...base,
            assetId: `a${index}`,
            assetName: `Asset ${String(index).padStart(2, "0")}`,
            isFavorite: false,
            favCount: 0,
            metrics: { dl: { count: index } },
        }));
        (fetchAllAssets as jest.Mock).mockImplementation(async ({ favoritesOnly }: any) =>
            favoritesOnly ? many : many
        );
        renderProvider();
        await screen.findByText("Asset 00");
        await userEvent.click(screen.getByRole("button", { name: /Page 2/ }));
        await screen.findByText("Asset 15");
        expect(screen.queryByText("Asset 00")).toBeNull();
        await userEvent.click(screen.getByRole("checkbox", { name: "Favorites only" }));
        expect(await screen.findByText("Asset 00")).toBeInTheDocument();
        expect(screen.queryByText("Asset 15")).toBeNull();
        for (const call of (fetchAllAssets as jest.Mock).mock.calls) {
            expect(call[0].startingToken).toBeUndefined();
        }
        expect(fetchAllAssets).toHaveBeenLastCalledWith({
            showArchived: false,
            includeMetrics: true,
            favoritesOnly: true,
        });
    });

    it("shows none of it, and asks for no metrics, with the switch off", async () => {
        mockUsageOn = false;
        (fetchAllAssets as jest.Mock).mockResolvedValue([
            { ...base, assetId: "a1", assetName: "Plain" },
        ]);
        renderProvider();
        await screen.findByText("Plain");
        expect(fetchAllAssets).toHaveBeenLastCalledWith({ showArchived: false });
        expect(screen.queryByRole("checkbox", { name: "Favorites only" })).toBeNull();
        expect(screen.queryByRole("columnheader", { name: /Favorite/ })).toBeNull();
        expect(screen.queryByRole("columnheader", { name: /Total Downloads/ })).toBeNull();
    });
});
