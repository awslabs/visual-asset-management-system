/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The File Operations menu offers Rename, Move/Copy and Delete only to a role whose allowed-routes
 * listing grants the route each dialog calls (POST moveFile for Rename and a move, POST copyFile for
 * a copy, DELETE archiveFile or DELETE deleteFile for Delete, whose dialog opens on permanent delete
 * when only deleteFile is allowed), greyed with the reason otherwise. Set Primary Type is not gated.
 * The listings are the shipped templates' (`templateRoleRoutes.testdata.ts`), read through the
 * real `useAllowedRoutes`.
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
jest.mock("../modals/CreateFolderModal", () => ({ CreateFolderModal: () => null }));
jest.mock("../../modals/AssetDeleteModal", () => ({
    __esModule: true,
    default: ({ visible, forceDeleteMode, canPermanentlyDelete, selectedFiles }: any) =>
        visible ? (
            <div data-testid="delete-modal">{`force:${!!forceDeleteMode} permanent:${String(
                canPermanentlyDelete
            )} files:${selectedFiles.length}`}</div>
        ) : null,
}));
jest.mock("../../modals/UnarchiveFileModal", () => ({ __esModule: true, default: () => null }));
jest.mock("../modals/MoveFilesModal", () => ({
    MoveFilesModal: ({ visible, canMove, canCopy }: any) =>
        visible ? <div data-testid="move-modal">{`move:${canMove} copy:${canCopy}`}</div> : null,
}));
jest.mock("../modals/FileVersionsModal", () => ({ FileVersionsModal: () => null }));
jest.mock("../modals/AssetHistoryModal", () => ({ AssetHistoryModal: () => null }));
jest.mock("../modals/SetPrimaryTypeModal", () => ({
    SetPrimaryTypeModal: ({ visible }: any) =>
        visible ? <div data-testid="primary-type-modal" /> : null,
}));
jest.mock("../modals/ShareUrlsModal", () => ({ ShareUrlsModal: () => null }));
jest.mock("../modals/RenameFileModal", () => ({
    RenameFileModal: ({ visible }: any) => (visible ? <div data-testid="rename-modal" /> : null),
}));
jest.mock("../modals/FileViewerModal", () => ({ __esModule: true, default: () => null }));
jest.mock("../../zipDownloads/CreateZipDownloadModal", () => ({
    __esModule: true,
    default: () => null,
}));
jest.mock("./AssetPreviewThumbnail", () => ({ __esModule: true, default: () => null }));
jest.mock("./FilePreviewThumbnail", () => ({ __esModule: true, default: () => null }));
jest.mock("./PreviewModal", () => ({ __esModule: true, default: () => null }));
jest.mock("./AutomationActions", () => ({ __esModule: true, default: () => null }));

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

const root = node({
    name: "Asset",
    displayName: "Asset",
    relativePath: "/",
    keyPrefix: "/",
    level: 0,
    isFolder: true,
});
const fileA = node({ name: "a.glb", displayName: "a.glb", relativePath: "/a.glb" });
const fileB = node({ name: "b.glb", displayName: "b.glb", relativePath: "/b.glb" });

/** A custom role that may archive and copy files, but not move or rename them. */
const ARCHIVE_AND_COPY_ROUTES = [
    { path: "/database/{databaseId}/assets/{assetId}", methods: ["GET"], category: "test" },
    {
        path: "/database/{databaseId}/assets/{assetId}/archiveFile",
        methods: ["DELETE"],
        category: "test",
    },
    {
        path: "/database/{databaseId}/assets/{assetId}/copyFile",
        methods: ["POST"],
        category: "test",
    },
];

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
        showArchived: false,
        showNonIncluded: false,
        flattenedItems: selected,
        totalAssetSize: 1,
        paginationTokens: { basic: null, detailed: null },
        expandedFolders: new Set<string>(),
        readOnly: false,
        assetVersionId: undefined,
    };
}

function renderAs(
    routes: any[] | Promise<any> | ((scope?: { databaseId?: string; assetId?: string }) => any[]),
    selected: FileTree[]
) {
    const listing = (APIService.fetchAllowedApiRoutes as jest.Mock).mockImplementation((scope) =>
        typeof routes === "function"
            ? Promise.resolve(allowedRoutesResponse(routes(scope)))
            : Array.isArray(routes)
            ? Promise.resolve(allowedRoutesResponse(routes))
            : routes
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
    return listing;
}

/** Opens File Operations once the role's listing has landed. */
async function openFileOperations() {
    await waitFor(() => expect(APIService.fetchAllowedApiRoutes).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 0));
    await userEvent.click(await screen.findByRole("button", { name: "File Operations" }));
}

const item = (name: string) => screen.getByRole("menuitem", { name: new RegExp(name) });

function expectGreyed(name: string, reason: RegExp) {
    const menuItem = item(name);
    expect(menuItem).toHaveAttribute("aria-disabled", "true");
    expect(within(menuItem.closest("li") as HTMLElement).getByText(reason)).toBeInTheDocument();
}

function expectEnabled(name: string) {
    expect(item(name)).not.toHaveAttribute("aria-disabled", "true");
}

describe("FileDetailsPanel — File Operations by role", () => {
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

    it("greys Rename, Move/Copy and Delete for a database-readonly role, with reasons", async () => {
        renderAs(DATABASE_READONLY_ROUTES, [fileA]);
        await openFileOperations();

        expectGreyed("Rename File", /does not allow renaming files/);
        expectGreyed("Move/Copy File", /does not allow moving or copying files/);
        expectGreyed("Delete File", /does not allow deleting files/);
        await userEvent.click(item("Delete File"));
        expect(screen.queryByTestId("delete-modal")).toBeNull();
    });

    it("keeps Set Primary Type for a database-user role, whose PUT grant the listing does not report", async () => {
        renderAs(DATABASE_USER_ROUTES, [fileA]);
        await openFileOperations();

        expectEnabled("Set Primary Type");
        await userEvent.click(item("Set Primary Type"));
        expect(screen.getByTestId("primary-type-modal")).toBeInTheDocument();
    });

    it("greys Move/Copy Files and Delete Files of a multi-file selection for a database-readonly role", async () => {
        renderAs(DATABASE_READONLY_ROUTES, [fileA, fileB]);
        await openFileOperations();

        expectGreyed("Move/Copy Files", /does not allow moving or copying files/);
        expectGreyed("Delete Files", /does not allow deleting files/);
    });

    it("offers every item to a database-user role, and Delete File opens its dialog", async () => {
        renderAs(DATABASE_USER_ROUTES, [fileA]);
        await openFileOperations();

        expectEnabled("Rename File");
        expectEnabled("Move/Copy File");
        expectEnabled("Delete File");
        await userEvent.click(item("Delete File"));
        expect(screen.getByTestId("delete-modal")).toBeInTheDocument();
    });

    it("[control] offers every item to an administrator role, and Rename File opens its dialog", async () => {
        renderAs(ADMIN_ROUTES, [fileA]);
        await openFileOperations();

        expectEnabled("Set Primary Type");
        expectEnabled("Rename File");
        expectEnabled("Move/Copy File");
        expectEnabled("Delete File");
        await userEvent.click(item("Rename File"));
        expect(screen.getByTestId("rename-modal")).toBeInTheDocument();
    });

    it("offers a role that may copy but not move Move/Copy, with only copy allowed in the dialog", async () => {
        renderAs(ARCHIVE_AND_COPY_ROUTES, [fileA]);
        await openFileOperations();

        expectGreyed("Rename File", /does not allow renaming files/);
        expectEnabled("Delete File");
        await userEvent.click(item("Move/Copy File"));
        expect(screen.getByTestId("move-modal")).toHaveTextContent("move:false copy:true");
    });

    it("greys the gated items while the permission check loads", async () => {
        renderAs(new Promise(() => undefined), [fileA]);
        await userEvent.click(await screen.findByRole("button", { name: "File Operations" }));

        expectGreyed("Rename File", /Checking your permissions/);
        expectGreyed("Delete File", /Checking your permissions/);
        expectEnabled("Set Primary Type");
    });
});

const MOVE_ROUTE = "/database/{databaseId}/assets/{assetId}/moveFile";
const COPY_ROUTE = "/database/{databaseId}/assets/{assetId}/copyFile";
const ARCHIVE_ROUTE = "/database/{databaseId}/assets/{assetId}/archiveFile";
const PERMANENT_DELETE_ROUTE = "/database/{databaseId}/assets/{assetId}/deleteFile";
const READ_ROUTE = {
    path: "/database/{databaseId}/assets/{assetId}",
    methods: ["GET"],
    category: "test",
};
/** Only this route on top of reading the asset. */
const only = (path: string, method: string) => [
    READ_ROUTE,
    { path, methods: [method], category: "test" },
];
/** The administrator listing without this one route. */
const allBut = (path: string) => ADMIN_ROUTES.filter((route) => route.path !== path);

describe("FileDetailsPanel — each File Operations action on its own route", () => {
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

    it("Rename File: allowed with POST moveFile alone, and its dialog opens", async () => {
        renderAs(only(MOVE_ROUTE, "POST"), [fileA]);
        await openFileOperations();

        expectEnabled("Rename File");
        await userEvent.click(item("Rename File"));
        expect(screen.getByTestId("rename-modal")).toBeInTheDocument();
    });

    it("Rename File: refused without POST moveFile, whatever else the role may do", async () => {
        renderAs(allBut(MOVE_ROUTE), [fileA]);
        await openFileOperations();

        expectGreyed("Rename File", /does not allow renaming files/);
        await userEvent.click(item("Rename File"));
        expect(screen.queryByTestId("rename-modal")).toBeNull();
    });

    it("Move: allowed with POST moveFile alone; the item opens a dialog that offers move only", async () => {
        renderAs(only(MOVE_ROUTE, "POST"), [fileA]);
        await openFileOperations();

        expectEnabled("Move/Copy File");
        await userEvent.click(item("Move/Copy File"));
        expect(screen.getByTestId("move-modal")).toHaveTextContent("move:true copy:false");
    });

    it("Move: refused without POST moveFile; the item still opens for copy", async () => {
        renderAs(allBut(MOVE_ROUTE), [fileA]);
        await openFileOperations();

        expectEnabled("Move/Copy File");
        await userEvent.click(item("Move/Copy File"));
        expect(screen.getByTestId("move-modal")).toHaveTextContent("move:false copy:true");
    });

    it("Copy: allowed with POST copyFile alone; the item opens a dialog that offers copy only", async () => {
        renderAs(only(COPY_ROUTE, "POST"), [fileA]);
        await openFileOperations();

        expectEnabled("Move/Copy File");
        expectGreyed("Rename File", /does not allow renaming files/);
        await userEvent.click(item("Move/Copy File"));
        expect(screen.getByTestId("move-modal")).toHaveTextContent("move:false copy:true");
    });

    it("Copy: refused without POST copyFile; the item still opens for move", async () => {
        renderAs(allBut(COPY_ROUTE), [fileA]);
        await openFileOperations();

        expectEnabled("Move/Copy File");
        await userEvent.click(item("Move/Copy File"));
        expect(screen.getByTestId("move-modal")).toHaveTextContent("move:true copy:false");
    });

    it("Move/Copy File: greyed only when both move and copy are refused", async () => {
        renderAs(
            allBut(MOVE_ROUTE).filter((route) => route.path !== COPY_ROUTE),
            [fileA]
        );
        await openFileOperations();

        expectGreyed("Move/Copy File", /does not allow moving or copying files/);
        expectEnabled("Delete File");
    });

    it("Delete File: allowed with DELETE archiveFile alone; the dialog opens on archive, without permanent delete", async () => {
        renderAs(only(ARCHIVE_ROUTE, "DELETE"), [fileA]);
        await openFileOperations();

        expectEnabled("Delete File");
        await userEvent.click(item("Delete File"));
        expect(screen.getByTestId("delete-modal")).toHaveTextContent(
            "force:false permanent:false files:1"
        );
    });

    it("Delete File: allowed with DELETE deleteFile alone; the dialog opens on permanent delete only", async () => {
        renderAs(only(PERMANENT_DELETE_ROUTE, "DELETE"), [fileA]);
        await openFileOperations();

        expectEnabled("Delete File");
        await userEvent.click(item("Delete File"));
        expect(screen.getByTestId("delete-modal")).toHaveTextContent(
            "force:true permanent:true files:1"
        );
    });

    it("Delete File: with both routes the dialog opens on archive and offers permanent delete", async () => {
        renderAs(
            [...only(ARCHIVE_ROUTE, "DELETE"), ...only(PERMANENT_DELETE_ROUTE, "DELETE")],
            [fileA]
        );
        await openFileOperations();

        await userEvent.click(item("Delete File"));
        expect(screen.getByTestId("delete-modal")).toHaveTextContent(
            "force:false permanent:true files:1"
        );
    });

    it("Delete File: refused without DELETE archiveFile and DELETE deleteFile, whatever else the role may do", async () => {
        renderAs(allBut(ARCHIVE_ROUTE), [fileA]);
        await openFileOperations();

        expectGreyed("Delete File", /does not allow deleting files/);
        expectEnabled("Rename File");
        expectEnabled("Move/Copy File");
        await userEvent.click(item("Delete File"));
        expect(screen.queryByTestId("delete-modal")).toBeNull();
    });

    it("Delete Files and Move/Copy Files of a multi-file selection follow their own routes", async () => {
        renderAs(only(ARCHIVE_ROUTE, "DELETE"), [fileA, fileB]);
        await openFileOperations();

        expectEnabled("Delete Files");
        expectGreyed("Move/Copy Files", /does not allow moving or copying files/);
        await userEvent.click(item("Delete Files"));
        expect(screen.getByTestId("delete-modal")).toHaveTextContent(
            "force:false permanent:false files:2"
        );
    });

    it("Delete Files of a multi-file selection: allowed with DELETE deleteFile alone; the dialog opens on permanent delete only", async () => {
        renderAs(only(PERMANENT_DELETE_ROUTE, "DELETE"), [fileA, fileB]);
        await openFileOperations();

        expectEnabled("Delete Files");
        await userEvent.click(item("Delete Files"));
        expect(screen.getByTestId("delete-modal")).toHaveTextContent(
            "force:true permanent:true files:2"
        );
    });

    it("Move/Copy Files of a multi-file selection opens for copy alone; Delete Files is refused without archiveFile and deleteFile", async () => {
        renderAs(only(COPY_ROUTE, "POST"), [fileA, fileB]);
        await openFileOperations();

        expectGreyed("Delete Files", /does not allow deleting files/);
        expectEnabled("Move/Copy Files");
        await userEvent.click(item("Move/Copy Files"));
        expect(screen.getByTestId("move-modal")).toHaveTextContent("move:false copy:true");
    });

    it("Set Primary Type: not gated, offered with no file route at all", async () => {
        renderAs([READ_ROUTE], [fileA]);
        await openFileOperations();

        expectEnabled("Set Primary Type");
        expectGreyed("Rename File", /does not allow renaming files/);
        expectGreyed("Move/Copy File", /does not allow moving or copying files/);
        expectGreyed("Delete File", /does not allow deleting files/);
    });
});

// A custom role whose policies name one asset: only the listing for that asset holds its file
// routes; the unscoped listing, and any other asset's, leave them out.
describe("FileDetailsPanel — File Operations for a role scoped to one asset", () => {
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

    const renderScopedTo = (assetId: string) =>
        renderAs(
            (scope) =>
                scope?.databaseId === "db1" && scope?.assetId === assetId
                    ? DATABASE_USER_ROUTES
                    : DATABASE_READONLY_ROUTES,
            [fileA]
        );

    it("offers Rename, Move/Copy and Delete on that asset, read from its scoped listing", async () => {
        renderScopedTo("a1");
        await openFileOperations();

        expect(APIService.fetchAllowedApiRoutes).toHaveBeenCalledWith({
            databaseId: "db1",
            assetId: "a1",
        });
        expectEnabled("Rename File");
        expectEnabled("Move/Copy File");
        expectEnabled("Delete File");
    });

    it("[control] greys them when only another asset's listing holds the routes", async () => {
        renderScopedTo("a2");
        await openFileOperations();

        expectGreyed("Rename File", /does not allow renaming files/);
        expectGreyed("Move/Copy File", /does not allow moving or copying files/);
        expectGreyed("Delete File", /does not allow deleting files/);
    });
});
