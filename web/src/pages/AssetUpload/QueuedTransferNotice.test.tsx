/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import QueuedTransferNotice from "./QueuedTransferNotice";

let mockState: string | undefined = "active";
jest.mock("../../transfers", () => ({
    useTransferSnapshot: () => ({
        items: mockState ? [{ id: "t1", state: mockState }] : [],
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
});
