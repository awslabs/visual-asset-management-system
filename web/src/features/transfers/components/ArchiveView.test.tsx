/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import ArchiveView from "./ArchiveView";
import {
    ZIP_POLL_INTERVAL_MS,
    ZipDownloadJob,
} from "../../../components/zipDownloads/zipDownloads";

const mockGlobalList = jest.fn();
const mockUrl = jest.fn();
const mockDelete = jest.fn();
jest.mock("../../../services/APIService", () => ({
    fetchAssetZipDownloads: jest.fn(),
    fetchAssetZipDownloadsAllUsers: jest.fn(),
    fetchZipDownloads: (...a: any[]) => mockGlobalList(...a),
    getZipDownloadUrl: (...a: any[]) => mockUrl(...a),
    deleteZipDownload: (...a: any[]) => mockDelete(...a),
}));

let mockAllowed: Record<string, boolean> = {};
let mockPermissionsFailed = false;
const mockRetryPermissions = jest.fn();
jest.mock("../../orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: false,
        failed: mockPermissionsFailed,
        retry: mockRetryPermissions,
        can: (method: string, path: string) =>
            !mockPermissionsFailed && !!mockAllowed[`${method} ${path}`],
    }),
}));

const ALL = {
    "GET /download/zip": true,
    "POST /database/{databaseId}/assets/{assetId}/download/zip/{requestId}/url": true,
    "DELETE /database/{databaseId}/assets/{assetId}/download/zip/{requestId}": true,
};

const job = (requestId: string, status: ZipDownloadJob["status"], over = {}): ZipDownloadJob => ({
    requestId,
    databaseId: "db1",
    assetId: "a1",
    assetName: "Boom Box",
    status,
    archiveFormat: "zip",
    compression: "deflate",
    archiveFileName: `archive-${requestId}.zip`,
    selectionSummary: { files: 2, folders: 0, wholeAsset: false },
    selectionPreview: [
        { type: "file", relativePath: "/a.glb" },
        { type: "file", relativePath: "/b.glb" },
    ],
    progress: { filesDone: 1, filesTotal: 2, bytesDone: 10, bytesTotal: 40 },
    createdAt: "2026-11-06T00:00:00Z",
    expiresAt: "2099-01-01T00:00:00Z",
    ...over,
});

const page = (items: ZipDownloadJob[], NextToken: string | null = null) => [
    true,
    { Items: items, NextToken },
];

const rowFor = (name: string) => screen.getByText(name).closest("li") as HTMLElement;

describe("ArchiveView", () => {
    beforeEach(() => {
        mockAllowed = { ...ALL };
        mockPermissionsFailed = false;
        mockRetryPermissions.mockReset();
        mockGlobalList.mockReset();
        mockUrl.mockReset();
        mockDelete.mockReset();
    });
    afterEach(() => jest.useRealTimers());

    it("lists the jobs with status pill, progress, selection and row actions", async () => {
        mockGlobalList.mockResolvedValue(
            page([job("2", "RUNNING"), job("1", "SUCCEEDED", { archiveSizeBytes: 2048 })])
        );
        render(<ArchiveView />);
        expect(await screen.findByText("archive-2.zip")).toBeInTheDocument();

        const running = rowFor("archive-2.zip");
        expect(within(running).getByText("Preparing")).toBeInTheDocument();
        expect(within(running).getByText("1 of 2 files")).toBeInTheDocument();
        expect(within(running).getByRole("progressbar")).toBeInTheDocument();
        expect(within(running).getByText("Request ID: 2")).toBeInTheDocument();
        expect(within(running).getByText("2 files")).toBeInTheDocument();
        expect(within(running).queryByRole("button", { name: /^Download/ })).toBeNull();
        expect(
            within(running).getByRole("button", { name: "More actions for archive-2.zip" })
        ).toBeEnabled();

        const done = rowFor("archive-1.zip");
        expect(within(done).getByText("Ready")).toBeInTheDocument();
        expect(within(done).getByText("2.00 KB")).toBeInTheDocument();
        expect(within(done).getByRole("button", { name: "Download archive-1.zip" })).toBeEnabled();
        expect(within(done).getByRole("button", { name: "Delete archive-1.zip" })).toBeEnabled();
        expect(screen.getAllByRole("link", { name: "Boom Box" })[0].getAttribute("href")).toBe(
            "#/databases/db1/assets/a1"
        );
        // Not offered on the global page.
        expect(screen.queryByText("Show all users")).toBeNull();
    });

    it("downloads a ready archive through the API's link", async () => {
        mockGlobalList.mockResolvedValue(page([job("1", "SUCCEEDED")]));
        mockUrl.mockResolvedValue([
            true,
            { url: "https://example.test/x.zip", archiveFileName: "x.zip" },
        ]);
        const click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
        render(<ArchiveView />);
        await userEvent.click(
            await screen.findByRole("button", { name: "Download archive-1.zip" })
        );
        await waitFor(() =>
            expect(mockUrl).toHaveBeenCalledWith({
                databaseId: "db1",
                assetId: "a1",
                requestId: "1",
            })
        );
        click.mockRestore();
    });

    it("cancels a running job from the row menu after a confirm, carrying the cancel intent", async () => {
        mockGlobalList.mockResolvedValue(page([job("2", "RUNNING")]));
        mockDelete.mockResolvedValue([true, { action: "cancelled" }]);
        render(<ArchiveView />);
        await screen.findByText("archive-2.zip");
        await userEvent.click(
            screen.getByRole("button", { name: "More actions for archive-2.zip" })
        );
        await userEvent.click(await screen.findByRole("menuitem", { name: "Cancel" }));
        const dialog = await screen.findByRole("dialog");
        expect(within(dialog).getByText(/Stop preparing archive-2.zip/)).toBeInTheDocument();
        await userEvent.click(within(dialog).getByRole("button", { name: "Cancel download" }));
        await waitFor(() =>
            expect(mockDelete).toHaveBeenCalledWith(
                expect.objectContaining({ requestId: "2", intent: "cancel" })
            )
        );
        expect(await screen.findByText("archive-2.zip was cancelled.")).toBeInTheDocument();
    });

    it("deletes a finished job after a confirm and drops the row", async () => {
        mockGlobalList.mockResolvedValue(page([job("1", "SUCCEEDED")]));
        mockDelete.mockResolvedValue([true, { action: "deleted" }]);
        render(<ArchiveView />);
        await userEvent.click(await screen.findByRole("button", { name: "Delete archive-1.zip" }));
        mockGlobalList.mockResolvedValue(page([]));
        const dialog = await screen.findByRole("dialog");
        await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
        expect(await screen.findByText("archive-1.zip was deleted.")).toBeInTheDocument();
        expect(screen.queryByTestId("archive-row")).toBeNull();
        expect(mockDelete).toHaveBeenCalledWith({
            databaseId: "db1",
            assetId: "a1",
            requestId: "1",
        });
    });

    it("says why Download is off when the role's routes do not allow it", async () => {
        mockAllowed = { "GET /download/zip": true };
        mockGlobalList.mockResolvedValue(page([job("1", "SUCCEEDED")]));
        render(<ArchiveView />);
        const button = await screen.findByRole("button", { name: "Download archive-1.zip" });
        expect(button).toBeDisabled();
        expect(button.closest("span")).toHaveAttribute(
            "title",
            "Your role does not allow downloading archives from the Processed Download Queue."
        );
    });

    it("searches the loaded rows, and clears the search", async () => {
        mockGlobalList.mockResolvedValue(page([job("1", "SUCCEEDED"), job("2", "FAILED")]));
        render(<ArchiveView />);
        await screen.findByText("archive-1.zip");
        await userEvent.type(screen.getByRole("textbox", { name: "Search download jobs" }), "zzz");
        expect(await screen.findByText("No matching download jobs")).toBeInTheDocument();
        await userEvent.click(screen.getByRole("button", { name: "Clear search" }));
        expect(await screen.findByText("archive-1.zip")).toBeInTheDocument();
    });

    it("shows the empty state, and refresh reads the list again", async () => {
        mockGlobalList.mockResolvedValue(page([]));
        render(<ArchiveView />);
        expect(await screen.findByText("No download jobs")).toBeInTheDocument();
        const calls = mockGlobalList.mock.calls.length;
        await userEvent.click(screen.getByRole("button", { name: "Refresh download queue" }));
        await waitFor(() => expect(mockGlobalList.mock.calls.length).toBeGreaterThan(calls));
    });

    it("loads more with the page token", async () => {
        mockGlobalList
            .mockResolvedValueOnce(page([job("2", "SUCCEEDED")], "tok"))
            .mockResolvedValueOnce(page([job("1", "SUCCEEDED")]));
        render(<ArchiveView />);
        await userEvent.click(await screen.findByTestId("archive-load-more"));
        expect(await screen.findByText("archive-1.zip")).toBeInTheDocument();
        expect(mockGlobalList).toHaveBeenLastCalledWith(
            expect.objectContaining({ startingToken: "tok" })
        );
    });

    it("shows the failure reasons: failed job message, load error with Retry", async () => {
        mockGlobalList.mockResolvedValueOnce(
            page([job("1", "FAILED", { errorMessage: "Out of space" })])
        );
        const { unmount } = render(<ArchiveView />);
        expect(await screen.findByText("Out of space")).toBeInTheDocument();
        unmount();

        mockGlobalList.mockReset();
        mockGlobalList.mockResolvedValueOnce([false, "Service down", 500]);
        render(<ArchiveView />);
        expect(
            await screen.findByText("The Processed Download Queue could not be loaded")
        ).toBeInTheDocument();
        mockGlobalList.mockResolvedValueOnce(page([job("1", "SUCCEEDED")]));
        await userEvent.click(screen.getByRole("button", { name: "Retry" }));
        expect(await screen.findByText("archive-1.zip")).toBeInTheDocument();
    });

    it("polls while a job runs", async () => {
        jest.useFakeTimers();
        mockGlobalList
            .mockResolvedValueOnce(page([job("1", "RUNNING")]))
            .mockResolvedValue(page([job("1", "SUCCEEDED")]));
        render(<ArchiveView />);
        await act(async () => {
            await Promise.resolve();
        });
        expect(screen.getByText("Preparing")).toBeInTheDocument();
        await act(async () => {
            jest.advanceTimersByTime(ZIP_POLL_INTERVAL_MS + 10);
        });
        expect(await screen.findByText("Ready")).toBeInTheDocument();
    });

    it("explains a role that cannot list the jobs, and offers a re-check when the check failed", async () => {
        mockAllowed = {};
        const { unmount } = render(<ArchiveView />);
        expect(
            screen.getByText("The Processed Download Queue is not available")
        ).toBeInTheDocument();
        expect(
            screen.getByText("Your role does not allow listing download jobs.")
        ).toBeInTheDocument();
        expect(mockGlobalList).not.toHaveBeenCalled();
        unmount();

        mockPermissionsFailed = true;
        render(<ArchiveView />);
        expect(screen.getByText("Your permissions could not be checked")).toBeInTheDocument();
        await userEvent.click(screen.getByRole("button", { name: "Retry" }));
        expect(mockRetryPermissions).toHaveBeenCalled();
    });

    it("says so when Download as Zip is off in the deployment", async () => {
        mockGlobalList.mockResolvedValue([
            false,
            "Zip downloads are not enabled for this deployment",
            404,
        ]);
        render(<ArchiveView />);
        expect(
            await screen.findByText("The Processed Download Queue is not available")
        ).toBeInTheDocument();
    });
});
