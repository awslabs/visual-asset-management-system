/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Each version's Revert button in the versions table is offered only to a role whose allowed-routes
 * listing grants the route the Revert dialog calls (POST revertAssetVersion), greyed with the reason
 * otherwise. The listings are read through the real `useAllowedRoutes`; the template listings come
 * from `templateRoleRoutes.testdata.ts`.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { AssetVersionManager } from "./AssetVersionManager";
import { REVERT_VERSION_ROUTE } from "./components/RevertVersionModal";
import * as APIService from "../../../services/APIService";
import { __resetCache } from "../../../features/orchestration/permissions/useAllowedRoutes";
import {
    ADMIN_ROUTES,
    DATABASE_READONLY_ROUTES,
    DATABASE_USER_ROUTES,
    allowedRoutesResponse,
} from "../../../features/orchestration/permissions/templateRoleRoutes.testdata";
import Synonyms from "../../../synonyms";

jest.mock("../../../services/APIService", () => ({
    fetchAssetS3Files: jest.fn(() => new Promise(() => undefined)),
    fetchAllowedApiRoutes: jest.fn(),
}));
jest.mock("../../../services/AssetVersionService", () => ({
    fetchAssetVersion: jest.fn(() => new Promise(() => undefined)),
    unarchiveAssetVersion: jest.fn(),
}));
jest.mock("./hooks/useAssetVersions", () => ({
    useAssetVersions: () => ({
        loading: false,
        error: null,
        versions: [
            {
                Version: "1",
                DateModified: "2026-01-01T00:00:00Z",
                Comment: "first",
                description: "",
                createdBy: "user",
                isCurrent: false,
                isArchived: false,
                fileCount: 1,
            },
            {
                Version: "2",
                DateModified: "2026-01-02T00:00:00Z",
                Comment: "second",
                description: "",
                createdBy: "user",
                isCurrent: true,
                isArchived: false,
                fileCount: 1,
            },
        ],
        selectedVersion: null,
        selectedVersionDetails: null,
        totalVersions: 2,
        currentPage: 1,
        pageSize: 10,
        setCurrentPage: jest.fn(),
        setPageSize: jest.fn(),
        setSelectedVersion: jest.fn(),
        refreshVersions: jest.fn(),
        loadVersionDetails: jest.fn(),
        filterText: "",
        setFilterText: jest.fn(),
        sortingColumn: { sortingField: "dateModified", isDescending: true },
        setSortingColumn: jest.fn(),
        showArchivedVersions: false,
        setShowArchivedVersions: jest.fn(),
    }),
}));
jest.mock("./components/FileVersionsList", () => ({ FileVersionsList: () => null }));
jest.mock("./components/CreateAssetVersionModal", () => ({ CreateAssetVersionModal: () => null }));
jest.mock("./components/RevertVersionModal", () => ({
    ...jest.requireActual("./components/RevertVersionModal"),
    RevertVersionModal: ({ visible }: any) =>
        visible ? <div data-testid="revert-version-modal" /> : null,
}));
jest.mock("./components/EditVersionModal", () => ({ EditVersionModal: () => null }));
jest.mock("./components/ArchiveVersionModal", () => ({ ArchiveVersionModal: () => null }));
jest.mock("./AssetVersionComparison", () => ({
    __esModule: true,
    default: () => null,
    EnhancedAssetVersionComparison: () => null,
}));

const REFUSED_REASON = `Your role does not allow reverting this ${Synonyms.asset}.`;
const READ_ROUTE = {
    path: "/database/{databaseId}/assets/{assetId}",
    methods: ["GET"],
    category: "test",
};

function renderAs(routes: any[] | Promise<any>) {
    (APIService.fetchAllowedApiRoutes as jest.Mock).mockImplementation(() =>
        Array.isArray(routes) ? Promise.resolve(allowedRoutesResponse(routes)) : routes
    );
    render(
        <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
            <Routes>
                <Route
                    path="/databases/:databaseId/assets/:assetId"
                    element={<AssetVersionManager />}
                />
            </Routes>
        </MemoryRouter>
    );
}

/** The one Revert button: the current version (v2) has none. */
const revertButton = () => screen.findByRole("button", { name: "Revert" });

async function expectOffered(button: HTMLElement) {
    await waitFor(() => expect(button).not.toHaveAttribute("aria-disabled", "true"));
}

async function expectRefused(button: HTMLElement) {
    await waitFor(() => expect(button).toHaveAccessibleDescription(REFUSED_REASON));
    expect(button).toHaveAttribute("aria-disabled", "true");
}

describe("AssetVersionManager — a version's Revert button on its own route", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it("is allowed with POST revertAssetVersion alone, and its dialog opens", async () => {
        renderAs([READ_ROUTE, { path: REVERT_VERSION_ROUTE, methods: ["POST"], category: "test" }]);
        const button = await revertButton();
        await expectOffered(button);
        await userEvent.click(button);
        expect(screen.getByTestId("revert-version-modal")).toBeInTheDocument();
    });

    it("is refused without POST revertAssetVersion, whatever else the role may do; no dialog", async () => {
        renderAs(ADMIN_ROUTES.filter((route) => route.path !== REVERT_VERSION_ROUTE));
        const button = await revertButton();
        await expectRefused(button);
        await userEvent.click(button);
        expect(screen.queryByTestId("revert-version-modal")).toBeNull();
    });

    it("is refused to a database-readonly role", async () => {
        renderAs(DATABASE_READONLY_ROUTES);
        await expectRefused(await revertButton());
    });

    it("is offered to a database-user role", async () => {
        renderAs(DATABASE_USER_ROUTES);
        await expectOffered(await revertButton());
    });

    it("[control] is offered to an administrator role", async () => {
        renderAs(ADMIN_ROUTES);
        await expectOffered(await revertButton());
    });

    it("is greyed while the permission check loads", async () => {
        renderAs(new Promise(() => undefined));
        const button = await revertButton();
        expect(button).toHaveAttribute("aria-disabled", "true");
        expect(button).toHaveAccessibleDescription("Checking your permissions.");
    });

    it("is greyed when the permission check fails", async () => {
        renderAs(Promise.resolve([false, "boom"]));
        const button = await revertButton();
        await waitFor(() =>
            expect(button).toHaveAccessibleDescription(/Your permissions could not be checked/)
        );
        expect(button).toHaveAttribute("aria-disabled", "true");
    });
});
