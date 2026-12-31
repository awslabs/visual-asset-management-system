/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { FileDetailsPanel } from "./FileDetailsPanel";
import { FileManagerContext } from "./FileTreeView";
import { AssetDetailContext } from "../../../context/AssetDetailContext";
import type { FileManagerState, FileTree } from "../types/FileManagerTypes";

jest.mock("../../../services/APIService", () => ({
    createFolder: jest.fn(),
    downloadAsset: jest.fn(),
    fetchAsset: jest.fn().mockResolvedValue({ assetId: "a1", isDistributable: true }),
    fetchFileInfo: jest.fn(),
    fetchAllowedApiRoutes: jest.fn(),
}));
jest.mock("../../../services/FileOperationsService", () => ({
    archiveFile: jest.fn(),
    deleteAssetPreview: jest.fn(),
}));

// The Tier-1 gate is driven per test; the panel must hide the link while it says no.
const mockCan = jest.fn();
jest.mock("../../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, can: mockCan }),
}));

// The panel composes many modals, thumbnails and the viewer registry; none of them bear on the
// provenance row, so they are stubbed to keep this suite on that row.
jest.mock("../../../visualizerPlugin/core/useViewerRegistryReady", () => ({
    useViewerRegistryReady: () => false,
}));
jest.mock("../../../visualizerPlugin/core/viewableExtensions", () => ({
    isViewableFilename: () => false,
    areFilenamesViewableTogether: () => false,
    areFilesComparableTogether: () => false,
}));
jest.mock("../../../visualizerPlugin/components/EyeIconSvg", () => ({ EYE_ICON_SVG: null }));
jest.mock("../../metadata/FileMetadata", () => ({ __esModule: true, default: () => null }));
// The name the stand-in create-folder modal submits; a test may set another
let mockNewFolderName = "new-folder";
jest.mock("../modals/CreateFolderModal", () => ({
    CreateFolderModal: ({ visible, onSubmit, submitError }: any) =>
        visible ? (
            <div data-testid="create-folder-modal">
                <span data-testid="create-folder-error">{submitError}</span>
                <button onClick={() => onSubmit(mockNewFolderName)}>Submit folder</button>
            </div>
        ) : null,
}));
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

const root: FileTree = {
    name: "TestAsset",
    displayName: "TestAsset",
    relativePath: "/",
    keyPrefix: "/",
    level: 0,
    expanded: true,
    subTree: [],
};

// A file node as the tree holds it after the detailed listing: a versionId is present, so the
// panel does not issue its on-demand fetchFileInfo, and the provenance comes from the node.
const fileNode = (over: Partial<FileTree> = {}): FileTree => ({
    name: "BoomBox.glb",
    displayName: "BoomBox.glb",
    relativePath: "/optimized/BoomBox.glb",
    keyPrefix: "a1/optimized/BoomBox.glb",
    level: 2,
    expanded: false,
    subTree: [],
    isFolder: false,
    size: 188336,
    dateCreatedCurrentVersion: "2026-09-12T15:30:18+00:00",
    versionId: "g.cFP5H7RuKiXmhtKp26tyfdu3_IF8Bg",
    isArchived: false,
    primaryType: null,
    previewFile: "",
    changeSource: "workflowExecution",
    changeUserId: "scheurik",
    changeWorkflowId: "conversion-3d-basic",
    changeWorkflowExecutionId: "571a47bf03d645f08f9c11606f4f251e", // pragma: allowlist secret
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
    totalAssetSize: 188336,
    paginationTokens: { basic: null, detailed: null },
    expandedFolders: new Set<string>(),
    readOnly: false,
    assetVersionId: undefined,
});

function renderPanel(selected: FileTree, onViewExecution?: (id: string) => void) {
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
                                    onViewExecution,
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

const changeSourceRow = () => screen.getByText("Change Source:").parentElement as HTMLElement;

describe("FileDetailsPanel — workflow execution provenance link", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockCan.mockReturnValue(true);
    });

    it("keeps the source and user text and offers View execution for a workflow-written version", async () => {
        const onViewExecution = jest.fn();
        renderPanel(fileNode(), onViewExecution);

        const row = changeSourceRow();
        expect(row).toHaveTextContent("Workflow Execution (scheurik)");
        const link = await screen.findByText("View execution");
        expect(row).toContainElement(link);

        await userEvent.click(link);
        expect(onViewExecution).toHaveBeenCalledTimes(1);
        // pragma: allowlist nextline secret
        expect(onViewExecution).toHaveBeenCalledWith("571a47bf03d645f08f9c11606f4f251e");
        // The gate consulted is the execution details read, not some other execution route.
        expect(mockCan).toHaveBeenCalledWith("GET", "/workflows/executions/{executionId}/details");
    });

    it("does not offer the link for a version written by an upload", async () => {
        renderPanel(
            fileNode({
                changeSource: "upload",
                changeWorkflowId: undefined,
                changeWorkflowExecutionId: undefined,
            }),
            jest.fn()
        );
        expect(changeSourceRow()).toHaveTextContent("Upload (scheurik)");
        await waitFor(() => expect(screen.queryByText("View execution")).not.toBeInTheDocument());
    });

    it("does not offer the link when the workflow version carries no execution id", () => {
        // A legacy or partially stamped object: the source alone is not a link target.
        renderPanel(fileNode({ changeWorkflowExecutionId: undefined }), jest.fn());
        expect(changeSourceRow()).toHaveTextContent("Workflow Execution (scheurik)");
        expect(screen.queryByText("View execution")).not.toBeInTheDocument();
    });

    it("hides the link when the caller may not read execution details", () => {
        mockCan.mockReturnValue(false);
        renderPanel(fileNode(), jest.fn());
        expect(changeSourceRow()).toHaveTextContent("Workflow Execution (scheurik)");
        expect(screen.queryByText("View execution")).not.toBeInTheDocument();
    });

    it("hides the link when no host can open the quick view", () => {
        // The context is shared with hosts that mount the panel without a quick view.
        renderPanel(fileNode(), undefined);
        expect(screen.queryByText("View execution")).not.toBeInTheDocument();
    });
});

describe("FileDetailsPanel — request failures", () => {
    const { createFolder, downloadAsset } = jest.requireMock("../../../services/APIService");

    beforeEach(() => {
        jest.clearAllMocks();
        mockCan.mockReturnValue(true);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
        jest.spyOn(console, "log").mockImplementation(() => undefined);
    });

    afterEach(() => jest.restoreAllMocks());

    const folderNode = (): FileTree => ({
        name: "optimized",
        displayName: "optimized",
        relativePath: "/optimized/",
        keyPrefix: "a1/optimized/",
        level: 1,
        expanded: true,
        subTree: [],
        isFolder: true,
    });

    it("keeps the create-folder modal open and shows the request error", async () => {
        createFolder.mockResolvedValue([false, "Forbidden"]);
        renderPanel(folderNode());

        await userEvent.click(screen.getByRole("button", { name: "Folder Operations" }));
        await userEvent.click(await screen.findByText("Create Sub-Folder"));
        await userEvent.click(screen.getByRole("button", { name: "Submit folder" }));

        await waitFor(() =>
            expect(screen.getByTestId("create-folder-error")).toHaveTextContent(
                "Failed to create folder: Forbidden"
            )
        );
        expect(createFolder).toHaveBeenCalledWith({
            databaseId: "db1",
            assetId: "a1",
            relativeKey: "/optimized/new-folder/",
        });
        expect(screen.getByTestId("create-folder-modal")).toBeInTheDocument();
    });

    it("sends a root folder named like the asset as a path in the asset (#1943)", async () => {
        // In an asset stored at "a1/", the folder "a1" at the root is "a1/a1/". Without its leading
        // "/" the path "a1/" is the asset's own folder key, which the API reads as that key.
        mockNewFolderName = "a1";
        createFolder.mockResolvedValue([false, "stop here"]);
        try {
            renderPanel(root);

            await userEvent.click(screen.getByRole("button", { name: "Asset Operations" }));
            await userEvent.click(await screen.findByText("Create Sub-Folder"));
            await userEvent.click(screen.getByRole("button", { name: "Submit folder" }));

            await waitFor(() => expect(createFolder).toHaveBeenCalled());
            expect(createFolder).toHaveBeenCalledWith({
                databaseId: "db1",
                assetId: "a1",
                relativeKey: "/a1/",
            });
        } finally {
            mockNewFolderName = "new-folder";
        }
    });

    it("treats an empty create-folder reply as a failure", async () => {
        createFolder.mockResolvedValue(false);
        renderPanel(folderNode());

        await userEvent.click(screen.getByRole("button", { name: "Folder Operations" }));
        await userEvent.click(await screen.findByText("Create Sub-Folder"));
        await userEvent.click(screen.getByRole("button", { name: "Submit folder" }));

        await waitFor(() =>
            expect(screen.getByTestId("create-folder-error")).toHaveTextContent(
                "Failed to create folder: Unknown error"
            )
        );
        expect(screen.getByTestId("create-folder-modal")).toBeInTheDocument();
    });

    it("shows a dismissible alert with the status and message when a file download fails", async () => {
        downloadAsset.mockResolvedValue([false, "Asset not distributable", 403]);
        renderPanel(fileNode());

        await userEvent.click(await screen.findByRole("button", { name: "Export" }));
        await userEvent.click(await screen.findByText("Download File"));

        const alert = await screen.findByText("Download failed (403): Asset not distributable");
        expect(alert).toBeInTheDocument();
        expect(downloadAsset).toHaveBeenCalledWith(
            expect.objectContaining({
                assetId: "a1",
                databaseId: "db1",
                // The file's path in the asset, never its full key
                key: "/optimized/BoomBox.glb",
                versionId: "g.cFP5H7RuKiXmhtKp26tyfdu3_IF8Bg",
            })
        );

        await userEvent.click(screen.getByRole("button", { name: /dismiss/i }));
        await waitFor(() =>
            expect(screen.queryByText(/Download failed \(403\)/)).not.toBeInTheDocument()
        );
    });
});

describe("FileDetailsPanel — Upload Files action", () => {
    beforeEach(() => {
        jest.clearAllMocks();
    });

    it("disables Upload Files and states why for a role that may not upload", async () => {
        mockCan.mockImplementation((method: string, path: string) => path !== "/uploads");
        renderPanel(root);
        const upload = await screen.findByRole("button", { name: "Upload Files" });
        expect(upload).toHaveAttribute("aria-disabled", "true");
        expect(upload).toHaveAccessibleDescription(/does not allow uploading files/);
        expect(mockCan).toHaveBeenCalledWith("POST", "/uploads");
    });

    it("enables Upload Files for a role that may upload", async () => {
        mockCan.mockReturnValue(true);
        renderPanel(root);
        const upload = await screen.findByRole("button", { name: "Upload Files" });
        expect(upload).not.toHaveAttribute("aria-disabled");
        expect(upload).not.toBeDisabled();
    });
});

describe("FileDetailsPanel — layout in a narrow pane", () => {
    // jsdom applies no stylesheet or container query, so the stylesheet is the contract. The header
    // layout must live in classes, because an inline style would beat the container query.
    const css = require("fs").readFileSync(
        require("path").join(__dirname, "FileDetailsPanel.css"),
        "utf-8"
    ) as string;
    const narrowStart = css.indexOf("@container (max-width: 900px)");
    const narrow = css.slice(narrowStart, css.indexOf("\n}\n", narrowStart));

    beforeEach(() => {
        jest.clearAllMocks();
        mockCan.mockReturnValue(true);
    });

    it("sets the header and toolbar layout by class, not inline style", async () => {
        renderPanel(root);
        const upload = await screen.findByRole("button", { name: "Upload Files" });
        const actions = upload.closest(".file-actions") as HTMLElement;
        const header = upload.closest(".file-info-header") as HTMLElement;
        expect(actions).not.toBeNull();
        expect(header).not.toBeNull();
        for (const el of [actions, header, header.querySelector(".file-info-title")]) {
            expect(el).not.toBeNull();
            const style = (el as HTMLElement).style;
            expect(style.flexWrap).toBe("");
            expect(style.flexShrink).toBe("");
            expect(style.minWidth).toBe("");
            expect(style.maxWidth).toBe("");
        }
    });

    it("wraps the header and lets the toolbar shrink and wrap in a narrow pane", () => {
        expect(narrowStart).toBeGreaterThan(-1);
        expect(narrow).toMatch(/\.file-info-header\s*{[^}]*flex-wrap:\s*wrap/);
        expect(narrow).toMatch(/\.file-actions\s*{[^}]*flex-wrap:\s*wrap/);
        expect(narrow).toMatch(/\.file-actions\s*{[^}]*min-width:\s*0/);
        expect(narrow).toMatch(/\.file-actions\s*{[^}]*max-width:\s*100%/);
        expect(narrow).toMatch(/\.file-info-title\s*{[^}]*max-width:\s*100%/);
    });

    it("tests the pane's width, not the window's (#2912)", () => {
        // At 1280px the splitter leaves the pane about 590px, which no window-width rule matches.
        expect(css).toMatch(/\.file-info-panel\s*{[^}]*container-type:\s*inline-size/);
        expect(css).toMatch(
            /@container \(max-width: 900px\) {\s*\.file-info-body--with-metadata\s*{[^}]*flex-direction:\s*column/
        );
        expect(css).not.toMatch(/@media[^{]*{\s*\.file-info-(header|body)/);
    });

    it("keeps a long file name on one line, with the full name in its tooltip (#2912)", () => {
        const name = "a_geotiff_with_a_fifty_character_long_file_name.tif";
        renderPanel(fileNode({ name, displayName: name }));
        const title = screen.getByTitle(name);
        expect(title).toHaveClass("file-info-name");
        expect(title).toHaveTextContent(name);
        expect(css).toMatch(/\.file-info-name\s*{[^}]*text-overflow:\s*ellipsis/);
        expect(css).toMatch(/\.file-info-name\s*{[^}]*white-space:\s*nowrap/);
    });

    it("keeps the toolbar on one line beside the title in a wide pane", () => {
        const base = css.slice(0, narrowStart);
        expect(base).toMatch(/\.file-actions\s*{[^}]*flex-wrap:\s*nowrap/);
        expect(base).toMatch(/\.file-actions\s*{[^}]*flex-shrink:\s*0/);
        expect(base).toMatch(/\.file-info-title\s*{[^}]*max-width:\s*50%/);
    });
});

describe("FileDetailsPanel — a version the upgrade relocated (#1888 in-dev D23)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockCan.mockReturnValue(true);
    });

    it("shows the current version's original source with the relocation, as the version list does", () => {
        renderPanel(
            fileNode({
                changeSource: "direct",
                changeUserId: undefined,
                changeWorkflowId: undefined,
                changeWorkflowExecutionId: undefined,
                relocatedBy: "fileRelocate",
            }),
            jest.fn()
        );
        expect(changeSourceRow()).toHaveTextContent("Direct S3 · relocated (upgrade)");
    });

    it("shows a current version recorded as the relocation as the relocation alone", () => {
        renderPanel(
            fileNode({
                changeSource: "fileRelocate",
                changeUserId: "SYSTEM_USER",
                changeWorkflowId: undefined,
                changeWorkflowExecutionId: undefined,
                relocatedBy: "fileRelocate",
            }),
            jest.fn()
        );
        expect(changeSourceRow()).toHaveTextContent("File Relocate (upgrade) (SYSTEM_USER)");
    });
});

describe("FileDetailsPanel — a file written straight to Amazon S3 (#2151)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockCan.mockReturnValue(true);
    });

    it("shows Direct S3 as the current version's source", () => {
        renderPanel(
            fileNode({
                changeSource: "direct",
                changeUserId: undefined,
                changeWorkflowId: undefined,
                changeWorkflowExecutionId: undefined,
                relocatedBy: undefined,
            }),
            jest.fn()
        );
        expect(changeSourceRow()).toHaveTextContent("Direct S3");
    });
});
