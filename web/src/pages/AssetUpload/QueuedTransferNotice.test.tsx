/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import QueuedTransferNotice from "./QueuedTransferNotice";

let mockState: string | undefined = "active";
let mockFiles: any[] | undefined;
jest.mock("../../transfers", () => ({
    useTransferSnapshot: () => ({
        items: mockState ? [{ id: "t1", state: mockState, files: mockFiles }] : [],
    }),
}));

const view = () => render(<QueuedTransferNotice transferId="t1" fileCount={1} assetLabel="Boom" />);

describe("QueuedTransferNotice", () => {
    it("says files are being sent while the upload runs", () => {
        mockState = "active";
        view();
        expect(screen.getByText(/1 file is\s+being sent to/)).toBeInTheDocument();
    });

    it.each([
        ["expired", "Upload expired"],
        ["cancelled", "Upload cancelled"],
        ["failed", "Upload needs attention"],
        ["succeeded", "Upload complete"],
    ])("follows the queue when the upload is %s", (state, header) => {
        mockState = state;
        view();
        expect(screen.getByText(header)).toBeInTheDocument();
        expect(screen.queryByText(/being sent/)).toBeNull();
    });

    it("opens the full list of failed files from the notice", async () => {
        mockState = "failed";
        mockFiles = Array.from({ length: 5 }, (_, i) => ({
            relativeKey: `/f${i}.bin`,
            state: "failed",
            error: "This file path is too long.",
        }));
        view();
        fireEvent.click(screen.getByRole("button", { name: "Show all 5 failed files" }));
        expect((await screen.findByTestId("failed-files-count")).textContent).toBe("5 files");
        mockFiles = undefined;
    });

    it("says which stored files the server noted, after a successful upload", () => {
        mockState = "succeeded";
        mockFiles = [
            {
                relativeKey: "/src/pipeline/a.py",
                state: "done",
                notices: [{ code: "reservedFolderNotIndexed", segment: "pipeline" }],
            },
            { relativeKey: "/src/b.py", state: "done" },
        ];
        view();
        expect(screen.getByText(/1 file is in folders named pipeline/)).toBeInTheDocument();
        mockFiles = undefined;
    });
});
