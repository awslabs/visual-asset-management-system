/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** The asset detail pane shows stored capability ids as badges in the heading, from the API's registry. */
import React from "react";
import { render, screen } from "@testing-library/react";
import { AssetDetailsPane } from "./AssetDetailsPane";
import { RuntimeConfigContext } from "../../context/RuntimeConfigContext";

jest.mock("react-router", () => ({ useNavigate: () => jest.fn() }));
jest.mock("../../services/APIService", () => ({
    downloadAsset: jest.fn().mockResolvedValue([true, "https://example.test/preview.png"]),
    fetchSubscriptionStatus: jest.fn().mockResolvedValue([false, { subscribed: false }]),
    createSubscription: jest.fn(),
    deleteSubscription: jest.fn(),
    fetchAssetVersions: jest.fn().mockResolvedValue([true, []]),
    fetchAllowedApiRoutes: jest.fn().mockResolvedValue([true, { routes: [], userId: "u" }]),
}));
jest.mock("../common/StatusMessage", () => ({
    useStatusMessage: () => ({ showMessage: jest.fn() }),
}));

const registry = [
    {
        id: "probeA",
        kind: "optIn",
        label: "Label probeA",
        description: "d",
        filesConsidered: [],
        produces: [],
        removalEffect: "",
        available: true,
    },
    {
        id: "gone",
        kind: "optIn",
        label: "Label gone",
        description: "d",
        filesConsidered: [],
        produces: [],
        removalEffect: "",
        available: false,
    },
];

const mount = (assetCapabilities?: string[]) =>
    render(
        <RuntimeConfigContext.Provider value={{ assetCapabilities: registry }}>
            <AssetDetailsPane
                asset={{
                    assetId: "a1",
                    assetName: "Widget",
                    description: "A widget",
                    databaseId: "db1",
                    isDistributable: true,
                    assetCapabilities,
                }}
                databaseId="db1"
                assetId="a1"
                onOpenUpdateAsset={jest.fn()}
                onOpenDeleteModal={jest.fn()}
            />
        </RuntimeConfigContext.Provider>
    );

describe("AssetDetailsPane capabilities", () => {
    it("renders stored ids read-only and labels an unavailable one", () => {
        mount(["probeA", "gone"]);
        expect(screen.getByTestId("capability-readonly-probeA")).toHaveTextContent("Label probeA");
        expect(screen.getByTestId("capability-readonly-gone")).toHaveTextContent(
            "Label gone (unavailable)"
        );
        expect(screen.queryByRole("checkbox")).toBeNull();
    });

    it("shows nothing for an asset with no capabilities", () => {
        mount([]);
        expect(screen.queryByTestId("asset-capabilities-readonly")).toBeNull();
        expect(screen.queryByText("Capabilities")).toBeNull();
    });

    it("shows nothing when the API sent no field", () => {
        mount(undefined);
        expect(screen.queryByTestId("asset-capabilities-readonly")).toBeNull();
    });
});
