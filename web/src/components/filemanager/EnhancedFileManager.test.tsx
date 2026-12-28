/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useMemo } from "react";
import { render, screen, waitFor, fireEvent, act } from "@testing-library/react";
import { MemoryRouter, Routes, Route, useLocation, useNavigate } from "react-router-dom";
import { EnhancedFileManager } from "./EnhancedFileManager";
import { AssetDetailContext } from "../../context/AssetDetailContext";

jest.mock("../../services/APIService", () => ({
    // The tree asks the API whether uploads are allowed (drop to upload, #1528); left pending here.
    fetchAllowedApiRoutes: jest.fn(() => new Promise(() => undefined)),
    fetchAssetS3FilesStreaming: jest.fn(),
    fetchFileInfo: jest.fn(),
    downloadAsset: jest.fn(),
}));

// The details panel and preview modal pull in many heavy dependencies that
// are irrelevant to selection behavior.
jest.mock("./components/FileDetailsPanel", () => ({
    FileDetailsPanel: () => null,
}));
jest.mock("./modals/AssetPreviewModal", () => ({
    __esModule: true,
    default: () => null,
}));

const { fetchAssetS3FilesStreaming } = require("../../services/APIService");

const testFiles = [
    {
        fileName: "a.txt",
        key: "asset1/a.txt",
        relativePath: "/a.txt",
        isFolder: false,
        size: 10,
        dateCreatedCurrentVersion: "2026-01-01T00:00:00Z",
        versionId: "v1",
        isArchived: false,
        primaryType: null,
    },
    {
        fileName: "b.txt",
        key: "asset1/b.txt",
        relativePath: "/b.txt",
        isFolder: false,
        size: 20,
        dateCreatedCurrentVersion: "2026-01-01T00:00:00Z",
        versionId: "v1",
        isArchived: false,
        primaryType: null,
    },
    {
        fileName: "c.txt",
        key: "asset1/c.txt",
        relativePath: "/c.txt",
        isFolder: false,
        size: 30,
        dateCreatedCurrentVersion: "2026-01-01T00:00:00Z",
        versionId: "v1",
        isArchived: false,
        primaryType: null,
    },
];

// Mirrors ViewAsset's `?filePath=` URL synchronization so the test exercises
// the same selection -> URL -> filePathToNavigate feedback loop that exists
// in the real asset detail page.
function Harness() {
    const location = useLocation();
    const navigate = useNavigate();

    const filePathToNavigate = useMemo(() => {
        const params = new URLSearchParams(location.search);
        const fromQuery = params.get("filePath");
        if (fromQuery) return fromQuery;
        return (location.state as any)?.filePathToNavigate ?? undefined;
    }, [location.search, location.state]);

    const handleSelectedPathChange = useCallback(
        (path: string | null) => {
            const params = new URLSearchParams(location.search);
            const current = params.get("filePath");
            if (path === null) {
                if (current === null) return;
                params.delete("filePath");
            } else {
                if (current === path) return;
                params.set("filePath", path);
            }
            const search = params.toString();
            navigate(
                { search: search ? `?${search}` : "" },
                { replace: true, state: location.state }
            );
        },
        [location.search, location.state, navigate]
    );

    return (
        <AssetDetailContext.Provider value={{ state: {} as any, dispatch: jest.fn() }}>
            <div data-testid="search-probe">{location.search}</div>
            {/* A second deep link arriving while the page is mounted (a link opened in place). */}
            <button
                type="button"
                data-testid="deep-link-b"
                onClick={() =>
                    navigate({ search: "?filePath=%2Fb.txt" }, { state: location.state })
                }
            >
                deep link b
            </button>
            <EnhancedFileManager
                assetName="TestAsset"
                filePathToNavigate={filePathToNavigate}
                onSelectedPathChange={handleSelectedPathChange}
            />
        </AssetDetailContext.Provider>
    );
}

function renderFileManager(initialEntry = "/databases/db1/assets/asset1") {
    return render(
        <MemoryRouter initialEntries={[initialEntry]}>
            <Routes>
                <Route path="/databases/:databaseId/assets/:assetId" element={<Harness />} />
            </Routes>
        </MemoryRouter>
    );
}

async function flushEffects() {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 50));
    });
}

function getFilePathParam() {
    const search = screen.getByTestId("search-probe").textContent || "";
    return new URLSearchParams(search).get("filePath");
}

function getSingleSelectedName(container: HTMLElement): string | null {
    const el = container.querySelector(".tree-item-content.selected .tree-item-name");
    return el?.textContent?.trim() || null;
}

function getMultiSelectedNames(container: HTMLElement): string[] {
    return Array.from(container.querySelectorAll(".tree-item-content.multi-selected")).map(
        (el) => el.querySelector(".tree-item-name")?.textContent?.trim() || ""
    );
}

describe("EnhancedFileManager multi-selection with URL filePath sync", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        (fetchAssetS3FilesStreaming as jest.Mock).mockImplementation(async function* () {
            yield {
                success: true,
                items: testFiles,
                nextToken: null,
                error: null,
                pageNumber: 1,
                isLastPage: true,
            };
        });
    });

    it("auto-selects the root asset node on load when no filePath is provided", async () => {
        const { container } = renderFileManager();

        await waitFor(() => expect(screen.getByText("a.txt")).toBeInTheDocument());
        await flushEffects();

        // The root (top) node is selected by default (its name renders with a
        // folder-count suffix, e.g. "TestAsset(3)").
        await waitFor(() => {
            const rootRow = container.querySelector(".tree-item-content.selected");
            expect(rootRow?.querySelector(".tree-item-name")?.textContent).toContain("TestAsset");
        });
        // ...and the synthetic root path never lands in the URL as a deep-link.
        expect(getFilePathParam()).toBeNull();
    });

    it("keeps multiple files selected on ctrl+click and clears the filePath param", async () => {
        const { container } = renderFileManager();

        await waitFor(() => expect(screen.getByText("a.txt")).toBeInTheDocument());

        fireEvent.click(screen.getByText("a.txt"));
        await flushEffects();
        expect(getFilePathParam()).toBe("/a.txt");

        fireEvent.click(screen.getByText("b.txt"), { ctrlKey: true });
        await flushEffects();

        // Both files must remain selected after the URL-sync effects settle
        expect(getMultiSelectedNames(container)).toEqual(
            expect.arrayContaining(["a.txt", "b.txt"])
        );
        // Multi-selection cannot be represented in the URL - param is cleared
        expect(getFilePathParam()).toBeNull();
    });

    it("keeps a shift+click range selected", async () => {
        const { container } = renderFileManager();

        await waitFor(() => expect(screen.getByText("a.txt")).toBeInTheDocument());

        fireEvent.click(screen.getByText("a.txt"));
        await flushEffects();

        fireEvent.click(screen.getByText("c.txt"), { shiftKey: true });
        await flushEffects();

        expect(getMultiSelectedNames(container)).toEqual(
            expect.arrayContaining(["a.txt", "b.txt", "c.txt"])
        );
        expect(getFilePathParam()).toBeNull();
    });

    it("restores the filePath param when returning to a single selection", async () => {
        const { container } = renderFileManager();

        await waitFor(() => expect(screen.getByText("a.txt")).toBeInTheDocument());

        fireEvent.click(screen.getByText("a.txt"));
        await flushEffects();
        fireEvent.click(screen.getByText("b.txt"), { ctrlKey: true });
        await flushEffects();
        expect(getFilePathParam()).toBeNull();

        fireEvent.click(screen.getByText("c.txt"));
        await flushEffects();

        expect(getFilePathParam()).toBe("/c.txt");
        expect(getMultiSelectedNames(container)).toEqual([]);
    });

    it("selects the target of a new deep link once the listing is already loaded", async () => {
        const { container } = renderFileManager("/databases/db1/assets/asset1?filePath=%2Fa.txt");

        await waitFor(() => expect(getSingleSelectedName(container)).toBe("a.txt"));

        fireEvent.click(screen.getByTestId("deep-link-b"));
        await flushEffects();

        await waitFor(() => expect(getSingleSelectedName(container)).toBe("b.txt"));
        expect(getFilePathParam()).toBe("/b.txt");
    });
});

describe("EnhancedFileManager deep link to a nested path", () => {
    const nestedFiles = [
        {
            fileName: "model.glb",
            key: "asset1/out/sub/model.glb",
            relativePath: "/out/sub/model.glb",
            isFolder: false,
            size: 10,
            dateCreatedCurrentVersion: "2026-01-01T00:00:00Z",
            versionId: "v1",
            isArchived: false,
            primaryType: null,
        },
        {
            fileName: "top.txt",
            key: "asset1/top.txt",
            relativePath: "/top.txt",
            isFolder: false,
            size: 20,
            dateCreatedCurrentVersion: "2026-01-01T00:00:00Z",
            versionId: "v1",
            isArchived: false,
            primaryType: null,
        },
    ];

    beforeEach(() => {
        jest.clearAllMocks();
        (fetchAssetS3FilesStreaming as jest.Mock).mockImplementation(async function* () {
            yield {
                success: true,
                items: nestedFiles,
                nextToken: null,
                error: null,
                pageNumber: 1,
                isLastPage: true,
            };
        });
    });

    it("selects a nested file named without the leading slash and shows no error", async () => {
        // Workflow output rows store the path without its leading slash.
        const { container } = renderFileManager(
            "/databases/db1/assets/asset1?filePath=out%2Fsub%2Fmodel.glb"
        );

        await waitFor(() => expect(getSingleSelectedName(container)).toBe("model.glb"));
        await flushEffects();

        expect(screen.queryByText(/does not exist in this asset/)).not.toBeInTheDocument();
        // The selection writes the tree's own form back, which then counts as already navigated.
        expect(getFilePathParam()).toBe("/out/sub/model.glb");
        expect(getSingleSelectedName(container)).toBe("model.glb");
    });

    it("selects a folder named without its trailing slash", async () => {
        const { container } = renderFileManager("/databases/db1/assets/asset1?filePath=out%2Fsub");

        // A folder row's name carries its item count, e.g. "sub(1)".
        await waitFor(() => expect(getSingleSelectedName(container)).toMatch(/^sub\(\d+\)$/));
        await flushEffects();

        expect(screen.queryByText(/does not exist in this asset/)).not.toBeInTheDocument();
        expect(getFilePathParam()).toBe("/out/sub/");
    });

    it("still reports a path the asset does not hold", async () => {
        renderFileManager("/databases/db1/assets/asset1?filePath=out%2Fsub%2Fmissing.glb");

        expect(
            await screen.findByText('File path "out/sub/missing.glb" does not exist in this asset.')
        ).toBeInTheDocument();
    });

    it("selects a nested file named by the asset's full stored key and shows no error", async () => {
        // The listing's root entry carries the asset's S3 root key; the execution page's input file
        // link names the file by that key followed by its asset-relative path.
        const rootEntry = {
            fileName: "",
            key: "asset1/",
            relativePath: "/",
            isFolder: true,
            dateCreatedCurrentVersion: "2026-01-01T00:00:00Z",
            versionId: "v1",
            isArchived: false,
            primaryType: null,
        };
        (fetchAssetS3FilesStreaming as jest.Mock).mockImplementation(async function* () {
            yield {
                success: true,
                items: [rootEntry, ...nestedFiles],
                nextToken: null,
                error: null,
                pageNumber: 1,
                isLastPage: true,
            };
        });

        const { container } = renderFileManager(
            "/databases/db1/assets/asset1?filePath=%2Fasset1%2Fout%2Fsub%2Fmodel.glb"
        );

        await waitFor(() => expect(getSingleSelectedName(container)).toBe("model.glb"));
        await flushEffects();

        expect(screen.queryByText(/does not exist in this asset/)).not.toBeInTheDocument();
        // The selection writes the asset-relative form back, which then counts as already navigated.
        expect(getFilePathParam()).toBe("/out/sub/model.glb");
        expect(getSingleSelectedName(container)).toBe("model.glb");
    });
});
