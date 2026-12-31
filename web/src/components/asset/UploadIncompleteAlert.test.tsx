/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import UploadIncompleteAlert from "./UploadIncompleteAlert";
import { uploadSessionsEnabled } from "../../transfers";
import { fetchUploadIncomplete } from "../../transfers/uploadIncomplete";

jest.mock("../../transfers", () => ({
    currentUserKey: () => "user-a",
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
    beforeEach(() => {
        jest.clearAllMocks();
        window.localStorage.clear();
    });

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

    it("can be dismissed, remembers the session id only, and stays hidden after a remount", async () => {
        enabled.mockReturnValue(true);
        fetchIncomplete.mockResolvedValue({ uploadId: "u1", status: "CANCELLED" });
        const { unmount } = render(<UploadIncompleteAlert databaseId="db" assetId="a" />);
        fireEvent.click(await screen.findByRole("button", { name: "Dismiss" }));
        expect(screen.queryByText("Upload incomplete")).toBeNull();
        const stored = window.localStorage.getItem("vams.uploadIncomplete.dismissed.user-a");
        expect(JSON.parse(stored as string)).toEqual(["u1"]);
        unmount();
        render(<UploadIncompleteAlert databaseId="db" assetId="a" />);
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(screen.queryByText("Upload incomplete")).toBeNull();
    });

    it("shows again for a newer session id after a dismissal", async () => {
        enabled.mockReturnValue(true);
        window.localStorage.setItem(
            "vams.uploadIncomplete.dismissed.user-a",
            JSON.stringify(["u1"])
        );
        fetchIncomplete.mockResolvedValue({ uploadId: "u2", status: "EXPIRED" });
        render(<UploadIncompleteAlert databaseId="db" assetId="a" />);
        expect(await screen.findByText("Upload incomplete")).toBeInTheDocument();
    });

    it("hides when files landed after the session ended", async () => {
        enabled.mockReturnValue(true);
        fetchIncomplete.mockResolvedValue({
            uploadId: "u1",
            status: "CANCELLED",
            endedAt: "2026-12-01T10:00:00Z",
        });
        render(
            <UploadIncompleteAlert
                databaseId="db"
                assetId="a"
                currentVersionAt="2026-12-01T11:00:00Z"
            />
        );
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(screen.queryByText("Upload incomplete")).toBeNull();
    });

    it("stays when the newest files are older than the session end", async () => {
        enabled.mockReturnValue(true);
        fetchIncomplete.mockResolvedValue({
            uploadId: "u1",
            status: "CANCELLED",
            endedAt: "2026-12-01T10:00:00Z",
        });
        render(
            <UploadIncompleteAlert
                databaseId="db"
                assetId="a"
                currentVersionAt="2026-12-01T09:00:00Z"
            />
        );
        expect(await screen.findByText("Upload incomplete")).toBeInTheDocument();
    });
});
