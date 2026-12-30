/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { appCache } from "../../../services/appCache";
import { FileDetailsPanel } from "./FileDetailsPanel";
import { FileManagerContext } from "./FileTreeView";
import { AssetDetailContext } from "../../../context/AssetDetailContext";
import type { FileManagerState, FileTree } from "../types/FileManagerTypes";

/*
 * The selected file's Usage block (#3103): shown for a file with the USAGEMETRICS switch on, with
 * the counters the API returned and the actor only when it sent one; a dash when it returned none;
 * absent for a folder and with the switch off.
 */

jest.mock("../../../services/APIService", () => ({
    createFolder: jest.fn(),
    downloadAsset: jest.fn(),
    fetchAsset: jest.fn().mockResolvedValue({ assetId: "..model", isDistributable: true }),
    fetchFileInfo: jest.fn(),
    fetchAllowedApiRoutes: jest.fn(),
}));
const mockFetchAssetMetrics = jest.fn();
jest.mock("../../../services/UsageMetricsService", () => ({
    ...jest.requireActual("../../../services/UsageMetricsService"),
    fetchAssetMetrics: (...args: any[]) => mockFetchAssetMetrics(...args),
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
            </Routes>
        </MemoryRouter>
    );
}

const METRICS = {
    dl: { count: 7, lastAt: "2026-12-26T10:00:00.000Z" },
    dlViewer: { count: 2, lastAt: "2026-12-27T10:00:00.000Z" },
};

describe("FileDetailsPanel usage block", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        const { fetchFileInfo } = jest.requireMock("../../../services/APIService");
        fetchFileInfo.mockResolvedValue([false, "not needed"]);
    });
    afterEach(() => localStorage.clear());

    it("shows the counters of a selected file with the switch on", async () => {
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        renderPanel(fileNode({ metrics: METRICS }));
        // One icon; the figures are in its popover.
        await userEvent.click(await screen.findByTestId("file-usage-details-button"));
        const popover = await screen.findByText("Last viewed");
        expect(popover).toBeInTheDocument();
        expect(screen.getByText("Downloads")).toBeInTheDocument();
        expect(screen.getByText("7")).toBeInTheDocument();
        expect(screen.queryByText(/^by /)).toBeNull();
    });

    it("names the actor only when the API sent it", async () => {
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        renderPanel(
            fileNode({ metrics: { ...METRICS, dl: { ...METRICS.dl, lastBy: "alice" } } as any })
        );
        await userEvent.click(await screen.findByTestId("file-usage-details-button"));
        expect(await screen.findByText("by alice")).toBeInTheDocument();
    });

    it("shows a dash when the API returned no counters for the file", async () => {
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        renderPanel(fileNode({ metrics: null }));
        expect(await screen.findByTestId("file-usage-unavailable")).toHaveTextContent(
            "Usage not available"
        );
    });

    it("shows nothing with the switch off, and nothing for a file never listed with metrics", async () => {
        appCache.setItem("config", { featuresEnabled: [] });
        const { unmount } = renderPanel(fileNode({ metrics: METRICS }));
        await screen.findByText("Size:");
        expect(screen.queryByTestId("file-usage-details")).toBeNull();
        unmount();
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        renderPanel(fileNode());
        await screen.findByText("Size:");
        expect(screen.queryByTestId("file-usage-details")).toBeNull();
        expect(screen.queryByTestId("file-usage-unavailable")).toBeNull();
    });

    it("shows the asset's usage as one icon on the root node, and nothing with the switch off", async () => {
        mockFetchAssetMetrics.mockResolvedValue([
            true,
            { metrics: { ...METRICS, up: { count: 4 } }, isFavorite: false },
        ]);
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        const { unmount } = renderPanel(root);
        await userEvent.click(await screen.findByTestId("asset-usage-button"));
        expect(await screen.findByText("Last upload")).toBeInTheDocument();
        expect(screen.getByText("Workflow runs")).toBeInTheDocument();
        unmount();
        mockFetchAssetMetrics.mockClear();
        appCache.setItem("config", { featuresEnabled: [] });
        renderPanel(root);
        await screen.findByText("Size:", {}, { timeout: 100 }).catch(() => undefined);
        expect(screen.queryByTestId("asset-usage-panel")).toBeNull();
        expect(mockFetchAssetMetrics).not.toHaveBeenCalled();
    });

    it("does not show the asset usage row for a file", async () => {
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        renderPanel(fileNode({ metrics: METRICS }));
        await screen.findByTestId("file-usage-details");
        expect(screen.queryByTestId("asset-usage-button")).toBeNull();
        expect(mockFetchAssetMetrics).not.toHaveBeenCalled();
    });
});
