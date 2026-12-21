/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset page offers Delete, Edit and the metadata editor only to a role whose API route
 * permissions allow them. Edit follows PUT on the asset route in the listing scoped to the asset
 * (#943), which reports the PUT the database-user template grants for its own database only; the API
 * still decides the save.
 * Roles come from the shipped database-readonly and database-user templates (their allowed-routes
 * listings are in templateRoleRoutes.testdata.ts) and the administrator. The details pane, the
 * metadata editor and the Edit dialog are stubbed to record what the page hands them; the Edit cases
 * render the real details pane, which reads the listing and gates the button itself.
 */

import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
    // Called by the real details pane in the case that renders it
    checkSubscription: jest.fn(() => Promise.resolve([true, false])),
    downloadAsset: jest.fn(() => Promise.resolve(false)),
    createSubscription: jest.fn(),
    unsubscribeFromAsset: jest.fn(),
}));
jest.mock("../../services/AssetVersionService", () => ({
    fetchAllAssetVersions: jest.fn(() => Promise.resolve([true, { versions: [] }])),
}));
jest.mock("../../pages/AssetUpload/AssetUpload", () => ({ AssetDetail: {} }));

const mockPaneProps: any[] = [];
let mockRenderRealPane = false;
jest.mock("./AssetDetailsPane", () => {
    const { createElement } = jest.requireActual("react");
    const actual = jest.requireActual("./AssetDetailsPane");
    return {
        __esModule: true,
        default: (props: any) => {
            mockPaneProps.push(props);
            return mockRenderRealPane ? createElement(actual.default, props) : null;
        },
    };
});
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
const mockUpdateAssetProps: any[] = [];
jest.mock("../createupdate/UpdateAsset", () => ({
    UpdateAsset: (props: any) => {
        mockUpdateAssetProps.push(props);
        return null;
    },
}));

// The listing scoped to an asset of the database-user role's own database also lists PUT on the
// asset route, which the template grants for that database only (the backend's scoped listing tests
// pin it); only that route matters to Edit.
const DATABASE_USER_OWN_ASSET_ROUTES = DATABASE_USER_ROUTES.map((route) =>
    route.path === "/database/{databaseId}/assets/{assetId}"
        ? { ...route, methods: [...route.methods, "PUT"] }
        : route
);

/** The reason a disabled control announces: the hidden text its aria-describedby names. */
const describedReason = (el: HTMLElement) =>
    (el.getAttribute("aria-describedby") ?? "")
        .split(/\s+/)
        .filter(Boolean)
        .map((id) => document.getElementById(id)?.textContent ?? "")
        .join(" ")
        .trim();

const mockFetchAsset = APIService.fetchAssetWithStatus as jest.Mock;
const mockFetchAllAssetVersions = AssetVersionService.fetchAllAssetVersions as jest.Mock;
const mockFetchAllowedApiRoutes = APIService.fetchAllowedApiRoutes as jest.Mock;

async function renderAs(routes: any[]) {
    mockFetchAllowedApiRoutes.mockResolvedValue(allowedRoutesResponse(routes));
    render(
        <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
            <Routes>
                <Route path="/databases/:databaseId/assets/:assetId" element={<ViewAsset />} />
            </Routes>
        </MemoryRouter>
    );
    // Settled once the permission check has answered: the pane no longer shows the loading reason.
    await waitFor(() => {
        const last = mockPaneProps[mockPaneProps.length - 1];
        expect(last).toBeDefined();
        expect(last.deleteDisabledReason).not.toBe(PERMISSIONS_LOADING_REASON);
    });
    return {
        pane: mockPaneProps[mockPaneProps.length - 1],
        metadata: mockMetadataProps[mockMetadataProps.length - 1],
        deleteModal: mockDeleteModalProps[mockDeleteModalProps.length - 1],
    };
}

describe("asset page actions by role", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        mockPaneProps.length = 0;
        mockMetadataProps.length = 0;
        mockDeleteModalProps.length = 0;
        mockUpdateAssetProps.length = 0;
        mockRenderRealPane = false;
        mockFetchAsset.mockResolvedValue([
            true,
            { assetId: "a1", assetName: "Bracket", databaseId: "db1" },
        ]);
    });

    it("a database-readonly role gets Delete disabled with the reason and a read-only editor", async () => {
        const { pane, metadata } = await renderAs(DATABASE_READONLY_ROUTES);
        expect(pane.deleteDisabledReason).toBe(
            `Your role does not allow archiving or deleting this ${Synonyms.asset}.`
        );
        expect(metadata.readOnly).toBe(true);
    });

    it("says the permissions check failed on Delete when it failed", async () => {
        mockFetchAllowedApiRoutes.mockResolvedValue([false, "Internal Server Error"]);
        render(
            <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
                <Routes>
                    <Route path="/databases/:databaseId/assets/:assetId" element={<ViewAsset />} />
                </Routes>
            </MemoryRouter>
        );
        await waitFor(() =>
            expect(mockPaneProps[mockPaneProps.length - 1].deleteDisabledReason).toBe(
                PERMISSIONS_FAILED_REASON
            )
        );
        expect(mockMetadataProps[mockMetadataProps.length - 1].readOnly).toBe(true);
    });

    it.each([
        ["database-user role, on an asset of its own database", DATABASE_USER_OWN_ASSET_ROUTES],
        ["administrator", ADMIN_ROUTES],
    ])("enables Edit for a %s, and Edit opens its dialog (#943)", async (_, routes) => {
        mockRenderRealPane = true;
        await renderAs(routes);
        const edit = await screen.findByRole("button", { name: "Edit" });
        await waitFor(() => expect(edit).not.toHaveAttribute("aria-disabled", "true"));
        expect(mockUpdateAssetProps[mockUpdateAssetProps.length - 1].isOpen).toBe(false);
        act(() => fireEvent.click(edit));
        expect(mockUpdateAssetProps[mockUpdateAssetProps.length - 1].isOpen).toBe(true);
        await screen.findByRole("button", { name: /subscribe/i });
    });

    it.each([
        ["database-readonly role", DATABASE_READONLY_ROUTES],
        // The listing for an asset of another database reports no PUT on it.
        ["database-user role, on an asset of another database", DATABASE_USER_ROUTES],
    ])("disables Edit, with the reason, for a %s (#943)", async (_, routes) => {
        mockRenderRealPane = true;
        await renderAs(routes);
        const edit = await screen.findByRole("button", { name: "Edit" });
        await waitFor(() =>
            expect(describedReason(edit)).toBe(
                `Your role does not allow editing this ${Synonyms.asset}.`
            )
        );
        expect(edit).toHaveAttribute("aria-disabled", "true");
        act(() => fireEvent.click(edit));
        expect(mockUpdateAssetProps[mockUpdateAssetProps.length - 1].isOpen).toBe(false);
        await screen.findByRole("button", { name: /subscribe/i });
    });

    it.each([
        ["loads", () => new Promise(() => undefined), PERMISSIONS_LOADING_REASON],
        [
            "failed",
            () => Promise.resolve([false, "Internal Server Error"]),
            PERMISSIONS_FAILED_REASON,
        ],
    ])("disables Edit while the permission check %s (#943)", async (_, answer, reason) => {
        mockRenderRealPane = true;
        mockFetchAllowedApiRoutes.mockImplementation(answer);
        render(
            <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
                <Routes>
                    <Route path="/databases/:databaseId/assets/:assetId" element={<ViewAsset />} />
                </Routes>
            </MemoryRouter>
        );
        const edit = await screen.findByRole("button", { name: "Edit" });
        await waitFor(() => expect(describedReason(edit)).toBe(reason));
        expect(edit).toHaveAttribute("aria-disabled", "true");
    });

    it("a database-user role keeps Delete and the metadata editor", async () => {
        const { pane, metadata } = await renderAs(DATABASE_USER_ROUTES);
        expect(pane.deleteDisabledReason).toBeUndefined();
        expect(metadata.readOnly).toBe(false);
    });

    it("a database-user role may add and edit metadata but is not offered metadata delete", async () => {
        const { metadata } = await renderAs(DATABASE_USER_ROUTES);
        expect(metadata.readOnly).toBe(false);
        expect(metadata.canDelete).toBe(false);
    });

    it("a role with POST and no PUT on asset metadata may add rows but not change stored ones (#2495)", async () => {
        const { metadata } = await renderAs(DATABASE_USER_ROUTES);
        expect(metadata.readOnly).toBe(false);
        expect(metadata.canAdd).toBe(true);
        expect(metadata.canEdit).toBe(false);
    });

    it("the administrator may add rows and change stored ones (#2495)", async () => {
        const { metadata } = await renderAs(ADMIN_ROUTES);
        expect(metadata.canAdd).toBe(true);
        expect(metadata.canEdit).toBe(true);
    });

    it("the administrator is offered metadata delete", async () => {
        const { metadata } = await renderAs(ADMIN_ROUTES);
        expect(metadata.canDelete).toBe(true);
    });

    it("a database-user role may archive from the delete dialog but not permanently delete", async () => {
        const { deleteModal } = await renderAs(DATABASE_USER_ROUTES);
        expect(deleteModal.canPermanentlyDelete).toBe(false);
    });

    it("the administrator keeps Delete and the metadata editor", async () => {
        const { pane, metadata } = await renderAs(ADMIN_ROUTES);
        expect(pane.deleteDisabledReason).toBeUndefined();
        expect(metadata.readOnly).toBe(false);
    });

    it("a role with the deleteAsset route is offered permanent delete in the delete dialog", async () => {
        const { deleteModal } = await renderAs([
            ...ADMIN_ROUTES,
            {
                path: "/database/{databaseId}/assets/{assetId}/deleteAsset",
                methods: ["DELETE"],
                category: "test",
            },
        ]);
        expect(deleteModal.canPermanentlyDelete).toBe(true);
    });

    it("disables Delete and the editor while the permission check loads", async () => {
        mockFetchAllowedApiRoutes.mockReturnValue(new Promise(() => undefined));
        render(
            <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
                <Routes>
                    <Route path="/databases/:databaseId/assets/:assetId" element={<ViewAsset />} />
                </Routes>
            </MemoryRouter>
        );
        // The pane mounts once the asset has loaded, while the permission check is still pending
        await waitFor(() => expect(mockPaneProps.length).toBeGreaterThan(0));
        expect(mockPaneProps[0].deleteDisabledReason).toBe(PERMISSIONS_LOADING_REASON);
        expect(mockMetadataProps[0].readOnly).toBe(true);
    });

    it("mounts no panel before the asset has loaded", () => {
        mockFetchAsset.mockReturnValue(new Promise(() => undefined));
        mockFetchAllowedApiRoutes.mockResolvedValue(allowedRoutesResponse(ADMIN_ROUTES));
        render(
            <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
                <Routes>
                    <Route path="/databases/:databaseId/assets/:assetId" element={<ViewAsset />} />
                </Routes>
            </MemoryRouter>
        );
        expect(mockPaneProps).toHaveLength(0);
        expect(mockMetadataProps).toHaveLength(0);
        expect(mockFetchAllAssetVersions).not.toHaveBeenCalled();
    });

    it("a live asset is not shown as archived and reads its versions without showArchived", async () => {
        const { pane } = await renderAs(ADMIN_ROUTES);
        expect(pane.isArchived).toBe(false);
        await waitFor(() => expect(mockFetchAllAssetVersions).toHaveBeenCalled());
        expect(mockFetchAllAssetVersions).toHaveBeenCalledWith(
            expect.objectContaining({ databaseId: "db1", assetId: "a1", showArchived: false })
        );
    });
});

/** The administrator listing plus the archived asset's two actions. */
const ADMIN_WITH_ARCHIVE_ACTIONS = [
    ...ADMIN_ROUTES,
    {
        path: "/database/{databaseId}/assets/{assetId}/unarchiveAsset",
        methods: ["PUT"],
        category: "test",
    },
    {
        path: "/database/{databaseId}/assets/{assetId}/deleteAsset",
        methods: ["DELETE"],
        category: "test",
    },
];

describe("archived asset page (#870)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        mockPaneProps.length = 0;
        mockMetadataProps.length = 0;
        mockDeleteModalProps.length = 0;
        mockRenderRealPane = false;
        mockFetchAsset.mockResolvedValue([
            true,
            {
                assetId: "a1",
                assetName: "Bracket",
                databaseId: "db1#deleted",
                status: "archived",
                archivedAt: "2026-10-27T10:00:00Z",
                archivedBy: "admin",
            },
            200,
        ]);
    });

    it("shows the archived asset read-only, offering Unarchive and Delete permanently", async () => {
        const { pane, metadata } = await renderAs(ADMIN_WITH_ARCHIVE_ACTIONS);
        expect(pane.isArchived).toBe(true);
        expect(pane.deleteDisabledReason).toBeUndefined();
        expect(pane.unarchiveDisabledReason).toBeUndefined();
        // The administrator may edit a live asset's metadata, but an archived asset's is read-only
        expect(metadata.readOnly).toBe(true);
    });

    it("reads the archived asset's versions with showArchived", async () => {
        await renderAs(ADMIN_WITH_ARCHIVE_ACTIONS);
        await waitFor(() => expect(mockFetchAllAssetVersions).toHaveBeenCalled());
        expect(mockFetchAllAssetVersions).toHaveBeenCalledWith(
            expect.objectContaining({ databaseId: "db1", assetId: "a1", showArchived: true })
        );
    });

    it("gates Unarchive and Delete permanently on their own routes", async () => {
        // The administrator template listing here holds archiveAsset but neither archive action
        const { pane } = await renderAs(ADMIN_ROUTES);
        expect(pane.unarchiveDisabledReason).toBe(
            `Your role does not allow unarchiving this ${Synonyms.asset}.`
        );
        expect(pane.deleteDisabledReason).toBe(
            `Your role does not allow permanently deleting this ${Synonyms.asset}.`
        );
    });

    it("says the permissions check failed on Unarchive and Delete permanently when it failed", async () => {
        mockFetchAllowedApiRoutes.mockResolvedValue([false, "Internal Server Error"]);
        render(
            <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
                <Routes>
                    <Route path="/databases/:databaseId/assets/:assetId" element={<ViewAsset />} />
                </Routes>
            </MemoryRouter>
        );
        await waitFor(() => {
            const last = mockPaneProps[mockPaneProps.length - 1];
            expect(last?.isArchived).toBe(true);
            expect(last.unarchiveDisabledReason).toBe(PERMISSIONS_FAILED_REASON);
        });
        expect(mockPaneProps[mockPaneProps.length - 1].deleteDisabledReason).toBe(
            PERMISSIONS_FAILED_REASON
        );
    });

    it("a read-only role sees the archived asset with both actions disabled", async () => {
        const { pane, metadata } = await renderAs(DATABASE_READONLY_ROUTES);
        expect(pane.isArchived).toBe(true);
        expect(pane.unarchiveDisabledReason).toBeDefined();
        expect(pane.deleteDisabledReason).toBeDefined();
        expect(metadata.readOnly).toBe(true);
    });
});

// A custom role whose policies name one database, or one asset: the unscoped listing leaves the
// asset's database-scoped routes out, and the listing for the page's database and asset holds them.
describe("asset page actions for a role scoped to the asset's database or the asset", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        mockPaneProps.length = 0;
        mockMetadataProps.length = 0;
        mockDeleteModalProps.length = 0;
        mockRenderRealPane = false;
        mockFetchAsset.mockResolvedValue([
            true,
            { assetId: "a1", assetName: "Bracket", databaseId: "db1" },
        ]);
    });

    const renderScoped = async (scopedRoutes: any[]) => {
        mockFetchAllowedApiRoutes.mockImplementation(
            async (scope?: { databaseId?: string; assetId?: string }) =>
                allowedRoutesResponse(
                    scope?.databaseId === "db1" && scope?.assetId === "a1"
                        ? scopedRoutes
                        : DATABASE_READONLY_ROUTES
                )
        );
        render(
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
        return {
            pane: mockPaneProps[mockPaneProps.length - 1],
            metadata: mockMetadataProps[mockMetadataProps.length - 1],
        };
    };

    it("reads the listing for the page's database and asset", async () => {
        await renderScoped(DATABASE_USER_ROUTES);
        expect(mockFetchAllowedApiRoutes).toHaveBeenCalledWith({
            databaseId: "db1",
            assetId: "a1",
        });
    });

    it("offers Delete and the metadata editor the scoped listing allows", async () => {
        const { pane, metadata } = await renderScoped(DATABASE_USER_ROUTES);
        expect(pane.deleteDisabledReason).toBeUndefined();
        expect(metadata.readOnly).toBe(false);
    });

    it("offers Edit on the asset's own listing, which other scopes here refuse (#943)", async () => {
        mockRenderRealPane = true;
        await renderScoped(DATABASE_USER_OWN_ASSET_ROUTES);
        const edit = await screen.findByRole("button", { name: "Edit" });
        await waitFor(() => expect(edit).not.toHaveAttribute("aria-disabled", "true"));
        await screen.findByRole("button", { name: /subscribe/i });
    });

    it("keeps Delete disabled when the scoped listing refuses it", async () => {
        const { pane, metadata } = await renderScoped(DATABASE_READONLY_ROUTES);
        expect(pane.deleteDisabledReason).toBe(
            `Your role does not allow archiving or deleting this ${Synonyms.asset}.`
        );
        expect(metadata.readOnly).toBe(true);
    });
});
