/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * After a permanent delete the asset page navigates away, unmounting the file manager while its file
 * list may still be loading. The load then requested further pages and started its detailed phase for
 * the deleted asset, and each answered 404 "Asset not found" and was logged as a console error
 * (#2218). An unmounted file manager now requests no further page, starts no later phase and logs
 * nothing for a page that answers after it went away.
 */

import React from "react";
import { render, screen, waitFor, act } from "@testing-library/react";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import { EnhancedFileManager } from "./EnhancedFileManager";
import { AssetDetailContext } from "../../context/AssetDetailContext";

jest.mock("../../services/APIService", () => ({
    // The tree asks the API whether uploads are allowed (drop to upload, #1528); left pending here.
    fetchAllowedApiRoutes: jest.fn(() => new Promise(() => undefined)),
    fetchAssetS3FilesStreaming: jest.fn(),
    fetchFileInfo: jest.fn(),
    downloadAsset: jest.fn(),
}));

jest.mock("./components/FileDetailsPanel", () => ({
    FileDetailsPanel: () => null,
}));
jest.mock("./modals/AssetPreviewModal", () => ({
    __esModule: true,
    default: () => null,
}));

const { fetchAssetS3FilesStreaming } = require("../../services/APIService");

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

function renderFileManager() {
    return render(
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
}

describe("EnhancedFileManager after it unmounts mid-load", () => {
    let errorSpy: jest.SpyInstance;

    beforeEach(() => {
        jest.clearAllMocks();
        errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
    });

    afterEach(() => {
        errorSpy.mockRestore();
    });

    it("requests no further page, starts no detailed phase and logs nothing", async () => {
        let answerSecondPage: (page: any) => void = () => {};
        const secondPage = new Promise((resolve) => {
            answerSecondPage = resolve;
        });
        let pagesRequested = 0;

        (fetchAssetS3FilesStreaming as jest.Mock).mockImplementation(async function* () {
            pagesRequested += 1;
            yield {
                success: true,
                items: [file],
                nextToken: "t1",
                error: null,
                pageNumber: 1,
                isLastPage: false,
            };
            pagesRequested += 1;
            yield await secondPage;
            pagesRequested += 1;
            yield {
                success: true,
                items: [],
                nextToken: null,
                error: null,
                pageNumber: 3,
                isLastPage: true,
            };
        });

        const { unmount } = renderFileManager();
        await waitFor(() => expect(screen.getByText("a.txt")).toBeInTheDocument());
        await waitFor(() => expect(pagesRequested).toBe(2));

        // The asset is deleted and the page navigates away while page 2 is in flight
        unmount();
        await act(async () => {
            answerSecondPage({
                success: false,
                items: [],
                nextToken: null,
                error: "Asset not found",
                pageNumber: 2,
                isLastPage: false,
            });
            await new Promise((resolve) => setTimeout(resolve, 50));
        });

        expect(pagesRequested).toBe(2);
        expect(fetchAssetS3FilesStreaming).toHaveBeenCalledTimes(1);
        const loadErrors = errorSpy.mock.calls.filter(
            ([message]) => typeof message === "string" && message.startsWith("Error in ")
        );
        expect(loadErrors).toEqual([]);
    });

    it("still runs both phases to the end while it stays mounted", async () => {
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

        renderFileManager();
        await waitFor(() => expect(screen.getByText("a.txt")).toBeInTheDocument());
        await waitFor(() => expect(fetchAssetS3FilesStreaming).toHaveBeenCalledTimes(2));
        expect(
            (fetchAssetS3FilesStreaming as jest.Mock).mock.calls.map(([args]) => args.basic)
        ).toEqual([true, false]);
    });
});
