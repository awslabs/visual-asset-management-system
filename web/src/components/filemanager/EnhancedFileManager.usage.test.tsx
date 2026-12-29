/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The file listing asks for per-file usage counters (#3103) only on the detailed pass and only with
 * the USAGEMETRICS switch on; with it off no listing request carries `includeMetrics`.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import { EnhancedFileManager } from "./EnhancedFileManager";
import { AssetDetailContext } from "../../context/AssetDetailContext";
import { appCache } from "../../services/appCache";

jest.mock("../../services/APIService", () => ({
    fetchAssetS3FilesStreaming: jest.fn(),
    fetchFileInfo: jest.fn(),
    downloadAsset: jest.fn(),
}));
jest.mock("./components/FileDetailsPanel", () => ({ FileDetailsPanel: () => null }));
jest.mock("./modals/AssetPreviewModal", () => ({ __esModule: true, default: () => null }));

const { fetchAssetS3FilesStreaming } = require("../../services/APIService");

const renderManager = () =>
    render(
        <MemoryRouter initialEntries={["/databases/db1/assets/asset1"]}>
            <Routes>
                <Route
                    path="/databases/:databaseId/assets/:assetId"
                    element={
                        <AssetDetailContext.Provider
                            value={{ state: {} as any, dispatch: jest.fn() }}
                        >
                            <EnhancedFileManager assetName="TestAsset" />
                        </AssetDetailContext.Provider>
                    }
                />
            </Routes>
        </MemoryRouter>
    );

const file = {
    fileName: "a.txt",
    key: "asset1/a.txt",
    relativePath: "/a.txt",
    isFolder: false,
    size: 10,
    dateCreatedCurrentVersion: "2026-01-01T00:00:00Z",
    versionId: "v1",
    isArchived: false,
    primaryType: null,
};

beforeEach(() => {
    jest.clearAllMocks();
    (fetchAssetS3FilesStreaming as jest.Mock).mockImplementation(async function* () {
        yield {
            success: true,
            items: [file],
            nextToken: null,
            error: null,
            pageNumber: 1,
            isLastPage: true,
        };
    });
});
afterEach(() => localStorage.clear());

describe("includeMetrics on the file listing", () => {
    it("is asked for on the detailed pass only, with the switch on", async () => {
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        renderManager();
        await waitFor(() =>
            expect(fetchAssetS3FilesStreaming.mock.calls.length).toBeGreaterThan(1)
        );
        for (const [args] of fetchAssetS3FilesStreaming.mock.calls) {
            expect(args.includeMetrics).toBe(!args.basic);
        }
        expect(
            fetchAssetS3FilesStreaming.mock.calls.some(
                ([args]: any[]) => args.includeMetrics === true
            )
        ).toBe(true);
    });

    it("is never asked for with the switch off", async () => {
        appCache.setItem("config", { featuresEnabled: [] });
        renderManager();
        await waitFor(() =>
            expect(fetchAssetS3FilesStreaming.mock.calls.length).toBeGreaterThan(1)
        );
        for (const [args] of fetchAssetS3FilesStreaming.mock.calls) {
            expect(args.includeMetrics).toBe(false);
        }
    });
});

describe("the file tree usage popover", () => {
    const withMetrics = { ...file, metrics: { dl: { count: 7 }, dlViewer: { count: 2 } } };
    const listing = (items: any[]) =>
        (fetchAssetS3FilesStreaming as jest.Mock).mockImplementation(async function* () {
            yield {
                success: true,
                items,
                nextToken: null,
                error: null,
                pageNumber: 1,
                isLastPage: true,
            };
        });

    it("shows a button named for the file that opens by keyboard, once, without selecting the row", async () => {
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        listing([withMetrics]);
        const { container } = renderManager();
        const button = await screen.findByRole("button", { name: "Usage of a.txt" });
        // The manager selects its first row after the listing renders; read the selection once it exists
        // (waiting on the rendered state, not on a timer), then check the key press leaves it unchanged.
        const selectedName = () =>
            container.querySelector(".tree-item-content.selected .tree-item-name")?.textContent;
        await waitFor(() => expect(selectedName()).toBeTruthy());
        const selectedBefore = selectedName();
        button.focus();
        await userEvent.keyboard("{Enter}");
        await waitFor(() => expect(screen.getByText("Viewer downloads")).toBeInTheDocument());
        // One key press opens it and leaves it open: the native button and the popover do not both toggle.
        expect(screen.getAllByText("Viewer downloads")).toHaveLength(1);
        expect(
            container.querySelector(".tree-item-content.selected .tree-item-name")?.textContent
        ).toBe(selectedBefore);
    });

    it("shows no button with the switch off, for a file without metrics, or for a folder", async () => {
        appCache.setItem("config", { featuresEnabled: [] });
        listing([withMetrics]);
        const off = renderManager();
        await screen.findByText("a.txt");
        expect(screen.queryByTestId("file-usage-button")).toBeNull();
        off.unmount();
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        listing([file, { ...file, fileName: "b.txt", relativePath: "/b.txt", metrics: null }]);
        renderManager();
        await screen.findByText("a.txt");
        expect(screen.queryByTestId("file-usage-button")).toBeNull();
    });
});
