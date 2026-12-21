/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Create Sub-Folder (POST createFolder), Delete Folder (DELETE archiveFile for its archive mode,
 * DELETE deleteFile for its permanent-delete mode) and Unarchive File(s) (POST unarchiveFile) are each
 * offered only to a role whose allowed-routes listing grants the route that action calls, greyed with
 * the reason otherwise, while the menus stay in place. The listings are read through the real
 * `useAllowedRoutes`; the template listings come from `templateRoleRoutes.testdata.ts`.
 */
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { FileDetailsPanel } from "./FileDetailsPanel";
import { FileManagerContext } from "./FileTreeView";
import { AssetDetailContext } from "../../../context/AssetDetailContext";
import type { FileManagerState, FileTree } from "../types/FileManagerTypes";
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
    createFolder: jest.fn(),
    downloadAsset: jest.fn(),
    fetchAsset: jest.fn(),
    fetchFileInfo: jest.fn(),
    fetchAllowedApiRoutes: jest.fn(),
}));
jest.mock("../../../services/FileOperationsService", () => ({
    archiveFile: jest.fn(),
    deleteAssetPreview: jest.fn(),
}));
jest.mock("../../../visualizerPlugin/core/useViewerRegistryReady", () => ({
    useViewerRegistryReady: () => false,
}));
jest.mock("../../../visualizerPlugin/core/viewableExtensions", () => ({
    isViewableExtension: () => false,
    isViewableFilename: () => false,
    areFilenamesViewableTogether: () => false,
    areFilesComparableTogether: () => false,
    extensionOfFilename: () => undefined,
}));
jest.mock("../../../visualizerPlugin/components/EyeIconSvg", () => ({ EYE_ICON_SVG: null }));
jest.mock("../../metadata/FileMetadata", () => ({ __esModule: true, default: () => null }));
jest.mock("../modals/CreateFolderModal", () => ({
    CreateFolderModal: ({ visible }: any) =>
        visible ? <div data-testid="create-folder-modal" /> : null,
}));
jest.mock("../../modals/AssetDeleteModal", () => ({
    __esModule: true,
    default: ({ visible, forceDeleteMode, canPermanentlyDelete }: any) =>
        visible ? (
            <div data-testid="delete-modal">{`force:${!!forceDeleteMode} permanent:${String(
                canPermanentlyDelete
            )}`}</div>
        ) : null,
}));
jest.mock("../../modals/UnarchiveFileModal", () => ({
    __esModule: true,
    default: ({ visible, selectedFiles }: any) =>
        visible ? <div data-testid="unarchive-modal">{`files:${selectedFiles.length}`}</div> : null,
}));
jest.mock("../modals/MoveFilesModal", () => ({ MoveFilesModal: () => null }));
jest.mock("../modals/FileVersionsModal", () => ({ FileVersionsModal: () => null }));
jest.mock("../modals/AssetHistoryModal", () => ({ AssetHistoryModal: () => null }));
jest.mock("../modals/SetPrimaryTypeModal", () => ({ SetPrimaryTypeModal: () => null }));
jest.mock("../modals/ShareUrlsModal", () => ({ ShareUrlsModal: () => null }));
jest.mock("../modals/RenameFileModal", () => ({ RenameFileModal: () => null }));
jest.mock("../modals/FileViewerModal", () => ({ __esModule: true, default: () => null }));
jest.mock("../../zipDownloads/CreateZipDownloadModal", () => ({
    __esModule: true,
    default: () => null,
}));
jest.mock("./AssetPreviewThumbnail", () => ({ __esModule: true, default: () => null }));
jest.mock("./FilePreviewThumbnail", () => ({ __esModule: true, default: () => null }));
jest.mock("./PreviewModal", () => ({ __esModule: true, default: () => null }));
jest.mock("./AutomationActions", () => ({ __esModule: true, default: () => null }));

const CREATE_FOLDER_ROUTE = "/database/{databaseId}/assets/{assetId}/createFolder";
const ARCHIVE_ROUTE = "/database/{databaseId}/assets/{assetId}/archiveFile";
const PERMANENT_DELETE_ROUTE = "/database/{databaseId}/assets/{assetId}/deleteFile";
const UNARCHIVE_ROUTE = "/database/{databaseId}/assets/{assetId}/unarchiveFile";

const CREATE_FOLDER_REASON = /does not allow creating folders/;
const DELETE_FOLDER_REASON = /does not allow deleting folders/;
const UNARCHIVE_REASON = `Your role does not allow unarchiving files of this ${Synonyms.asset}.`;
const LOADING_REASON = /Checking your permissions/;

const node = (over: Partial<FileTree>): FileTree => ({
    name: "n",
    displayName: "n",
    relativePath: "/n",
    keyPrefix: "a1/n",
    level: 1,
    expanded: false,
    subTree: [],
    versionId: "v1",
    isArchived: false,
    isFolder: false,
    ...over,
});

const fileA = node({ name: "a.glb", displayName: "a.glb", relativePath: "/sub/a.glb" });
const folder = node({
    name: "sub",
    displayName: "sub",
    relativePath: "/sub/",
    keyPrefix: "a1/sub/",
    isFolder: true,
    subTree: [fileA],
});
const root = node({
    name: "Asset",
    displayName: "Asset",
    relativePath: "/",
    keyPrefix: "/",
    level: 0,
    isFolder: true,
    subTree: [folder],
});
const archivedA = node({
    name: "old.glb",
    displayName: "old.glb",
    relativePath: "/old.glb",
    isArchived: true,
});
const archivedB = node({
    name: "older.glb",
    displayName: "older.glb",
    relativePath: "/older.glb",
    isArchived: true,
});

const READ_ROUTE = {
    path: "/database/{databaseId}/assets/{assetId}",
    methods: ["GET"],
    category: "test",
};
/** Reading the asset plus these routes and methods. */
const only = (...grants: [string, string][]) => [
    READ_ROUTE,
    ...grants.map(([path, method]) => ({ path, methods: [method], category: "test" })),
];
/** The administrator listing without these routes. */
const allBut = (...paths: string[]) => ADMIN_ROUTES.filter((route) => !paths.includes(route.path));

function stateFor(selected: FileTree[]): FileManagerState {
    return {
        fileTree: root,
        unfilteredFileTree: root,
        selectedItem: selected[0],
        selectedItems: selected,
        selectedItemPath: selected[0].relativePath,
        selectedItemPaths: selected.map((item) => item.relativePath),
        multiSelectMode: selected.length > 1,
        lastSelectedIndex: 0,
        assetId: "a1",
        databaseId: "db1",
        loading: false,
        loadingPhase: "complete",
        loadingProgress: { current: 1, total: 1 },
        error: null,
        searchTerm: "",
        searchResults: [],
        isSearching: false,
        refreshTrigger: 0,
        showArchived: true,
        showNonIncluded: false,
        flattenedItems: selected,
        totalAssetSize: 1,
        paginationTokens: { basic: null, detailed: null },
        expandedFolders: new Set<string>(),
        readOnly: false,
        assetVersionId: undefined,
    };
}

function renderAs(routes: any[] | Promise<any>, selected: FileTree[]) {
    (APIService.fetchAllowedApiRoutes as jest.Mock).mockImplementation(() =>
        Array.isArray(routes) ? Promise.resolve(allowedRoutesResponse(routes)) : routes
    );
    render(
        <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
            <Routes>
                <Route
                    path="/databases/:databaseId/assets/:assetId"
                    element={
                        <AssetDetailContext.Provider
                            value={{ state: {} as any, dispatch: jest.fn() }}
                        >
                            <FileManagerContext.Provider
                                value={{
                                    state: stateFor(selected),
                                    dispatch: jest.fn(),
                                    onViewExecution: undefined,
                                }}
                            >
                                <FileDetailsPanel />
                            </FileManagerContext.Provider>
                        </AssetDetailContext.Provider>
                    }
                />
            </Routes>
        </MemoryRouter>
    );
}

/** Waits for the role's listing to land. */
async function listingLoaded() {
    await waitFor(() => expect(APIService.fetchAllowedApiRoutes).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 0));
}

async function openMenu(name: string | RegExp) {
    await listingLoaded();
    await userEvent.click(await screen.findByRole("button", { name }));
}
const openAssetOperations = () => openMenu(`${Synonyms.Asset} Operations`);
const openFolderOperations = () => openMenu("Folder Operations");

const item = (name: string) => screen.getByRole("menuitem", { name: new RegExp(name) });
function expectGreyed(name: string, reason: RegExp) {
    const menuItem = item(name);
    expect(menuItem).toHaveAttribute("aria-disabled", "true");
    expect(within(menuItem.closest("li") as HTMLElement).getByText(reason)).toBeInTheDocument();
}
function expectEnabled(name: string) {
    expect(item(name)).not.toHaveAttribute("aria-disabled", "true");
}

async function unarchiveButton(name: RegExp) {
    await listingLoaded();
    return screen.findByRole("button", { name });
}

describe("FileDetailsPanel — folder and unarchive actions, each on its own route", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
        (APIService.fetchAsset as jest.Mock).mockResolvedValue({
            assetId: "a1",
            isDistributable: true,
        });
        (APIService.fetchFileInfo as jest.Mock).mockResolvedValue([false, null]);
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it("Create Sub-Folder at the asset root: allowed with POST createFolder alone, and its dialog opens", async () => {
        renderAs(only([CREATE_FOLDER_ROUTE, "POST"]), [root]);
        await openAssetOperations();
        expectEnabled("Create Sub-Folder");
        await userEvent.click(item("Create Sub-Folder"));
        expect(screen.getByTestId("create-folder-modal")).toBeInTheDocument();
    });

    it("Create Sub-Folder at the asset root: refused without POST createFolder, the menu stays", async () => {
        renderAs(allBut(CREATE_FOLDER_ROUTE), [root]);
        await openAssetOperations();
        expectGreyed("Create Sub-Folder", CREATE_FOLDER_REASON);
        await userEvent.click(item("Create Sub-Folder"));
        expect(screen.queryByTestId("create-folder-modal")).toBeNull();
    });

    it("Create Sub-Folder in a folder: allowed with POST createFolder alone; Delete Folder is greyed", async () => {
        renderAs(only([CREATE_FOLDER_ROUTE, "POST"]), [folder]);
        await openFolderOperations();
        expectEnabled("Create Sub-Folder");
        expectGreyed("Delete Folder", DELETE_FOLDER_REASON);
        await userEvent.click(item("Create Sub-Folder"));
        expect(screen.getByTestId("create-folder-modal")).toBeInTheDocument();
    });

    it("Create Sub-Folder in a folder: refused without POST createFolder; Delete Folder stays enabled", async () => {
        renderAs(allBut(CREATE_FOLDER_ROUTE), [folder]);
        await openFolderOperations();
        expectGreyed("Create Sub-Folder", CREATE_FOLDER_REASON);
        expectEnabled("Delete Folder");
    });

    it("Delete Folder: allowed with DELETE archiveFile alone; the dialog opens on archive, without permanent delete", async () => {
        renderAs(only([ARCHIVE_ROUTE, "DELETE"]), [folder]);
        await openFolderOperations();
        expectEnabled("Delete Folder");
        expectGreyed("Create Sub-Folder", CREATE_FOLDER_REASON);
        await userEvent.click(item("Delete Folder"));
        expect(screen.getByTestId("delete-modal")).toHaveTextContent("force:false permanent:false");
    });

    it("Delete Folder: allowed with DELETE deleteFile alone; the dialog opens on permanent delete only", async () => {
        renderAs(only([PERMANENT_DELETE_ROUTE, "DELETE"]), [folder]);
        await openFolderOperations();
        expectEnabled("Delete Folder");
        await userEvent.click(item("Delete Folder"));
        expect(screen.getByTestId("delete-modal")).toHaveTextContent("force:true permanent:true");
    });

    it("Delete Folder on an archived folder: greyed for a role with DELETE archiveFile alone (#2473)", async () => {
        const archivedFolder = { ...folder, isArchived: true };
        renderAs(only([ARCHIVE_ROUTE, "DELETE"]), [archivedFolder]);
        await openFolderOperations();
        expectGreyed("Delete Folder", /does not allow permanently deleting files/);
        await userEvent.click(item("Delete Folder"));
        expect(screen.queryByTestId("delete-modal")).toBeNull();
    });

    it("Delete Folder on an archived folder: allowed with DELETE deleteFile, and the dialog opens on permanent delete (#2473)", async () => {
        const archivedFolder = { ...folder, isArchived: true };
        renderAs(only([PERMANENT_DELETE_ROUTE, "DELETE"]), [archivedFolder]);
        await openFolderOperations();
        expectEnabled("Delete Folder");
        await userEvent.click(item("Delete Folder"));
        expect(screen.getByTestId("delete-modal")).toHaveTextContent("force:true permanent:true");
    });

    it("Delete Folder: refused without DELETE archiveFile and DELETE deleteFile; Create Sub-Folder stays enabled", async () => {
        renderAs(allBut(ARCHIVE_ROUTE, PERMANENT_DELETE_ROUTE), [folder]);
        await openFolderOperations();
        expectGreyed("Delete Folder", DELETE_FOLDER_REASON);
        expectEnabled("Create Sub-Folder");
        await userEvent.click(item("Delete Folder"));
        expect(screen.queryByTestId("delete-modal")).toBeNull();
    });

    it("Unarchive File: allowed with POST unarchiveFile alone, and its dialog opens", async () => {
        renderAs(only([UNARCHIVE_ROUTE, "POST"]), [archivedA]);
        const button = await unarchiveButton(/^Unarchive File$/);
        expect(button).not.toHaveAttribute("aria-disabled", "true");
        await userEvent.click(button);
        expect(screen.getByTestId("unarchive-modal")).toHaveTextContent("files:1");
    });

    it("Unarchive File: refused without POST unarchiveFile, with its reason; no dialog", async () => {
        renderAs(allBut(UNARCHIVE_ROUTE), [archivedA]);
        const button = await unarchiveButton(/^Unarchive File$/);
        expect(button).toHaveAttribute("aria-disabled", "true");
        expect(button).toHaveAccessibleDescription(UNARCHIVE_REASON);
        await userEvent.click(button);
        expect(screen.queryByTestId("unarchive-modal")).toBeNull();
    });

    it("Unarchive Files: allowed with POST unarchiveFile alone, and its dialog opens for both files", async () => {
        renderAs(only([UNARCHIVE_ROUTE, "POST"]), [archivedA, archivedB]);
        const button = await unarchiveButton(/^Unarchive Files$/);
        expect(button).not.toHaveAttribute("aria-disabled", "true");
        await userEvent.click(button);
        expect(screen.getByTestId("unarchive-modal")).toHaveTextContent("files:2");
    });

    it("Unarchive Files: refused without POST unarchiveFile, with its reason; no dialog", async () => {
        renderAs(allBut(UNARCHIVE_ROUTE), [archivedA, archivedB]);
        const button = await unarchiveButton(/^Unarchive Files$/);
        expect(button).toHaveAttribute("aria-disabled", "true");
        expect(button).toHaveAccessibleDescription(UNARCHIVE_REASON);
        await userEvent.click(button);
        expect(screen.queryByTestId("unarchive-modal")).toBeNull();
    });
});

describe("FileDetailsPanel — folder and unarchive actions by template role", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
        (APIService.fetchAsset as jest.Mock).mockResolvedValue({
            assetId: "a1",
            isDistributable: true,
        });
        (APIService.fetchFileInfo as jest.Mock).mockResolvedValue([false, null]);
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it("greys Create Sub-Folder and Delete Folder for a database-readonly role, with reasons", async () => {
        renderAs(DATABASE_READONLY_ROUTES, [folder]);
        await openFolderOperations();
        expectGreyed("Create Sub-Folder", CREATE_FOLDER_REASON);
        expectGreyed("Delete Folder", DELETE_FOLDER_REASON);
    });

    it("greys the asset root's Create Sub-Folder for a database-readonly role", async () => {
        renderAs(DATABASE_READONLY_ROUTES, [root]);
        await openAssetOperations();
        expectGreyed("Create Sub-Folder", CREATE_FOLDER_REASON);
    });

    it("greys Unarchive File for a database-readonly role", async () => {
        renderAs(DATABASE_READONLY_ROUTES, [archivedA]);
        const button = await unarchiveButton(/^Unarchive File$/);
        expect(button).toHaveAccessibleDescription(UNARCHIVE_REASON);
    });

    it("offers a database-user role Create Sub-Folder, and Delete Folder on archive", async () => {
        renderAs(DATABASE_USER_ROUTES, [folder]);
        await openFolderOperations();
        expectEnabled("Create Sub-Folder");
        expectEnabled("Delete Folder");
        await userEvent.click(item("Delete Folder"));
        expect(screen.getByTestId("delete-modal")).toHaveTextContent("force:false permanent:false");
    });

    it("offers a database-user role Unarchive Files", async () => {
        renderAs(DATABASE_USER_ROUTES, [archivedA, archivedB]);
        const button = await unarchiveButton(/^Unarchive Files$/);
        expect(button).not.toHaveAttribute("aria-disabled", "true");
    });

    it("[control] offers an administrator role every folder item", async () => {
        renderAs(ADMIN_ROUTES, [folder]);
        await openFolderOperations();
        expectEnabled("Create Sub-Folder");
        expectEnabled("Delete Folder");
    });

    it("greys the folder items while the permission check loads", async () => {
        renderAs(new Promise(() => undefined), [folder]);
        await userEvent.click(await screen.findByRole("button", { name: "Folder Operations" }));
        expectGreyed("Create Sub-Folder", LOADING_REASON);
        expectGreyed("Delete Folder", LOADING_REASON);
    });
});
