/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { FileDetailsPanel } from "./FileDetailsPanel";
import { FileManagerContext } from "./FileTreeView";
import { AssetDetailContext } from "../../../context/AssetDetailContext";
import type { FileManagerState, FileTree } from "../types/FileManagerTypes";

// "View Asset Files" opens the multi-file page for the selection. That page offers one tab, whose
// whole content is the viewer, so with no enabled viewer that renders every selected file it has
// nothing to show: it opened on "No compatible multi-file viewers found for file types: .glb"
// (#2232). The action is now offered only when a visualize viewer covers the selection, the rule
// the eye icon next to it already followed.

const mockFetchAsset = jest.fn();
jest.mock("../../../services/APIService", () => ({
    createFolder: jest.fn(),
    downloadAsset: jest.fn(),
    fetchAsset: (...args: any[]) => mockFetchAsset(...args),
    fetchFileInfo: jest.fn().mockResolvedValue([false, null]),
    fetchAllowedApiRoutes: jest.fn(),
}));
jest.mock("../../../services/FileOperationsService", () => ({
    archiveFile: jest.fn(),
    deleteAssetPreview: jest.fn(),
}));
jest.mock("../../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, failed: false, can: () => true }),
}));

// Driven per test: whether the registry has finished initializing, and whether one visualize
// viewer renders every selected file together.
let mockRegistryReady = true;
let mockViewableTogether = false;
const mockAreFilenamesViewableTogether = jest.fn((_names: string[]) => mockViewableTogether);
jest.mock("../../../visualizerPlugin/core/useViewerRegistryReady", () => ({
    useViewerRegistryReady: () => mockRegistryReady,
}));
jest.mock("../../../visualizerPlugin/core/viewableExtensions", () => ({
    isViewableExtension: () => false,
    areFilenamesViewableTogether: (names: string[]) => mockAreFilenamesViewableTogether(names),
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
jest.mock("./AssetPreviewThumbnail", () => ({ __esModule: true, default: () => null }));
jest.mock("./FilePreviewThumbnail", () => ({ __esModule: true, default: () => null }));
jest.mock("./PreviewModal", () => ({ __esModule: true, default: () => null }));
jest.mock("./AutomationActions", () => ({ __esModule: true, default: () => null }));
jest.mock("../../zipDownloads/CreateZipDownloadModal", () => ({
    __esModule: true,
    default: () => null,
}));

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
    ...over,
});

// The issue's reproduction: two .glb files, on a deployment with no add-on viewer for them.
const a = node({
    name: "a.glb",
    displayName: "a.glb",
    relativePath: "/a.glb",
    keyPrefix: "a1/a.glb",
    isFolder: false,
});
const b = node({
    name: "b.glb",
    displayName: "b.glb",
    relativePath: "/b.glb",
    keyPrefix: "a1/b.glb",
    isFolder: false,
});
const root = node({
    name: "Asset",
    displayName: "Asset",
    relativePath: "/",
    keyPrefix: "/",
    level: 0,
    isFolder: true,
    subTree: [a, b],
});

function stateFor(selected: FileTree[]): FileManagerState {
    return {
        fileTree: root,
        unfilteredFileTree: root,
        selectedItem: selected[0],
        selectedItems: selected,
        selectedItemPath: selected[0].relativePath,
        selectedItemPaths: selected.map((s) => s.relativePath),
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

/** Shows the router location, so a test can read whether a link was followed. */
const LocationProbe = () => {
    const location = useLocation();
    return <span data-testid="location">{`${location.pathname}${location.search}`}</span>;
};

function renderPanel(selected: FileTree[]) {
    return render(
        <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
            {/* Outside the routes, so it survives the navigation to the multi-file page. */}
            <LocationProbe />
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

const viewFilesButton = () => screen.queryByRole("button", { name: /^View \S+ Files$/ });

describe("FileDetailsPanel — View Asset Files for a selection no viewer can show", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        mockRegistryReady = true;
        mockViewableTogether = false;
        mockFetchAsset.mockResolvedValue({ assetId: "a1", assetName: "A", isDistributable: true });
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it("does not offer it for two .glb files that no viewer renders together", async () => {
        renderPanel([a, b]);
        await screen.findByText("2 files selected");
        expect(viewFilesButton()).not.toBeInTheDocument();
    });

    it("offers it, and opens the multi-file page, when a viewer renders the selection", async () => {
        mockViewableTogether = true;
        renderPanel([a, b]);
        await screen.findByText("2 files selected");

        expect(mockAreFilenamesViewableTogether).toHaveBeenCalledWith(["a.glb", "b.glb"]);
        await userEvent.click(viewFilesButton()!);
        expect((await screen.findByTestId("location")).textContent).toBe(
            "/databases/db1/assets/a1/file"
        );
    });

    it("waits for the viewer registry before offering it", async () => {
        // Until the registry has initialized it reports nothing as viewable; offering the action
        // and then hiding it would flicker, and offering it for the whole first render would
        // let the user through to the error page.
        mockViewableTogether = true;
        mockRegistryReady = false;
        renderPanel([a, b]);
        await screen.findByText("2 files selected");
        expect(viewFilesButton()).not.toBeInTheDocument();
    });
});
