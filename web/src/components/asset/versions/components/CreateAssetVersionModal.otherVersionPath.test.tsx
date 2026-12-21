/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Select Other Version asks for the versions of the selected file by its path in the asset (#2297).
 *
 * The API reads a filePath with a leading "/" as a path in the asset, and one without as the file's full S3
 * key when the asset holds that key. In an asset stored at "A1/", "A1/cloud.las" has the path "/cloud.las"
 * and "A1/A1/cloud.las" the path "/A1/cloud.las". "A1/cloud.las" sent for the second file names the first
 * one, so the request carries "/A1/cloud.las". The create request keeps its own form, "A1/cloud.las".
 */

import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { CreateAssetVersionModal } from "./CreateAssetVersionModal";
import {
    createAssetVersion,
    fetchAssetVersion,
    fetchAssetVersions,
    fetchFileVersions,
} from "../../../../services/AssetVersionService";
import { fetchAssetS3Files } from "../../../../services/APIService";

jest.mock("../AssetVersionManager", () => ({}));
jest.mock("../../../../services/AssetVersionService", () => ({
    createAssetVersion: jest.fn(),
    fetchAssetVersion: jest.fn(),
    fetchAssetVersions: jest.fn(),
    fetchFileVersions: jest.fn(),
}));
jest.mock("../../../../services/APIService", () => ({ fetchAssetS3Files: jest.fn() }));

// Two files named cloud.las in an asset stored at "A1/": A1/cloud.las (path /cloud.las, 1 KB) and
// A1/A1/cloud.las (path /A1/cloud.las, 2 KB)
const rootFile = {
    fileName: "cloud.las",
    key: "A1/cloud.las",
    relativePath: "/cloud.las",
    isFolder: false,
    size: 1024,
    dateCreatedCurrentVersion: "2026-12-01T00:00:00Z",
    versionId: "v-root",
    isArchived: false,
};
const subfolderFile = {
    fileName: "cloud.las",
    key: "A1/A1/cloud.las",
    relativePath: "/A1/cloud.las",
    isFolder: false,
    size: 2048,
    dateCreatedCurrentVersion: "2026-12-02T00:00:00Z",
    versionId: "v-subfolder",
    isArchived: false,
};

function renderModal() {
    return render(
        <MemoryRouter initialEntries={["/databases/db1/assets/A1"]}>
            <Routes>
                <Route
                    path="/databases/:databaseId/assets/:assetId"
                    element={
                        <CreateAssetVersionModal
                            visible
                            onDismiss={jest.fn()}
                            onSuccess={jest.fn()}
                        />
                    }
                />
            </Routes>
        </MemoryRouter>
    );
}

// The Available Files row of a file, found by its size (both files are named cloud.las)
function availableRow(sizeText: string): HTMLElement {
    const row = screen.getByText(sizeText).closest("tr");
    if (!row) throw new Error(`no Available Files row for ${sizeText}`);
    return row as HTMLElement;
}

// The Selected Files row of a file, found by its S3 version id (only that table shows it)
function selectedRow(versionId: string): HTMLElement {
    const row = screen.getByText(versionId).closest("tr");
    if (!row) throw new Error(`no Selected Files row for ${versionId}`);
    return row as HTMLElement;
}

async function selectOtherVersion(
    user: ReturnType<typeof userEvent.setup>,
    sizeText: string,
    versionId: string
) {
    renderModal();
    await user.click(screen.getByText("Select specific files and versions"));
    await waitFor(() => expect(screen.getByText(sizeText)).toBeInTheDocument());
    await user.click(within(availableRow(sizeText)).getByRole("checkbox"));
    await user.click(
        within(selectedRow(versionId)).getByRole("button", { name: "Select Other Version" })
    );
    await waitFor(() => expect(fetchFileVersions).toHaveBeenCalledTimes(1));
    return (fetchFileVersions as jest.Mock).mock.calls[0][0];
}

describe("CreateAssetVersionModal: Select Other Version on a path that starts with the asset's location", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        (fetchAssetS3Files as jest.Mock).mockResolvedValue([true, [rootFile, subfolderFile]]);
        (createAssetVersion as jest.Mock).mockResolvedValue([true, {}]);
        (fetchFileVersions as jest.Mock).mockResolvedValue([true, { versions: [] }]);
        (fetchAssetVersions as jest.Mock).mockResolvedValue([true, { versions: [] }]);
        (fetchAssetVersion as jest.Mock).mockResolvedValue([true, { files: [] }]);
    });

    it("asks for the versions of /A1/cloud.las by its path in the asset", async () => {
        const user = userEvent.setup();
        const request = await selectOtherVersion(user, "2.00 KB", "v-subfolder");

        expect(request).toEqual({
            databaseId: "db1",
            assetId: "A1",
            filePath: "/A1/cloud.las",
        });
    });

    it("asks for the versions of the root file /cloud.las by its path in the asset", async () => {
        const user = userEvent.setup();
        const request = await selectOtherVersion(user, "1.00 KB", "v-root");

        expect(request.filePath).toBe("/cloud.las");
    });

    it("still creates the version with the entry's stored form, A1/cloud.las", async () => {
        const user = userEvent.setup();
        await selectOtherVersion(user, "2.00 KB", "v-subfolder");

        await user.type(
            screen.getByPlaceholderText("Enter a comment for the version (required)"),
            "subfolder file"
        );
        await user.click(screen.getByRole("button", { name: "Create Version" }));
        await waitFor(() => expect(createAssetVersion).toHaveBeenCalledTimes(1));

        const create = (createAssetVersion as jest.Mock).mock.calls[0][0];
        expect(create.files.map((f: any) => [f.relativeKey, f.versionId])).toEqual([
            ["A1/cloud.las", "v-subfolder"],
        ]);
    });
});
