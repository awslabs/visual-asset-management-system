/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A folder download that cannot start or fails reports through the app's error toast, never a native
 * alert() (#2586, web/CLAUDE.md 6.5).
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

const mockToastError = jest.fn();
let mockState: unknown = null;

jest.mock("react-router", () => ({
    ...jest.requireActual("react-router"),
    useLocation: () => ({ state: mockState }),
    useNavigate: () => jest.fn(),
    useParams: () => ({ databaseId: "db1", assetId: "asset1" }),
}));

jest.mock("axios", () => ({
    __esModule: true,
    default: jest.fn(async () => ({ data: { size: 4 } })),
}));

jest.mock("../services/APIService", () => ({
    downloadAsset: jest.fn(async () => [true, "https://example.invalid/file"]),
    fetchAsset: jest.fn().mockResolvedValue({ assetName: "Seeded Asset" }),
}));
jest.mock("../services/FileOperationsService", () => ({
    generateBulkDownloadUrlMap: jest.fn(async () => new Map()),
}));

jest.mock("../features/orchestration/components/ToastProvider", () => ({
    ...jest.requireActual("../features/orchestration/components/ToastProvider"),
    useToast: () => ({ error: mockToastError }),
}));

// eslint-disable-next-line @typescript-eslint/no-require-imports
const AssetDownloadsPage = require("./AssetDownload").default;

const tree = {
    name: "",
    displayName: "",
    relativePath: "/",
    keyPrefix: "asset1/",
    level: 0,
    expanded: true,
    isFolder: true,
    size: 0,
    subTree: [
        {
            name: "part.glb",
            displayName: "part.glb",
            relativePath: "/part.glb",
            keyPrefix: "asset1/part.glb",
            level: 0,
            expanded: false,
            isFolder: false,
            subTree: [],
            size: 4,
        },
    ],
};

const startDownload = async () => {
    mockState = { fileTree: tree, assetName: "Seeded Asset" };
    render(
        <MemoryRouter>
            <AssetDownloadsPage />
        </MemoryRouter>
    );
    await userEvent.click(screen.getByRole("button", { name: /Start Download/ }));
};

describe("AssetDownloadsPage reports folder download problems with a toast (#2586)", () => {
    let alertSpy: jest.SpyInstance;

    beforeEach(() => {
        jest.clearAllMocks();
        delete (window as any).showDirectoryPicker;
        alertSpy = jest.spyOn(window, "alert").mockImplementation(() => undefined);
    });

    afterEach(() => {
        alertSpy.mockRestore();
        delete (window as any).showDirectoryPicker;
    });

    it("shows an error toast in a browser without the File System Access API", async () => {
        await startDownload();

        await waitFor(() => expect(mockToastError).toHaveBeenCalledTimes(1));
        expect(mockToastError).toHaveBeenCalledWith("Folder download not supported", {
            description: expect.stringMatching(/File System Access API/),
        });
        expect(alertSpy).not.toHaveBeenCalled();
    });

    it("shows an error toast with the reason when the folder download fails", async () => {
        (window as any).showDirectoryPicker = jest.fn(async () => {
            throw new Error("The folder could not be opened.");
        });

        await startDownload();

        await waitFor(() => expect(mockToastError).toHaveBeenCalledTimes(1));
        expect(mockToastError).toHaveBeenCalledWith("Folder download failed", {
            description: "The folder could not be opened.",
        });
        expect(alertSpy).not.toHaveBeenCalled();
    });

    it("shows nothing when the user cancels the folder picker", async () => {
        const picker = jest.fn(async () => {
            throw new DOMException("The user aborted a request.", "AbortError");
        });
        (window as any).showDirectoryPicker = picker;

        await startDownload();

        await waitFor(() => expect(picker).toHaveBeenCalled());
        // Let the rejected picker settle through downloadFolder's catch.
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(mockToastError).not.toHaveBeenCalled();
        expect(alertSpy).not.toHaveBeenCalled();
    });
});
