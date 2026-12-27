/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The file listing asks for per-file usage counters (#3103) only on the detailed pass and only with
 * the USAGEMETRICS switch on; with it off no listing request carries `includeMetrics`.
 */

import React from "react";
import { render, waitFor } from "@testing-library/react";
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
