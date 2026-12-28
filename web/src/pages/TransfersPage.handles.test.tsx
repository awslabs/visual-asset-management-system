/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { appCache } from "../services/appCache";
import TransfersPage from "./TransfersPage";

// The page renders the real TransferRow, so a saved-handle row offers the same action as the panel (#2932).
jest.mock("../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, failed: false, retry: jest.fn(), can: () => false }),
}));
jest.mock("../components/zipDownloads/ZipDownloadsTable", () => ({
    __esModule: true,
    default: () => <div />,
}));
jest.mock("../hooks/useWebRouteAllowed", () => ({ useWebRouteAllowed: () => false }));

const mockEngine = { reselect: jest.fn(), cancel: jest.fn(), dismiss: jest.fn() };
const mockHandleStore = { get: jest.fn(), remove: jest.fn(async () => undefined) };
const mockSnapshot = {
    items: [] as any[],
    activeCount: 0,
    aggregatePercent: 0,
    needsAttention: true,
};
jest.mock("../transfers", () => ({
    initTransfers: jest.fn().mockResolvedValue(undefined),
    refreshRemoteSessions: jest.fn().mockResolvedValue(undefined),
    uploadSessionsEnabled: () => true,
    useTransferSnapshot: () => mockSnapshot,
    useTransfersLoadState: () => "ready",
    getTransferEngine: () => mockEngine,
    getHandleStore: () => mockHandleStore,
}));

const needsFilesItem = {
    id: "t1",
    userId: "u",
    sessionId: "s",
    databaseId: "db",
    assetId: "a1",
    assetLabel: "Asset One",
    completionMode: "autoMove",
    state: "needsFiles",
    createdAt: 1,
    files: [
        {
            relativeKey: "a.bin",
            sizeBytes: 5,
            lastModified: 1,
            state: "pending",
            partsDone: 0,
            bytesDone: 0,
        },
    ],
    canResume: false,
    canAbort: false,
};
const handle = (perm: string) => ({
    kind: "file",
    name: "a.bin",
    queryPermission: async () => perm,
    requestPermission: async () => perm,
    getFile: async () => new File(["12345"], "a.bin"),
});

describe("TransfersPage Uploads segment with saved handles (#2932)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        appCache.setItem("config", { featuresEnabled: ["UPLOADSESSIONS"] });
        mockSnapshot.items = [needsFilesItem];
    });
    afterEach(() => localStorage.clear());

    it("offers Allow access and continue for a needsFiles row with a stored handle", async () => {
        mockHandleStore.get.mockResolvedValue({
            id: "t1",
            userId: "u",
            createdAt: 1,
            directories: [],
            files: [{ relativeKey: "a.bin", handle: handle("granted") }],
        });
        render(<TransfersPage />);
        fireEvent.click(await screen.findByRole("button", { name: /Allow access and continue/ }));
        await waitFor(() => expect(mockEngine.reselect).toHaveBeenCalledTimes(1));
        expect(mockEngine.reselect.mock.calls[0][0]).toBe("t1");
    });

    it("keeps Choose files in the menu and says so when access is denied", async () => {
        mockHandleStore.get.mockResolvedValue({
            id: "t1",
            userId: "u",
            createdAt: 1,
            directories: [],
            files: [{ relativeKey: "a.bin", handle: handle("denied") }],
        });
        render(<TransfersPage />);
        fireEvent.click(await screen.findByRole("button", { name: /Allow access and continue/ }));
        expect(await screen.findByText(/Access was not allowed/)).toBeInTheDocument();
        // Choosing the files again is in the row's menu.
        screen.getByRole("button", { name: /^More actions for / }).focus();
        await userEvent.keyboard("{Enter}");
        expect(await screen.findByRole("menuitem", { name: "Choose files" })).toBeInTheDocument();
    });

    it("offers only Choose files when nothing was saved", async () => {
        mockHandleStore.get.mockResolvedValue(undefined);
        render(<TransfersPage />);
        expect(
            await screen.findByRole("button", { name: "Choose files to continue" })
        ).toBeInTheDocument();
        expect(screen.queryByRole("button", { name: /Allow access/ })).toBeNull();
    });
});
