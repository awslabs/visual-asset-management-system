/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { FileDetailsPanel } from "./FileDetailsPanel";
import { FileManagerContext } from "./FileTreeView";
import { AssetDetailContext } from "../../../context/AssetDetailContext";
import type { FileManagerState, FileTree } from "../types/FileManagerTypes";

/*
 * Every request the details panel makes for a file, and every surface it hands the file to, names the
 * file by its path in the asset ("/optimized/BoomBox.glb"), never by its full key. The full key of a
 * file in an asset whose id holds two dots in a row ("..model/optimized/BoomBox.glb") is refused by the
 * API's file-path validators, while its path in the asset is read inside the asset (#2210).
 */

jest.mock("../../../services/APIService", () => ({
    createFolder: jest.fn(),
    downloadAsset: jest.fn(),
    fetchAsset: jest.fn().mockResolvedValue({ assetId: "..model", isDistributable: true }),
    fetchFileInfo: jest.fn(),
    fetchAllowedApiRoutes: jest.fn(),
}));
jest.mock("../../../services/FileOperationsService", () => ({
    archiveFile: jest.fn(),
    deleteAssetPreview: jest.fn(),
}));
jest.mock("../../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, can: () => true }),
}));
jest.mock("../../../visualizerPlugin/core/useViewerRegistryReady", () => ({
    useViewerRegistryReady: () => true,
}));
jest.mock("../../../visualizerPlugin/core/viewableExtensions", () => ({
    isViewableFilename: () => true,
    areFilenamesViewableTogether: () => true,
    areFilesComparableTogether: () => false,
}));
jest.mock("../../../visualizerPlugin/components/EyeIconSvg", () => ({ EYE_ICON_SVG: null }));

// The child surfaces record the file they are handed
const mockSeen: Record<string, any[]> = {};
const seen = (name: string) => (props: any) => {
    (mockSeen[name] = mockSeen[name] || []).push(props);
    return null;
};
jest.mock("../../metadata/FileMetadata", () => ({
    __esModule: true,
    default: (props: any) => seen("FileMetadata")(props),
}));
jest.mock("../modals/FileVersionsModal", () => ({
    FileVersionsModal: (props: any) => seen("FileVersionsModal")(props),
}));
jest.mock("../modals/FileViewerModal", () => ({
    __esModule: true,
    default: (props: any) => seen("FileViewerModal")(props),
}));
jest.mock("./FilePreviewThumbnail", () => ({
    __esModule: true,
    default: (props: any) => seen("FilePreviewThumbnail")(props),
}));
jest.mock("./PreviewModal", () => ({
    __esModule: true,
    default: (props: any) => seen("PreviewModal")(props),
}));
jest.mock("../modals/CreateFolderModal", () => ({ CreateFolderModal: () => null }));
jest.mock("../../modals/AssetDeleteModal", () => ({ __esModule: true, default: () => null }));
jest.mock("../../modals/UnarchiveFileModal", () => ({ __esModule: true, default: () => null }));
jest.mock("../modals/MoveFilesModal", () => ({ MoveFilesModal: () => null }));
jest.mock("../modals/AssetHistoryModal", () => ({ AssetHistoryModal: () => null }));
jest.mock("../modals/SetPrimaryTypeModal", () => ({ SetPrimaryTypeModal: () => null }));
jest.mock("../modals/ShareUrlsModal", () => ({ ShareUrlsModal: () => null }));
jest.mock("../modals/RenameFileModal", () => ({ RenameFileModal: () => null }));
jest.mock("./AssetPreviewThumbnail", () => ({ __esModule: true, default: () => null }));
jest.mock("./AutomationActions", () => ({ __esModule: true, default: () => null }));

const ASSET = "..model";
const PATH = "/optimized/BoomBox.png";
const FULL_KEY = `${ASSET}/optimized/BoomBox.png`;

const root: FileTree = {
    name: ASSET,
    displayName: ASSET,
    relativePath: "/",
    keyPrefix: `${ASSET}/`,
    level: 0,
    expanded: true,
    subTree: [],
};

const fileNode = (over: Partial<FileTree> = {}): FileTree => ({
    name: "BoomBox.png",
    displayName: "BoomBox.png",
    relativePath: PATH,
    keyPrefix: FULL_KEY,
    level: 2,
    expanded: false,
    subTree: [],
    isFolder: false,
    size: 2048,
    dateCreatedCurrentVersion: "2026-09-12T15:30:18+00:00",
    versionId: "v-latest",
    isArchived: false,
    primaryType: null,
    previewFile: "",
    changeSource: "upload",
    changeUserId: "user1",
    ...over,
});

const stateFor = (selected: FileTree): FileManagerState => ({
    fileTree: root,
    unfilteredFileTree: root,
    selectedItem: selected,
    selectedItems: [selected],
    selectedItemPath: selected.relativePath,
    selectedItemPaths: [selected.relativePath],
    multiSelectMode: false,
    lastSelectedIndex: 0,
    assetId: ASSET,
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
    totalAssetSize: 2048,
    paginationTokens: { basic: null, detailed: null },
    expandedFolders: new Set<string>(),
    readOnly: false,
    assetVersionId: undefined,
});

/** Shows the navigation state the file page was opened with. */
function FilePageProbe() {
    const location = useLocation();
    return <pre data-testid="file-page-state">{JSON.stringify(location.state)}</pre>;
}

function renderPanel(selected: FileTree) {
    return render(
        <MemoryRouter initialEntries={[`/databases/db1/assets/${encodeURIComponent(ASSET)}`]}>
            <Routes>
                <Route
                    path="/databases/:databaseId/assets/:assetId"
                    element={
                        <AssetDetailContext.Provider
                            value={{ state: {} as any, dispatch: jest.fn() }}
                        >
                            <FileManagerContext.Provider
                                value={{ state: stateFor(selected), dispatch: jest.fn() }}
                            >
                                <FileDetailsPanel />
                            </FileManagerContext.Provider>
                        </AssetDetailContext.Provider>
                    }
                />
                <Route
                    path="/databases/:databaseId/assets/:assetId/file/*"
                    element={<FilePageProbe />}
                />
            </Routes>
        </MemoryRouter>
    );
}

const lastProps = (name: string) => (mockSeen[name] || []).slice(-1)[0];

describe("FileDetailsPanel names a file by its path in the asset", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        Object.keys(mockSeen).forEach((name) => delete mockSeen[name]);
    });

    it("looks up a file's details by its path in the asset", async () => {
        const { fetchFileInfo } = jest.requireMock("../../../services/APIService");
        fetchFileInfo.mockResolvedValue([false, "not needed"]);
        renderPanel(fileNode({ versionId: undefined }));

        await waitFor(() => expect(fetchFileInfo).toHaveBeenCalled());
        expect(fetchFileInfo.mock.calls[0][0]).toEqual(
            expect.objectContaining({ databaseId: "db1", assetId: ASSET, fileKey: PATH })
        );
    });

    it("downloads a file by its path in the asset", async () => {
        const { downloadAsset } = jest.requireMock("../../../services/APIService");
        downloadAsset.mockResolvedValue([false, "refused", 403]);
        renderPanel(fileNode());

        await userEvent.click(await screen.findByRole("button", { name: "Export" }));
        await userEvent.click(await screen.findByText("Download File"));

        await waitFor(() => expect(downloadAsset).toHaveBeenCalled());
        expect(downloadAsset.mock.calls[0][0]).toEqual(
            expect.objectContaining({ assetId: ASSET, key: PATH, downloadType: "assetFile" })
        );
    });

    it("hands the metadata, versions, thumbnail and preview surfaces the path in the asset", async () => {
        renderPanel(fileNode());

        await waitFor(() => expect(lastProps("FileMetadata")).toBeDefined());
        expect(lastProps("FileMetadata").prefix).toBe(PATH);
        expect(lastProps("FileVersionsModal").filePath).toBe(PATH);
        expect(lastProps("FilePreviewThumbnail").fileKey).toBe(PATH);
        // A file without a preview of its own is its own preview
        expect(lastProps("PreviewModal").previewKey).toBe(PATH);
    });

    it("hands the viewer the path in the asset", async () => {
        renderPanel(fileNode());

        await userEvent.click(
            await screen.findByRole("button", { name: "Visualize File BoomBox.png" })
        );

        await waitFor(() => expect(lastProps("FileViewerModal").visible).toBe(true));
        expect(lastProps("FileViewerModal").files.map((f: any) => f.key)).toEqual([PATH]);
    });

    it("opens the file page with the path in the asset", async () => {
        renderPanel(fileNode());

        await userEvent.click(await screen.findByRole("button", { name: "View File" }));

        const state = JSON.parse((await screen.findByTestId("file-page-state")).textContent ?? "");
        expect(state.key).toBe(PATH);
        expect(JSON.stringify(state)).not.toContain(FULL_KEY);
    });
});
