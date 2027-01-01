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
jest.mock("../services/APIService", () => ({
    fetchJob: (...a: any[]) => mockFetchJob(...a),
    fetchJobKinds: (...a: any[]) => mockKinds(...a),
    cancelJob: (...a: any[]) => mockCancel(...a),
}));

let mockCanCancelRoute = true;
jest.mock("../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: false,
        failed: false,
        retry: jest.fn(),
        can: (method: string, path: string) =>
            method === "POST" && path === "/jobs/{jobId}/cancel" && mockCanCancelRoute,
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
});
