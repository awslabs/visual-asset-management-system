/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import UploadIncompleteAlert from "./UploadIncompleteAlert";
import { uploadSessionsEnabled } from "../../transfers";
import { fetchUploadIncomplete } from "../../transfers/uploadIncomplete";

jest.mock("../../transfers", () => ({
    uploadSessionsEnabled: jest.fn(),
    useTransferSnapshot: () => ({ items: [] }),
}));
jest.mock("../../transfers/uploadIncomplete", () => ({
    ...jest.requireActual("../../transfers/uploadIncomplete"),
    fetchUploadIncomplete: jest.fn(),
}));

const enabled = uploadSessionsEnabled as jest.Mock;
const fetchIncomplete = fetchUploadIncomplete as jest.Mock;

describe("UploadIncompleteAlert", () => {
    beforeEach(() => jest.clearAllMocks());

    it("shows Upload incomplete for a cancelled session", async () => {
        enabled.mockReturnValue(true);
        fetchIncomplete.mockResolvedValue({ uploadId: "u1", status: "CANCELLED" });
        render(<UploadIncompleteAlert databaseId="db" assetId="a" />);
        expect(await screen.findByText("Upload incomplete")).toBeInTheDocument();
        expect(screen.getByText(/was cancelled before it finished/)).toBeInTheDocument();
    });

    it("shows nothing when the API reports no incomplete session", async () => {
        enabled.mockReturnValue(true);
        fetchIncomplete.mockResolvedValue(null);
        render(<UploadIncompleteAlert databaseId="db" assetId="a" />);
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(screen.queryByText("Upload incomplete")).toBeNull();
    });

    it("does not read anything when upload sessions are off", () => {
        enabled.mockReturnValue(false);
        render(<UploadIncompleteAlert databaseId="db" assetId="a" />);
        expect(fetchIncomplete).not.toHaveBeenCalled();
    });
});
