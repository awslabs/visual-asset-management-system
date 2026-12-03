/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Create New Version names a file whose key has an empty segment after the asset's location by its own path
 * (#2285).
 *
 * In an asset stored at "A1/", "A1/x.glb" has the path "/x.glb" and "A1//x.glb" the path "//x.glb". The API
 * reads a version entry's relativeKey with exactly one leading "/" dropped, so the modal sends "x.glb" for
 * "/x.glb" and "//x.glb" for "//x.glb". It sent "/x.glb" for "//x.glb", which names "A1/x.glb": the API
 * skipped the file, or refused the request with both files as duplicate keys.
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

// Two files named x.glb: A1/x.glb (path /x.glb, 1 KB) and A1//x.glb (path //x.glb, 2 KB)
const plainFile = {
    fileName: "x.glb",
    key: "A1/x.glb",
    relativePath: "/x.glb",
    isFolder: false,
    size: 1024,
    dateCreatedCurrentVersion: "2026-12-01T00:00:00Z",
    versionId: "v-plain",
    isArchived: false,
};
const emptySegmentFile = {
    fileName: "x.glb",
    key: "A1//x.glb",
    relativePath: "//x.glb",
    isFolder: false,
    size: 2048,
    dateCreatedCurrentVersion: "2026-12-02T00:00:00Z",
    versionId: "v-empty-segment",
    isArchived: false,
};
const nestedFile = {
    fileName: "b.glb",
    key: "A1/sub/b.glb",
    relativePath: "/sub/b.glb",
    isFolder: false,
    size: 3072,
    dateCreatedCurrentVersion: "2026-12-03T00:00:00Z",
    versionId: "v-nested",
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

// The Available Files row of a file, found by its size (both files are named x.glb; the table has no
// version id column)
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

function cellTexts(row: HTMLElement): string[] {
    return Array.from(row.querySelectorAll("td")).map((cell) => cell.textContent ?? "");
}

async function openSelectMode(user: ReturnType<typeof userEvent.setup>) {
    renderModal();
    await user.click(screen.getByText("Select specific files and versions"));
    await waitFor(() => expect(screen.getByText("2.00 KB")).toBeInTheDocument());
}

async function createVersion(user: ReturnType<typeof userEvent.setup>) {
    await user.type(
        screen.getByPlaceholderText("Enter a comment for the version (required)"),
        "two files"
    );
    await user.click(screen.getByRole("button", { name: "Create Version" }));
    await waitFor(() => expect(createAssetVersion).toHaveBeenCalledTimes(1));
    return (createAssetVersion as jest.Mock).mock.calls[0][0];
}

describe("CreateAssetVersionModal: a //x file and the other file /x", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        (fetchAssetS3Files as jest.Mock).mockResolvedValue([
            true,
            [plainFile, emptySegmentFile, nestedFile],
        ]);
        (createAssetVersion as jest.Mock).mockResolvedValue([true, {}]);
        (fetchFileVersions as jest.Mock).mockResolvedValue([true, { versions: [] }]);
        (fetchAssetVersions as jest.Mock).mockResolvedValue([
            true,
            { versions: [{ Version: 1, Comment: "first", DateModified: "2026-12-01T00:00:00Z" }] },
        ]);
        (fetchAssetVersion as jest.Mock).mockResolvedValue([
            true,
            {
                files: [
                    { relativeKey: "x.glb", versionId: "v-plain", isLatestVersionArchived: false },
                    {
                        relativeKey: "//x.glb",
                        versionId: "v-empty-segment",
                        isLatestVersionArchived: false,
                    },
                    {
                        relativeKey: "sub/b.glb",
                        versionId: "v-nested",
                        isLatestVersionArchived: false,
                    },
                ],
            },
        ]);
    });

    it("shows each file's own path in the Available Files Path column", async () => {
        const user = userEvent.setup();
        await openSelectMode(user);

        expect(cellTexts(availableRow("1.00 KB"))).toContain("x.glb");
        expect(cellTexts(availableRow("2.00 KB"))).toContain("//x.glb");
        expect(cellTexts(availableRow("2.00 KB"))).not.toContain("/x.glb");
        expect(cellTexts(availableRow("3.00 KB"))).toContain("sub/b.glb");
    });

    it("select mode sends x.glb for /x.glb and //x.glb for //x.glb", async () => {
        const user = userEvent.setup();
        await openSelectMode(user);

        await user.click(within(availableRow("1.00 KB")).getByRole("checkbox"));
        await user.click(within(availableRow("2.00 KB")).getByRole("checkbox"));
        await user.click(within(availableRow("3.00 KB")).getByRole("checkbox"));
        const request = await createVersion(user);

        expect(request.useLatestFiles).toBe(false);
        expect(request.files.map((f: any) => [f.relativeKey, f.versionId])).toEqual([
            ["x.glb", "v-plain"],
            ["//x.glb", "v-empty-segment"],
            ["sub/b.glb", "v-nested"],
        ]);
    });

    it("select mode removes only the file that is deselected", async () => {
        const user = userEvent.setup();
        await openSelectMode(user);

        await user.click(within(availableRow("1.00 KB")).getByRole("checkbox"));
        await user.click(within(availableRow("2.00 KB")).getByRole("checkbox"));
        expect(cellTexts(selectedRow("v-plain"))).toContain("x.glb");
        expect(cellTexts(selectedRow("v-empty-segment"))).toContain("//x.glb");
        // Deselect /x.glb: //x.glb stays selected
        await user.click(within(availableRow("1.00 KB")).getByRole("checkbox"));
        expect(screen.queryByText("v-plain")).not.toBeInTheDocument();
        expect(screen.getByText("v-empty-segment")).toBeInTheDocument();
        // Deselect //x.glb: nothing is selected
        await user.click(within(availableRow("2.00 KB")).getByRole("checkbox"));
        expect(screen.getByText("No files selected")).toBeInTheDocument();
    });

    it("lists the versions of the selected //x.glb file, not those of /x.glb", async () => {
        const user = userEvent.setup();
        await openSelectMode(user);

        await user.click(within(availableRow("2.00 KB")).getByRole("checkbox"));
        await user.click(
            within(selectedRow("v-empty-segment")).getByRole("button", {
                name: "Select Other Version",
            })
        );

        await waitFor(() => expect(fetchFileVersions).toHaveBeenCalledTimes(1));
        expect((fetchFileVersions as jest.Mock).mock.calls[0][0].filePath).toBe("//x.glb");
    });

    it("modify mode sends a base version's //x.glb entry as //x.glb", async () => {
        const user = userEvent.setup();
        renderModal();
        await user.click(screen.getByText(/Modify from current/));
        await user.click(await screen.findByRole("button", { name: "Use as Base" }));
        await waitFor(() => expect(screen.getByText("v-empty-segment")).toBeInTheDocument());
        expect(cellTexts(selectedRow("v-empty-segment"))).toContain("//x.glb");

        const request = await createVersion(user);

        expect(request.files.map((f: any) => [f.relativeKey, f.versionId])).toEqual([
            ["x.glb", "v-plain"],
            ["//x.glb", "v-empty-segment"],
            ["sub/b.glb", "v-nested"],
        ]);
    });
});
