/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A non-distributable asset is refused by the download API, which serves the asset preview, so the
 * thumbnail and its enlarging modal are not offered and a notice explains why. The notice deliberately
 * occupies the slot the thumbnail would have used — always free in this state — so it adds no height.
 */

import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { AssetDetailsPane, ASSET_HEADER_GRID } from "./AssetDetailsPane";

jest.mock("react-router", () => ({ useNavigate: () => jest.fn() }));

const mockDownloadAsset = jest.fn();
jest.mock("../../services/APIService", () => ({
    downloadAsset: (...args: any[]) => mockDownloadAsset(...args),
    fetchSubscriptionStatus: jest.fn().mockResolvedValue([false, { subscribed: false }]),
    createSubscription: jest.fn(),
    deleteSubscription: jest.fn(),
    fetchAssetVersions: jest.fn().mockResolvedValue([true, []]),
}));

jest.mock("../common/StatusMessage", () => ({
    useStatusMessage: () => ({ showMessage: jest.fn() }),
}));

// The compliance badge gates on this hook; the distribution-notice tests keep it denied.
let mockCanReadCompliance = false;
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, can: () => mockCanReadCompliance }),
}));

const mockFetchComplianceState = jest.fn();
jest.mock("../../services/ComplianceService", () => ({
    ...jest.requireActual("../../services/ComplianceService"),
    fetchComplianceState: (...args: any[]) => mockFetchComplianceState(...args),
}));

const baseAsset = {
    assetId: "a1",
    assetName: "Widget",
    description: "A widget",
    databaseId: "db1",
    // A preview exists, so the thumbnail is only withheld because of the flag.
    previewLocation: { Key: "preview/widget.png" },
};

const renderPane = (asset: any) =>
    render(
        <AssetDetailsPane
            asset={asset}
            databaseId="db1"
            assetId="a1"
            onOpenUpdateAsset={jest.fn()}
            onOpenDeleteModal={jest.fn()}
        />
    );

describe("AssetDetailsPane distribution notice", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockCanReadCompliance = false;
        mockDownloadAsset.mockResolvedValue([true, "https://example.test/preview.png"]);
    });

    it("shows the notice and no preview when isDistributable is false", async () => {
        renderPane({ ...baseAsset, isDistributable: false });

        expect(screen.getByText(/not distributable/i)).toBeInTheDocument();
        expect(screen.getByText(/turned off for this/i)).toBeInTheDocument();
        // No preview image, and the doomed download call is never made.
        expect(document.querySelector("img")).toBeNull();
        expect(mockDownloadAsset).not.toHaveBeenCalled();
    });

    it("shows the preview and no notice when isDistributable is true", async () => {
        renderPane({ ...baseAsset, isDistributable: true });

        // Control: proves the notice assertion above is not passing because the pane renders nothing.
        await waitFor(() => expect(mockDownloadAsset).toHaveBeenCalled());
        expect(screen.queryByText(/turned off for this/i)).not.toBeInTheDocument();
    });

    it("treats a fetched asset record without the field as not distributable", async () => {
        // The download, stream and preview APIs refuse a record without isDistributable, so the
        // pane does not offer the preview they would refuse.
        renderPane({ ...baseAsset });

        expect(await screen.findByText(/turned off for this/i)).toBeInTheDocument();
        expect(mockDownloadAsset).not.toHaveBeenCalled();
    });

    it("shows no notice for the empty record held before the asset is fetched", () => {
        renderPane({});
        expect(screen.queryByText(/turned off for this/i)).not.toBeInTheDocument();
    });
});

describe("AssetDetailsPane compliance badge", () => {
    const stateRow = (complianceState: string) => ({
        databaseId: "db1",
        assetId: "a1",
        complianceState,
    });

    beforeEach(() => {
        jest.clearAllMocks();
        mockCanReadCompliance = true;
        mockDownloadAsset.mockResolvedValue([true, "https://example.test/preview.png"]);
    });

    it("renders every state through the shared map, so exception reads Exception", async () => {
        mockFetchComplianceState.mockResolvedValue([true, stateRow("exception")]);
        renderPane({ ...baseAsset, isDistributable: true });

        expect(await screen.findByText("Exception")).toBeInTheDocument();
        expect(mockFetchComplianceState).toHaveBeenCalledWith("db1", "a1");
    });

    it("labels a quarantined asset as the shared map does", async () => {
        mockFetchComplianceState.mockResolvedValue([true, stateRow("quarantined")]);
        renderPane({ ...baseAsset, isDistributable: true });

        expect(await screen.findByText("Quarantined")).toBeInTheDocument();
    });

    it("falls back to Unknown for a state the map does not know", async () => {
        mockFetchComplianceState.mockResolvedValue([true, stateRow("bogus_state")]);
        renderPane({ ...baseAsset, isDistributable: true });

        expect(await screen.findByText("Unknown")).toBeInTheDocument();
    });

    it("does not read the state without the route", async () => {
        mockCanReadCompliance = false;
        renderPane({ ...baseAsset, isDistributable: true });

        await waitFor(() => expect(mockDownloadAsset).toHaveBeenCalled());
        expect(mockFetchComplianceState).not.toHaveBeenCalled();
    });
});

/**
 * After an in-app navigation the route names the new asset at once, while ViewAsset still passes the
 * previous asset's record until the new one is fetched. The badge is read for the route's asset and
 * shown only once the record is that asset, so the header never pairs one asset's name with
 * another's state.
 */
describe("AssetDetailsPane compliance badge after navigating to another asset", () => {
    const stateRow = (databaseId: string, assetId: string, complianceState: string) => ({
        databaseId,
        assetId,
        complianceState,
    });
    const deferred = () => {
        let resolve: (value: any) => void = () => undefined;
        const promise = new Promise((done) => {
            resolve = done;
        });
        return { promise, resolve };
    };
    const pane = (databaseId: string, assetId: string, asset: any) => (
        <AssetDetailsPane
            asset={asset}
            databaseId={databaseId}
            assetId={assetId}
            onOpenUpdateAsset={jest.fn()}
            onOpenDeleteModal={jest.fn()}
        />
    );
    const previous = {
        ...baseAsset,
        assetId: "old",
        assetName: "Old widget",
        databaseId: "db1",
        isDistributable: true,
    };
    const current = {
        ...baseAsset,
        assetId: "new",
        assetName: "New widget",
        databaseId: "db2",
        isDistributable: true,
    };

    beforeEach(() => {
        jest.clearAllMocks();
        mockCanReadCompliance = true;
        mockDownloadAsset.mockResolvedValue([true, "https://example.test/preview.png"]);
    });

    it("requests the state of the route's asset, not of the record still shown", async () => {
        mockFetchComplianceState.mockResolvedValue([true, stateRow("db2", "new", "compliant")]);
        const { rerender } = render(pane("db2", "new", previous));

        await waitFor(() => expect(mockFetchComplianceState).toHaveBeenCalled());
        expect(mockFetchComplianceState.mock.calls).toEqual([["db2", "new"]]);

        rerender(pane("db2", "new", current));
        expect(await screen.findByText("Compliant")).toBeInTheDocument();
        expect(mockFetchComplianceState.mock.calls).toEqual([["db2", "new"]]);
    });

    it("does not pair the previous asset's name with the new asset's state", async () => {
        mockFetchComplianceState.mockResolvedValueOnce([
            true,
            stateRow("db1", "old", "quarantined"),
        ]);
        const { rerender } = render(pane("db1", "old", previous));
        expect(await screen.findByText("Quarantined")).toBeInTheDocument();

        // The route moves first; the new asset's state arrives while the record is still the old one.
        mockFetchComplianceState.mockResolvedValueOnce([true, stateRow("db2", "new", "compliant")]);
        rerender(pane("db2", "new", previous));
        await waitFor(() => expect(mockFetchComplianceState).toHaveBeenCalledTimes(2));
        await act(async () => undefined);
        expect(screen.getByText("Old widget")).toBeInTheDocument();
        expect(screen.queryByText("Compliant")).not.toBeInTheDocument();
        expect(screen.queryByText("Quarantined")).not.toBeInTheDocument();

        // The new record arrives: its name and its state are shown together.
        rerender(pane("db2", "new", current));
        expect(screen.getByText("New widget")).toBeInTheDocument();
        expect(screen.getByText("Compliant")).toBeInTheDocument();
        expect(mockFetchComplianceState).toHaveBeenCalledTimes(2);
    });

    it("clears the previous asset's badge until the new asset's state arrives", async () => {
        mockFetchComplianceState.mockResolvedValueOnce([
            true,
            stateRow("db1", "old", "quarantined"),
        ]);
        const { rerender } = render(pane("db1", "old", previous));
        expect(await screen.findByText("Quarantined")).toBeInTheDocument();

        const next = deferred();
        mockFetchComplianceState.mockReturnValueOnce(next.promise);
        rerender(pane("db2", "new", current));
        expect(screen.queryByText("Quarantined")).not.toBeInTheDocument();

        await act(async () => next.resolve([true, stateRow("db2", "new", "compliant")]));
        expect(screen.getByText("Compliant")).toBeInTheDocument();
        expect(mockFetchComplianceState.mock.calls).toEqual([
            ["db1", "old"],
            ["db2", "new"],
        ]);
    });

    it("drops a late response for the previous asset", async () => {
        const late = deferred();
        mockFetchComplianceState.mockReturnValueOnce(late.promise);
        const { rerender } = render(pane("db1", "old", previous));

        mockFetchComplianceState.mockResolvedValueOnce([true, stateRow("db2", "new", "compliant")]);
        rerender(pane("db2", "new", current));
        expect(await screen.findByText("Compliant")).toBeInTheDocument();

        await act(async () => late.resolve([true, stateRow("db1", "old", "quarantined")]));
        expect(screen.queryByText("Quarantined")).not.toBeInTheDocument();
        expect(screen.getByText("Compliant")).toBeInTheDocument();
    });

    it("shows the badge for an archived asset, whose record carries the archive's database id", async () => {
        mockFetchComplianceState.mockResolvedValue([true, stateRow("db1", "arch", "compliant")]);
        render(
            pane("db1", "arch", {
                ...baseAsset,
                assetId: "arch",
                databaseId: "db1#deleted",
                isDistributable: true,
            })
        );

        expect(await screen.findByText("Compliant")).toBeInTheDocument();
        expect(mockFetchComplianceState.mock.calls).toEqual([["db1", "arch"]]);
    });

    it("keeps the badge on the read-only archived header, with the state the API returns", async () => {
        mockFetchComplianceState.mockResolvedValue([true, stateRow("db1", "arch", "archived")]);
        render(
            <AssetDetailsPane
                asset={{
                    ...baseAsset,
                    assetId: "arch",
                    databaseId: "db1#deleted",
                    isDistributable: true,
                }}
                databaseId="db1"
                assetId="arch"
                onOpenUpdateAsset={jest.fn()}
                onOpenDeleteModal={jest.fn()}
                isArchived
                onOpenUnarchiveModal={jest.fn()}
            />
        );

        expect(await screen.findByText("Archived (not evaluated)")).toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Unarchive" })).toBeInTheDocument();
        expect(mockFetchComplianceState.mock.calls).toEqual([["db1", "arch"]]);
    });
});

/**
 * The tag line labels each tag with its tag type from the list ViewAsset caches in localStorage. That
 * fetch runs in the background, so a page opened in a fresh browser renders before anything is cached.
 */
describe("AssetDetailsPane tags", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockCanReadCompliance = false;
        mockDownloadAsset.mockResolvedValue([true, "https://example.test/preview.png"]);
    });
    afterEach(() => localStorage.clear());

    const taggedAsset = { ...baseAsset, isDistributable: true, tags: ["red", "blue"] };

    it("labels each tag with its cached tag type", async () => {
        localStorage.setItem(
            "tagTypes",
            JSON.stringify([{ tagTypeName: "Color", required: "True", tags: ["red"] }])
        );
        renderPane(taggedAsset);

        expect(screen.getByText("red (Color [R]), blue")).toBeInTheDocument();
        await waitFor(() => expect(mockDownloadAsset).toHaveBeenCalled());
    });

    it.each([
        ["before any tag types are cached", null],
        ["when the cached value is a failed fetch", "false"],
    ])("renders the bare tags %s", async (_label, stored) => {
        if (stored !== null) localStorage.setItem("tagTypes", stored);
        renderPane(taggedAsset);

        expect(screen.getByText("red, blue")).toBeInTheDocument();
        await waitFor(() => expect(mockDownloadAsset).toHaveBeenCalled());
    });
});

describe("AssetDetailsPane Delete action", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockCanReadCompliance = false;
        mockDownloadAsset.mockResolvedValue([true, "https://example.test/preview.png"]);
    });

    it("disables Delete and states why when the page gives a reason", () => {
        render(
            <AssetDetailsPane
                asset={baseAsset}
                databaseId="db1"
                assetId="a1"
                onOpenUpdateAsset={jest.fn()}
                onOpenDeleteModal={jest.fn()}
                deleteDisabledReason="Your role does not allow archiving or deleting this asset."
            />
        );
        const del = screen.getByRole("button", { name: "Delete" });
        expect(del).toHaveAttribute("aria-disabled", "true");
        expect(del).toHaveAccessibleDescription(
            "Your role does not allow archiving or deleting this asset."
        );
    });

    it("leaves Delete enabled with no reason", () => {
        renderPane(baseAsset);
        const del = screen.getByRole("button", { name: "Delete" });
        expect(del).not.toHaveAttribute("aria-disabled");
        expect(del).not.toBeDisabled();
    });
});

describe("AssetDetailsPane compliance badge follows the Compliance tab (D131)", () => {
    const stateRow = (assetId: string, complianceState: string) => ({
        databaseId: "db1",
        assetId,
        complianceState,
    });

    beforeEach(() => {
        jest.clearAllMocks();
        mockCanReadCompliance = true;
        mockDownloadAsset.mockResolvedValue([true, "https://example.test/preview.png"]);
    });

    it("shows the state the tab read after an action, without a reload", async () => {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const { announceComplianceState } = require("../../services/ComplianceService");
        mockFetchComplianceState.mockResolvedValue([true, stateRow("a1", "compliant")]);
        renderPane({ ...baseAsset, isDistributable: true });
        expect(await screen.findByText("Compliant")).toBeInTheDocument();

        // Evaluate Now on the tab: the tab re-reads the state and shares it.
        act(() => announceComplianceState("db1", "a1", stateRow("a1", "pending_evaluation")));
        expect(await screen.findByText("Pending Evaluation")).toBeInTheDocument();
        expect(screen.queryByText("Compliant")).not.toBeInTheDocument();
        // The header read the state once; the update came from the tab's read.
        expect(mockFetchComplianceState).toHaveBeenCalledTimes(1);
    });

    it("ignores a state shared for another asset", async () => {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const { announceComplianceState } = require("../../services/ComplianceService");
        mockFetchComplianceState.mockResolvedValue([true, stateRow("a1", "compliant")]);
        renderPane({ ...baseAsset, isDistributable: true });
        expect(await screen.findByText("Compliant")).toBeInTheDocument();

        act(() => announceComplianceState("db1", "a2", stateRow("a2", "quarantined")));
        act(() => announceComplianceState("db2", "a1", stateRow("a1", "quarantined")));
        expect(screen.getByText("Compliant")).toBeInTheDocument();
        expect(screen.queryByText("Quarantined")).not.toBeInTheDocument();
    });

    it("stops following once the pane is gone", async () => {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const service = require("../../services/ComplianceService");
        mockFetchComplianceState.mockResolvedValue([true, stateRow("a1", "compliant")]);
        const { unmount } = renderPane({ ...baseAsset, isDistributable: true });
        expect(await screen.findByText("Compliant")).toBeInTheDocument();
        unmount();
        // No listener is left to update an unmounted pane.
        expect(() =>
            service.announceComplianceState("db1", "a1", stateRow("a1", "quarantined"))
        ).not.toThrow();
    });
});

describe("AssetDetailsPane header grid", () => {
    // Fixed 4 / 3 / 5 spans left each column about 90px wide on a phone, so labels overlapped and
    // words broke mid-word. The spans now follow the grid's container width.
    it("gives every column the full row on a narrow container", () => {
        expect(ASSET_HEADER_GRID).toHaveLength(3);
        for (const column of ASSET_HEADER_GRID) {
            expect(column.colspan).toMatchObject({ default: 12 });
        }
    });

    it("keeps the three-column split from the xs breakpoint up", () => {
        const xs = ASSET_HEADER_GRID.map((c) => (c.colspan as any).xs);
        expect(xs).toEqual([4, 3, 5]);
    });
});
