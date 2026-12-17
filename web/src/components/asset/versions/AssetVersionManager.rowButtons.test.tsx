/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Each row button of the versions table (Edit, Download, Archive, Unarchive) is offered only to a role
 * whose allowed-routes listing grants the route its own action calls, and is greyed with its reason
 * otherwise:
 *
 * - Edit: PUT .../assetversions/{assetVersionId} (the Edit dialog's Save)
 * - Download: GET .../getVersion/{assetVersionId} (the Download dialog's file list) and
 *   POST .../download (the download page's file links)
 * - Archive: POST .../assetversions/{assetVersionId}/archive (the Archive dialog)
 * - Unarchive: POST .../assetversions/{assetVersionId}/unarchive (the row's own request)
 *
 * The listings are read through the real `useAllowedRoutes`; the template listings come from
 * `templateRoleRoutes.testdata.ts`.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { AssetVersionManager } from "./AssetVersionManager";
import {
    ARCHIVE_VERSION_ROUTE,
    DOWNLOAD_ROUTE,
    EDIT_VERSION_ROUTE,
    GET_VERSION_ROUTE,
    UNARCHIVE_VERSION_ROUTE,
} from "./versionRoutes";
import * as APIService from "../../../services/APIService";
import * as AssetVersionService from "../../../services/AssetVersionService";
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
    unarchiveAssetVersion: jest.fn(() => new Promise(() => undefined)),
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
            {
                Version: "3",
                DateModified: "2026-01-03T00:00:00Z",
                Comment: "third",
                description: "",
                createdBy: "user",
                isCurrent: false,
                isArchived: true,
                fileCount: 1,
            },
        ],
        selectedVersion: null,
        selectedVersionDetails: null,
        totalVersions: 3,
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
        showArchivedVersions: true,
        setShowArchivedVersions: jest.fn(),
    }),
}));
jest.mock("./components/FileVersionsList", () => ({ FileVersionsList: () => null }));
jest.mock("./components/CreateAssetVersionModal", () => ({ CreateAssetVersionModal: () => null }));
jest.mock("./components/RevertVersionModal", () => ({
    ...jest.requireActual("./components/RevertVersionModal"),
    RevertVersionModal: () => null,
}));
jest.mock("./components/EditVersionModal", () => ({
    EditVersionModal: ({ visible }: any) =>
        visible ? <div data-testid="edit-version-modal" /> : null,
}));
jest.mock("./components/ArchiveVersionModal", () => ({
    ArchiveVersionModal: ({ visible }: any) =>
        visible ? <div data-testid="archive-version-modal" /> : null,
}));
jest.mock("./AssetVersionComparison", () => ({
    __esModule: true,
    default: () => null,
    EnhancedAssetVersionComparison: () => null,
}));

const REASONS = {
    edit: `Your role does not allow editing versions of this ${Synonyms.asset}.`,
    download: `Your role does not allow downloading this ${Synonyms.asset}'s files.`,
    archive: `Your role does not allow archiving versions of this ${Synonyms.asset}.`,
    unarchive: `Your role does not allow unarchiving versions of this ${Synonyms.asset}.`,
};
type Action = keyof typeof REASONS;

const READ_ROUTE = {
    path: "/database/{databaseId}/assets/{assetId}",
    methods: ["GET"],
    category: "test",
};
const listed = (path: string, method: string) => ({ path, methods: [method], category: "test" });

/** The routes each action needs, as a role's listing would name them. */
const ACTION_ROUTES: Record<Action, ReturnType<typeof listed>[]> = {
    edit: [listed(EDIT_VERSION_ROUTE, "PUT")],
    download: [listed(GET_VERSION_ROUTE, "GET"), listed(DOWNLOAD_ROUTE, "POST")],
    archive: [listed(ARCHIVE_VERSION_ROUTE, "POST")],
    unarchive: [listed(UNARCHIVE_VERSION_ROUTE, "POST")],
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

/** Every button of one action, one per row that shows it. */
async function buttons(action: Action): Promise<HTMLElement[]> {
    switch (action) {
        case "edit":
            return screen.findAllByRole("button", { name: /^Edit version / });
        case "download":
            return screen.findAllByRole("button", { name: /^Download 1 / });
        case "archive":
            return screen.findAllByRole("button", { name: /^Archive version / });
        case "unarchive":
            return screen.findAllByRole("button", { name: /^Unarchive version / });
    }
}

async function expectOffered(action: Action) {
    const found = await buttons(action);
    for (const button of found) {
        await waitFor(() => expect(button).not.toHaveAttribute("aria-disabled", "true"));
    }
}

async function expectRefused(action: Action) {
    const found = await buttons(action);
    for (const button of found) {
        await waitFor(() => expect(button).toHaveAccessibleDescription(REASONS[action]));
        expect(button).toHaveAttribute("aria-disabled", "true");
    }
}

const ACTIONS: Action[] = ["edit", "download", "archive", "unarchive"];

describe("AssetVersionManager — each version row button on its own route", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it("shows each row the buttons its state allows", async () => {
        renderAs(ADMIN_ROUTES);
        expect(await buttons("edit")).toHaveLength(3);
        expect(await buttons("download")).toHaveLength(3);
        expect((await buttons("archive")).map((b) => b.getAttribute("aria-label"))).toEqual([
            "Archive version 1",
        ]);
        expect((await buttons("unarchive")).map((b) => b.getAttribute("aria-label"))).toEqual([
            "Unarchive version 3",
        ]);
    });

    describe.each(ACTIONS)("%s", (action) => {
        it("is offered with its own route alone, and every other action is refused", async () => {
            renderAs([READ_ROUTE, ...ACTION_ROUTES[action]]);
            await expectOffered(action);
            for (const other of ACTIONS.filter((a) => a !== action)) {
                await expectRefused(other);
            }
        });

        it("is refused without its route, whatever else the role may do", async () => {
            const own = new Set(ACTION_ROUTES[action].map((route) => route.path));
            renderAs(ADMIN_ROUTES.filter((route) => !own.has(route.path)));
            await expectRefused(action);
            for (const other of ACTIONS.filter((a) => a !== action)) {
                await expectOffered(other);
            }
        });
    });

    it("refuses Download with the version read but not the download request", async () => {
        renderAs([READ_ROUTE, listed(GET_VERSION_ROUTE, "GET")]);
        await expectRefused("download");
    });

    it("refuses Download with the download request but not the version read", async () => {
        renderAs([READ_ROUTE, listed(DOWNLOAD_ROUTE, "POST")]);
        await expectRefused("download");
    });

    it("offers Edit and Unarchive and refuses Download and Archive to a role granted only those two", async () => {
        renderAs([READ_ROUTE, ...ACTION_ROUTES.edit, ...ACTION_ROUTES.unarchive]);
        await expectOffered("edit");
        await expectOffered("unarchive");
        await expectRefused("download");
        await expectRefused("archive");
    });

    it("opens each allowed action's dialog or request", async () => {
        (AssetVersionService.fetchAssetVersion as jest.Mock).mockClear();
        renderAs(ADMIN_ROUTES);
        await expectOffered("edit");

        await userEvent.click((await buttons("edit"))[0]);
        expect(screen.getByTestId("edit-version-modal")).toBeInTheDocument();

        await userEvent.click((await buttons("archive"))[0]);
        expect(screen.getByTestId("archive-version-modal")).toBeInTheDocument();

        await userEvent.click((await buttons("unarchive"))[0]);
        expect(AssetVersionService.unarchiveAssetVersion).toHaveBeenCalledWith({
            databaseId: "db1",
            assetId: "a1",
            assetVersionId: "3",
        });

        await userEvent.click((await buttons("download"))[0]);
        expect(AssetVersionService.fetchAssetVersion).toHaveBeenCalledTimes(1);
    });

    it("opens nothing and sends nothing for a refused action", async () => {
        renderAs(DATABASE_READONLY_ROUTES);
        await expectRefused("edit");

        await userEvent.click((await buttons("edit"))[0]);
        await userEvent.click((await buttons("archive"))[0]);
        await userEvent.click((await buttons("unarchive"))[0]);

        expect(screen.queryByTestId("edit-version-modal")).toBeNull();
        expect(screen.queryByTestId("archive-version-modal")).toBeNull();
        expect(AssetVersionService.unarchiveAssetVersion).not.toHaveBeenCalled();
    });

    it("lets a database-readonly role download, and refuses it Edit, Archive and Unarchive", async () => {
        renderAs(DATABASE_READONLY_ROUTES);
        await expectOffered("download");
        await expectRefused("edit");
        await expectRefused("archive");
        await expectRefused("unarchive");
    });

    it("offers Download, Archive and Unarchive to a database-user role", async () => {
        // Its PUT (Edit) is granted for its own database only, which this unscoped test listing
        // cannot name; the page's listing is scoped to the asset's database on a deployment.
        renderAs(DATABASE_USER_ROUTES);
        await expectOffered("download");
        await expectOffered("archive");
        await expectOffered("unarchive");
    });

    it("[control] offers every action to an administrator role", async () => {
        renderAs(ADMIN_ROUTES);
        for (const action of ACTIONS) {
            await expectOffered(action);
        }
    });

    it("greys every action while the permission check loads", async () => {
        renderAs(new Promise(() => undefined));
        for (const action of ACTIONS) {
            for (const button of await buttons(action)) {
                expect(button).toHaveAttribute("aria-disabled", "true");
                expect(button).toHaveAccessibleDescription("Checking your permissions.");
            }
        }
    });

    it("greys every action when the permission check fails", async () => {
        renderAs(Promise.resolve([false, "boom"]));
        for (const action of ACTIONS) {
            for (const button of await buttons(action)) {
                await waitFor(() =>
                    expect(button).toHaveAccessibleDescription(
                        /Your permissions could not be checked/
                    )
                );
                expect(button).toHaveAttribute("aria-disabled", "true");
            }
        }
    });
});
