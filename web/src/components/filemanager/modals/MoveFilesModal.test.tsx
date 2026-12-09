/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MoveFilesModal } from "./MoveFilesModal";
import type { FileTree } from "../types/FileManagerTypes";

jest.mock("../../../services/FileOperationsService", () => ({
    processMultipleFileOperations: jest.fn(),
}));
jest.mock("../components/FolderTreeView", () => ({
    FolderTreeView: ({ onFolderSelect }: any) => (
        <button onClick={() => onFolderSelect("/dest/")}>Pick destination</button>
    ),
}));
jest.mock("../components/AssetSelector", () => ({ AssetSelector: () => null }));

const { processMultipleFileOperations } = jest.requireMock(
    "../../../services/FileOperationsService"
);

const node = (name: string): FileTree => ({
    name,
    displayName: name,
    relativePath: `/${name}`,
    keyPrefix: `a1/${name}`,
    level: 1,
    expanded: false,
    subTree: [],
    isFolder: false,
});

const root: FileTree = {
    name: "root",
    displayName: "root",
    relativePath: "/",
    keyPrefix: "/",
    level: 0,
    expanded: true,
    subTree: [],
};

describe("MoveFilesModal results", () => {
    it("reads 'copied' after a copy with a partial failure", async () => {
        processMultipleFileOperations.mockResolvedValue([
            { filePath: "/a.glb", success: true },
            { filePath: "/b.glb", success: false, error: "Forbidden" },
        ]);
        render(
            <MoveFilesModal
                visible={true}
                onDismiss={jest.fn()}
                selectedFiles={[node("a.glb"), node("b.glb")]}
                currentAssetId="a1"
                databaseId="db1"
                fileTreeData={root}
                onSuccess={jest.fn()}
            />
        );

        fireEvent.click(screen.getByText("Copy"));
        fireEvent.click(screen.getByText("Pick destination"));
        fireEvent.click(screen.getByRole("button", { name: "Copy 2 Files" }));

        expect(await screen.findByText("Successfully copied 1 file(s)")).toBeInTheDocument();
        await waitFor(() =>
            expect(screen.getByText(/Files have been copied to:/)).toBeInTheDocument()
        );
        expect(screen.queryByText(/copyd/)).toBeNull();
    });
});

describe("MoveFilesModal operations the role may call", () => {
    const renderModal = (canMove: boolean, canCopy: boolean) =>
        render(
            <MoveFilesModal
                visible={true}
                onDismiss={jest.fn()}
                selectedFiles={[node("a.glb"), node("b.glb")]}
                currentAssetId="a1"
                databaseId="db1"
                fileTreeData={root}
                onSuccess={jest.fn()}
                canMove={canMove}
                canCopy={canCopy}
            />
        );

    it("opens on Copy with Move greyed for a role that may copy but not move", () => {
        renderModal(false, true);

        expect(screen.getByTestId("move")).toHaveAttribute("aria-disabled", "true");
        expect(screen.getByTestId("copy")).toHaveAttribute("aria-pressed", "true");
        expect(screen.getByText(/does not allow moving files/)).toBeInTheDocument();
        fireEvent.click(screen.getByTestId("move"));
        expect(screen.getByTestId("copy")).toHaveAttribute("aria-pressed", "true");
    });

    it("greys Copy for a role that may move but not copy", () => {
        renderModal(true, false);

        expect(screen.getByTestId("move")).toHaveAttribute("aria-pressed", "true");
        expect(screen.getByTestId("copy")).toHaveAttribute("aria-disabled", "true");
    });

    it("[control] offers both to a role that may move and copy", () => {
        renderModal(true, true);

        expect(screen.getByTestId("move")).not.toHaveAttribute("aria-disabled");
        expect(screen.getByTestId("copy")).not.toHaveAttribute("aria-disabled");
    });
});
