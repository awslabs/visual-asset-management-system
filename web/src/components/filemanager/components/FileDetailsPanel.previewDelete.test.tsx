/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * "Delete preview file" under a file's preview and under the asset's preview is offered only to a
 * role whose allowed-routes listing grants the route that delete calls (DELETE archiveFile for a
 * file's preview, DELETE deleteAssetPreview for the asset's), and a refused delete is shown in the
 * dialog with the API's reason instead of only logged (#2259). The listings are the shipped
 * templates' (`templateRoleRoutes.testdata.ts`), read through the real `useAllowedRoutes`.
 */

import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { FileDetailsPanel } from "./FileDetailsPanel";
import { FileManagerContext } from "./FileTreeView";
import { AssetDetailContext } from "../../../context/AssetDetailContext";
import type { FileManagerState, FileTree } from "../types/FileManagerTypes";
import * as APIService from "../../../services/APIService";
import * as FileOperationsService from "../../../services/FileOperationsService";
import { NETWORK_FAILURE_MESSAGE } from "../../../services/networkFailure";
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
jest.mock("../../modals/AssetDeleteModal", () => ({ __esModule: true, default: () => null }));
jest.mock("../../modals/UnarchiveFileModal", () => ({ __esModule: true, default: () => null }));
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
jest.mock("./PreviewModal", () => ({ __esModule: true, default: () => null }));
jest.mock("./AutomationActions", () => ({ __esModule: true, default: () => null }));

const DELETE_PREVIEW = "Delete preview file";
const PREVIEW_URL = "https://s3.test/preview.png";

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
const fileWithPreview = node({
    name: "a.glb",
    relativePath: "/a.glb",
    keyPrefix: "a1/a.glb",
    previewFile: "a1/a.glb.previewFile.png",
});

function stateFor(selected: FileTree): FileManagerState {
    return {
        fileTree: root,
        unfilteredFileTree: root,
        selectedItem: selected,
        selectedItems: [selected],
        selectedItemPath: selected.relativePath,
        selectedItemPaths: [selected.relativePath],
        multiSelectMode: false,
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
        flattenedItems: [selected],
        totalAssetSize: 1,
        paginationTokens: { basic: null, detailed: null },
        expandedFolders: new Set<string>(),
        readOnly: false,
        assetVersionId: undefined,
    };
}

function renderAs(routes: any[], selected: FileTree) {
    (APIService.fetchAllowedApiRoutes as jest.Mock).mockResolvedValue(
        allowedRoutesResponse(routes)
    );
    return render(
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

/** Waits until both the preview image and the role's listing have landed. */
async function previewShown() {
    expect(await screen.findByRole("button", { name: "View full preview" })).toBeTruthy();
    await waitFor(() => expect(APIService.fetchAllowedApiRoutes).toHaveBeenCalled());
    // One more turn, so a control the listing grants has rendered before an absence is asserted.
    await new Promise((resolve) => setTimeout(resolve, 0));
}

describe("FileDetailsPanel — Delete preview file by role (#2259)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
        (APIService.fetchAsset as jest.Mock).mockResolvedValue({
            assetId: "a1",
            isDistributable: true,
            previewLocation: { Key: "a1/asset-preview.png" },
        });
        (APIService.fetchFileInfo as jest.Mock).mockResolvedValue([false, null]);
        (APIService.downloadAsset as jest.Mock).mockResolvedValue([true, PREVIEW_URL]);
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it("offers a database-readonly role no delete under a file's preview", async () => {
        renderAs(DATABASE_READONLY_ROUTES, fileWithPreview);
        await previewShown();
        expect(screen.queryByRole("button", { name: DELETE_PREVIEW })).toBeNull();
    });

    it("offers a database-readonly role no delete under the asset's preview", async () => {
        renderAs(DATABASE_READONLY_ROUTES, root);
        await previewShown();
        expect(screen.queryByRole("button", { name: DELETE_PREVIEW })).toBeNull();
    });

    it("offers a database-user role the delete under a file's preview (it may archive files)", async () => {
        renderAs(DATABASE_USER_ROUTES, fileWithPreview);
        expect(await screen.findByRole("button", { name: DELETE_PREVIEW })).toBeTruthy();
    });

    it("offers a database-user role no delete under the asset's preview (no deleteAssetPreview)", async () => {
        renderAs(DATABASE_USER_ROUTES, root);
        await previewShown();
        expect(screen.queryByRole("button", { name: DELETE_PREVIEW })).toBeNull();
    });

    it("[control] offers a role with both routes the delete under the asset's preview", async () => {
        renderAs(ADMIN_ROUTES, root);
        expect(await screen.findByRole("button", { name: DELETE_PREVIEW })).toBeTruthy();
    });

    it("shows a refused file preview delete in the dialog with the API's reason", async () => {
        (FileOperationsService.archiveFile as jest.Mock).mockRejectedValue(
            new Error("Not Authorized")
        );
        renderAs(ADMIN_ROUTES, fileWithPreview);
        fireEvent.click(await screen.findByRole("button", { name: DELETE_PREVIEW }));
        const dialog = await screen.findByRole("dialog");
        fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));

        expect(await within(dialog).findByText("Delete failed: Not Authorized")).toBeTruthy();
        expect(FileOperationsService.archiveFile).toHaveBeenCalledWith("db1", "a1", {
            filePath: "a1/a.glb.previewFile.png",
        });
    });

    it("shows a refused asset preview delete in the dialog with the API's reason", async () => {
        (FileOperationsService.deleteAssetPreview as jest.Mock).mockRejectedValue(
            new Error("Not Authorized")
        );
        renderAs(ADMIN_ROUTES, root);
        fireEvent.click(await screen.findByRole("button", { name: DELETE_PREVIEW }));
        const dialog = await screen.findByRole("dialog");
        fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));

        expect(await within(dialog).findByText("Delete failed: Not Authorized")).toBeTruthy();
        expect(FileOperationsService.deleteAssetPreview).toHaveBeenCalledWith("db1", "a1");
    });

    it("says a file's preview is archived and can be restored", async () => {
        renderAs(ADMIN_ROUTES, fileWithPreview);
        fireEvent.click(await screen.findByRole("button", { name: DELETE_PREVIEW }));
        const dialog = await screen.findByRole("dialog");

        expect(within(dialog).getByText(/is archived and can be restored/)).toBeTruthy();
        expect(within(dialog).queryByText(/cannot be undone/)).toBeNull();
    });

    it("says deleting the asset's preview cannot be undone", async () => {
        renderAs(ADMIN_ROUTES, root);
        fireEvent.click(await screen.findByRole("button", { name: DELETE_PREVIEW }));
        const dialog = await screen.findByRole("dialog");

        expect(within(dialog).getByText(/preview\? This action cannot be undone\./)).toBeTruthy();
        expect(within(dialog).queryByText(/can be restored/)).toBeNull();
    });

    it("shows the shared network message when the delete never reached the service", async () => {
        (FileOperationsService.archiveFile as jest.Mock).mockRejectedValue(
            new TypeError(NETWORK_FAILURE_MESSAGE)
        );
        renderAs(ADMIN_ROUTES, fileWithPreview);
        fireEvent.click(await screen.findByRole("button", { name: DELETE_PREVIEW }));
        const dialog = await screen.findByRole("dialog");
        fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));

        expect(
            await within(dialog).findByText(`Delete failed: ${NETWORK_FAILURE_MESSAGE}`)
        ).toBeTruthy();
    });

    it("clears the earlier failure when the dialog is opened again", async () => {
        (FileOperationsService.archiveFile as jest.Mock).mockRejectedValue(
            new Error("Not Authorized")
        );
        renderAs(ADMIN_ROUTES, fileWithPreview);
        fireEvent.click(await screen.findByRole("button", { name: DELETE_PREVIEW }));
        const dialog = await screen.findByRole("dialog");
        fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
        expect(await within(dialog).findByText("Delete failed: Not Authorized")).toBeTruthy();

        fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
        fireEvent.click(screen.getByRole("button", { name: DELETE_PREVIEW }));
        await waitFor(() => expect(screen.queryByText("Delete failed: Not Authorized")).toBeNull());
    });
});
