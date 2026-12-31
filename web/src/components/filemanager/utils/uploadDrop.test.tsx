/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import {
    addFilesPath,
    dragHasFiles,
    putDrop,
    takeDrop,
} from "../../../pages/AssetUpload/pendingDrop";
import { dropFolderOf, useUploadDropValue } from "./uploadDrop";

const mockNavigate = jest.fn();
jest.mock("react-router", () => ({ useNavigate: () => mockNavigate }));

const mockRoots = jest.fn();
jest.mock("../../form/uploadPaths", () => ({
    rootsFromDataTransferItems: (...args: unknown[]) => mockRoots(...args),
    countRootFiles: (roots: any[]) =>
        roots.reduce((n, r) => n + (r.kind === "folder" ? r.files.length : 1), 0),
}));

describe("drop helpers", () => {
    it("lands a file row's drop in its folder and a folder row's in itself", () => {
        expect(dropFolderOf({ relativePath: "/scans/a.laz" }, false)).toBe("/scans/");
        expect(dropFolderOf({ relativePath: "/a.laz" }, false)).toBe("/");
        expect(dropFolderOf({ relativePath: "/scans" }, true)).toBe("/scans/");
        expect(dropFolderOf({ relativePath: "/" }, true)).toBe("/");
    });

    it("takes only drags that carry files from the computer", () => {
        expect(dragHasFiles(["Files"])).toBe(true);
        expect(dragHasFiles(["text/plain"])).toBe(false);
        expect(dragHasFiles(undefined)).toBe(false);
    });

    it("keeps only the latest drop, readable more than once", () => {
        const first = putDrop([]);
        const second = putDrop([{ kind: "file", name: "a", handle: new File(["a"], "a") }]);
        expect(takeDrop(first)).toBeUndefined();
        expect(takeDrop(second)).toHaveLength(1);
        expect(takeDrop(second)).toHaveLength(1);
        expect(takeDrop(undefined)).toBeUndefined();
    });

    it("builds the Add Files route with the folder", () => {
        expect(addFilesPath("db", "a b", "/scans/")).toBe(
            "/databases/db/assets/a%20b/uploads?folder=%2Fscans%2F"
        );
    });
});

function Probe({ enabled }: { enabled: boolean }) {
    const drop = useUploadDropValue("db", "asset", enabled);
    return (
        <div data-testid="row" {...drop.rowHandlers("/scans/")}>
            {drop.target ?? "none"}|{drop.error}|{String(drop.enabled)}
        </div>
    );
}

const files = { types: ["Files"], items: [] as unknown as DataTransferItemList, dropEffect: "" };

describe("useUploadDropValue", () => {
    beforeEach(() => {
        mockNavigate.mockReset();
        mockRoots.mockReset();
    });

    it("opens the prefilled Add Files form for the folder; nothing uploads", async () => {
        mockRoots.mockResolvedValue([
            {
                kind: "folder",
                name: "src",
                files: [{ path: "a.py", handle: new File(["x"], "a.py") }],
            },
        ]);
        render(<Probe enabled />);
        const row = screen.getByTestId("row");
        fireEvent.dragOver(row, { dataTransfer: files });
        expect(row.textContent).toContain("/scans/|");
        await act(async () => {
            fireEvent.drop(row, { dataTransfer: files });
        });
        expect(mockNavigate).toHaveBeenCalledWith(
            "/databases/db/assets/asset/uploads?folder=%2Fscans%2F",
            { state: expect.objectContaining({ droppedToken: expect.any(String) }) }
        );
        const token = mockNavigate.mock.calls[0][1].state.droppedToken;
        expect(takeDrop(token)?.[0].kind).toBe("folder");
    });

    it("says so when the drop holds no files", async () => {
        mockRoots.mockResolvedValue([]);
        render(<Probe enabled />);
        await act(async () => {
            fireEvent.drop(screen.getByTestId("row"), { dataTransfer: files });
        });
        expect(screen.getByTestId("row").textContent).toContain("No files found");
        expect(mockNavigate).not.toHaveBeenCalled();
    });

    it("does nothing when uploads are not allowed", () => {
        render(<Probe enabled={false} />);
        const row = screen.getByTestId("row");
        fireEvent.drop(row, { dataTransfer: files });
        expect(row.textContent).toContain("false");
        expect(mockRoots).not.toHaveBeenCalled();
    });
});
