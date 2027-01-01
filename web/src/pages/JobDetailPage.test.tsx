/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import JobDetailPage from "./JobDetailPage";

const mockFetchJob = jest.fn();
const mockKinds = jest.fn();
const mockCancel = jest.fn();
const mockOutputUrl = jest.fn();
const mockDownload = jest.fn();
jest.mock("../components/zipDownloads/zipDownloads", () => ({
    triggerBrowserDownload: (...a: any[]) => mockDownload(...a),
}));
jest.mock("../services/APIService", () => ({
    fetchJob: (...a: any[]) => mockFetchJob(...a),
    fetchJobKinds: (...a: any[]) => mockKinds(...a),
    cancelJob: (...a: any[]) => mockCancel(...a),
    getJobOutputUrl: (...a: any[]) => mockOutputUrl(...a),
}));

let mockCanCancelRoute = true;
let mockCanOutputRoute = true;
jest.mock("../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: false,
        failed: false,
        retry: jest.fn(),
        can: (method: string, path: string) =>
            method === "POST" &&
            ((path === "/jobs/{jobId}/cancel" && mockCanCancelRoute) ||
                (path === "/jobs/{jobId}/outputs/{outputId}/url" && mockCanOutputRoute)),
    }),
}));

const job = (over: any = {}) => ({
    jobId: "01KDA1B2C3D4E5F6G7H8J9K0MN",
    kind: "core.ZipArchive",
    kindVersion: 1,
    state: "RUNNING",
    stateReason: null,
    createdAt: "2026-12-31T00:00:00Z",
    updatedAt: "2026-12-31T00:01:00Z",
    expiresAt: "2099-01-01T00:00:00Z",
    databaseId: "db1",
    assetId: "a1",
    params: { depth: 3 },
    progress: { done: 1, total: 4 },
    outputs: [],
    capabilities: { canCancel: true },
    ...over,
});

const renderPage = () =>
    render(
        <MemoryRouter initialEntries={["/jobs/01KDA1B2C3D4E5F6G7H8J9K0MN"]}>
            <Routes>
                <Route path="/jobs/:jobId" element={<JobDetailPage />} />
                <Route path="/jobs" element={<div>jobs list</div>} />
            </Routes>
        </MemoryRouter>
    );

describe("JobDetailPage", () => {
    beforeEach(() => {
        mockCanCancelRoute = true;
        mockCanOutputRoute = true;
        mockOutputUrl.mockReset();
        mockDownload.mockReset();
        mockFetchJob.mockReset();
        mockCancel.mockReset();
        mockKinds.mockReset();
        mockKinds.mockResolvedValue([
            true,
            {
                Items: [
                    {
                        kind: "core.ZipArchive",
                        paramsSchema: { properties: { depth: { title: "Search depth" } } },
                    },
                ],
            },
        ]);
    });

    it("shows the job with its parameters labelled from the kind's schema", async () => {
        mockFetchJob.mockResolvedValue([true, job()]);
        renderPage();
        expect(
            await screen.findByRole("heading", { level: 1, name: "Zip Archive" })
        ).toBeInTheDocument();
        expect(await screen.findByText("Search depth")).toBeInTheDocument();
        expect(screen.getByText("Running")).toBeInTheDocument();
        expect(mockFetchJob).toHaveBeenCalledWith({ jobId: "01KDA1B2C3D4E5F6G7H8J9K0MN" });
    });

    it("shows readable labels and values, with raw JSON only behind an expander", async () => {
        mockFetchJob.mockResolvedValue([
            true,
            job({
                params: {
                    Archiveformat: "zip",
                    Assetid: "a1",
                    selectionPreview: [{ relativePath: "/", type: "asset" }],
                },
                progress: { bytesDone: 5 },
            }),
        ]);
        renderPage();
        expect(await screen.findByText("Archive format")).toBeInTheDocument();
        expect(screen.getByText("Asset ID")).toBeInTheDocument();
        expect(screen.getByText("Selection preview")).toBeInTheDocument();
        expect(screen.getByText("Bytes done")).toBeInTheDocument();
        expect(screen.getByText("relative path: /, type: asset")).toBeInTheDocument();
        expect(screen.getByText("Raw JSON")).toBeInTheDocument();
        expect(screen.queryByText("Archiveformat")).not.toBeInTheDocument();
    });

    it("cancels after a confirmation", async () => {
        mockFetchJob.mockResolvedValue([true, job()]);
        mockCancel.mockResolvedValue([true, job({ state: "CANCELLED" })]);
        renderPage();
        await userEvent.click(await screen.findByRole("button", { name: "Cancel job" }));
        expect(mockCancel).not.toHaveBeenCalled();
        const dialogButtons = await screen.findAllByRole("button", { name: "Cancel job" });
        await userEvent.click(dialogButtons[dialogButtons.length - 1]);
        await waitFor(() =>
            expect(mockCancel).toHaveBeenCalledWith({ jobId: "01KDA1B2C3D4E5F6G7H8J9K0MN" })
        );
        expect(await screen.findByText("The job was cancelled.")).toBeInTheDocument();
    });

    it("offers no cancel when the API's decision for the job says no", async () => {
        mockFetchJob.mockResolvedValue([true, job({ capabilities: { canCancel: false } })]);
        renderPage();
        await screen.findByRole("heading", { level: 1, name: "Zip Archive" });
        expect(screen.queryByRole("button", { name: "Cancel job" })).toBeNull();
    });

    it("offers no cancel for an ended job", async () => {
        mockFetchJob.mockResolvedValue([true, job({ state: "SUCCEEDED" })]);
        renderPage();
        await screen.findByRole("heading", { level: 1, name: "Zip Archive" });
        expect(screen.queryByRole("button", { name: "Cancel job" })).toBeNull();
    });

    it("says a missing job is not found without naming why", async () => {
        mockFetchJob.mockResolvedValue([false, "Job not found", 404]);
        renderPage();
        expect(await screen.findByText("Job not found")).toBeInTheDocument();
        expect(
            screen.getByText(/does not exist, has expired, or is not yours/)
        ).toBeInTheDocument();
    });

    const withOutputs = () =>
        job({
            state: "SUCCEEDED",
            capabilities: { canCancel: false },
            outputs: [{ id: "arch1", name: "Boom.zip" }, { id: "arch2" }],
        });

    it("lists the outputs a job has and downloads one through the API's link", async () => {
        mockFetchJob.mockResolvedValue([true, withOutputs()]);
        mockOutputUrl.mockResolvedValue([
            true,
            { jobId: "j", outputId: "arch1", url: "https://files.example/x", expiresInSeconds: 60 },
        ]);
        renderPage();
        await userEvent.click(await screen.findByRole("button", { name: "Download Boom.zip" }));
        await waitFor(() =>
            expect(mockOutputUrl).toHaveBeenCalledWith({
                jobId: "01KDA1B2C3D4E5F6G7H8J9K0MN",
                outputId: "arch1",
            })
        );
        await waitFor(() =>
            expect(mockDownload).toHaveBeenCalledWith("https://files.example/x", "Boom.zip")
        );
        expect(screen.getByRole("button", { name: "Download arch2" })).toBeInTheDocument();
        expect(screen.getByTestId("job-live-region")).toHaveTextContent(
            "Download of Boom.zip started."
        );
    });

    it("shows and announces a refused output link, and opens nothing", async () => {
        mockFetchJob.mockResolvedValue([true, withOutputs()]);
        mockOutputUrl.mockResolvedValue([false, "Not Found", 404]);
        renderPage();
        await userEvent.click(await screen.findByRole("button", { name: "Download Boom.zip" }));
        const text = "Download of Boom.zip failed: the output is not available.";
        expect(await screen.findAllByText(text)).not.toHaveLength(0);
        expect(screen.getByTestId("job-live-region")).toHaveTextContent(text);
        expect(mockDownload).not.toHaveBeenCalled();
    });

    it("offers no download when the job lists no output, and greys it when the route is denied", async () => {
        mockFetchJob.mockResolvedValue([true, job({ state: "SUCCEEDED", outputs: [] })]);
        const first = renderPage();
        await screen.findByRole("heading", { level: 1, name: "Zip Archive" });
        expect(screen.queryByRole("button", { name: /^Download/ })).toBeNull();
        first.unmount();

        mockCanOutputRoute = false;
        mockFetchJob.mockResolvedValue([true, withOutputs()]);
        renderPage();
        const button = await screen.findByRole("button", { name: "Download Boom.zip" });
        expect(button).toHaveAttribute("aria-disabled", "true");
        await userEvent.click(button);
        expect(mockOutputUrl).not.toHaveBeenCalled();
    });

    it("shows the scope of a database-level job with a link to the database's jobs", async () => {
        mockFetchJob.mockResolvedValue([true, job({ assetId: null, state: "SUCCEEDED" })]);
        renderPage();
        expect((await screen.findAllByText("Database")).length).toBeGreaterThan(1);
        expect(screen.getByRole("link", { name: "db1" })).toHaveAttribute(
            "href",
            "#/databases/db1/jobs"
        );
    });
});
