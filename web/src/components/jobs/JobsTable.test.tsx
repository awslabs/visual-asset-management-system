/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import JobsTable from "./JobsTable";
import { Job, JOB_POLL_INTERVAL_MS } from "./jobs";

const mockList = jest.fn();
const mockAllUsers = jest.fn();
const mockKinds = jest.fn();
const mockCancel = jest.fn();
const mockOutputUrl = jest.fn();
const mockDownload = jest.fn();
jest.mock("../zipDownloads/zipDownloads", () => ({
    triggerBrowserDownload: (...a: any[]) => mockDownload(...a),
}));
jest.mock("../../services/APIService", () => ({
    getJobOutputUrl: (...a: any[]) => mockOutputUrl(...a),
    fetchJobs: (...a: any[]) => mockList(...a),
    fetchJobsAllUsers: (...a: any[]) => mockAllUsers(...a),
    fetchJobKinds: (...a: any[]) => mockKinds(...a),
    cancelJob: (...a: any[]) => mockCancel(...a),
}));

let mockAllowed: Record<string, boolean> = {};
let mockPermissionsFailed = false;
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: false,
        failed: mockPermissionsFailed,
        retry: jest.fn(),
        can: (method: string, path: string) =>
            !mockPermissionsFailed && !!mockAllowed[`${method} ${path}`],
    }),
}));

const ALL = {
    "GET /jobs": true,
    "GET /jobs/all-users": true,
    "POST /jobs/{jobId}/cancel": true,
    "POST /jobs/{jobId}/outputs/{outputId}/url": true,
};

const job = (jobId: string, state: string, over: Partial<Job> = {}): Job => ({
    jobId,
    kind: "core.ZipArchive",
    state,
    createdAt: "2026-12-31T00:00:00Z",
    databaseId: "db1",
    assetId: "a1",
    expiresAt: "2099-01-01T00:00:00Z",
    capabilities: { canCancel: state === "RUNNING" || state === "QUEUED" },
    ...over,
});

const page = (items: Job[], NextToken: string | null = null) => [true, { Items: items, NextToken }];

function renderTable(props: Partial<React.ComponentProps<typeof JobsTable>> = {}) {
    return render(
        <MemoryRouter>
            <JobsTable {...props} />
        </MemoryRouter>
    );
}

describe("JobsTable", () => {
    beforeEach(() => {
        mockAllowed = { ...ALL };
        mockPermissionsFailed = false;
        mockList.mockReset();
        mockAllUsers.mockReset();
        mockCancel.mockReset();
        mockOutputUrl.mockReset();
        mockDownload.mockReset();
        mockKinds.mockReset();
        mockKinds.mockResolvedValue([
            true,
            { Items: [{ kind: "core.ZipArchive" }, { kind: "core.Other" }] },
        ]);
    });
    afterEach(() => jest.useRealTimers());

    it("offers Download on a succeeded job with one output and opens the API's link", async () => {
        mockList.mockResolvedValue(
            page([job("01DDDDDD", "SUCCEEDED", { outputs: [{ id: "o1", name: "a.zip" }] as any })])
        );
        mockOutputUrl.mockResolvedValue([true, { url: "https://example.test/a.zip" }]);
        renderTable();
        await userEvent.click(await screen.findByRole("button", { name: "Download a.zip" }));
        expect(mockOutputUrl).toHaveBeenCalledWith({ jobId: "01DDDDDD", outputId: "o1" });
        await waitFor(() =>
            expect(mockDownload).toHaveBeenCalledWith("https://example.test/a.zip", "a.zip")
        );
    });

    it("greys Download with a reason when the role's routes deny the link", async () => {
        mockAllowed = { ...ALL, "POST /jobs/{jobId}/outputs/{outputId}/url": false };
        mockList.mockResolvedValue(
            page([job("01EEEEEE", "SUCCEEDED", { outputs: [{ id: "o1", name: "a.zip" }] as any })])
        );
        renderTable();
        const button = await screen.findByRole("button", { name: "Download a.zip" });
        expect(button).toBeDisabled();
    });

    it("points to the detail page when a succeeded job has several outputs", async () => {
        mockList.mockResolvedValue(
            page([job("01FFFFFF", "SUCCEEDED", { outputs: [{ id: "o1" }, { id: "o2" }] as any })])
        );
        renderTable();
        expect(await screen.findByText("View outputs")).toBeInTheDocument();
        expect(screen.queryByRole("button", { name: /^Download/ })).not.toBeInTheDocument();
    });

    it("lists the caller's jobs across assets with the asset column", async () => {
        mockList.mockResolvedValue(page([job("01AAAAAA", "SUCCEEDED")]));
        renderTable();
        expect(await screen.findByText("Job ID: 01AAAAAA")).toBeInTheDocument();
        expect(mockList).toHaveBeenCalledWith(
            expect.not.objectContaining({ databaseId: expect.anything() })
        );
        expect(screen.getByText("Succeeded")).toBeInTheDocument();
        expect(screen.getByRole("columnheader", { name: /Asset/ })).toBeInTheDocument();
    });

    it("scopes the asset tab to one asset and hides the asset column", async () => {
        mockList.mockResolvedValue(page([job("01AAAAAA", "SUCCEEDED")]));
        renderTable({ databaseId: "db1", assetId: "a1" });
        await screen.findByText("Job ID: 01AAAAAA");
        expect(mockList).toHaveBeenCalledWith(
            expect.objectContaining({ databaseId: "db1", assetId: "a1" })
        );
        expect(screen.queryByRole("columnheader", { name: /^Asset/ })).toBeNull();
    });

    it("offers cancel only where the API's row decision says so, and confirms first", async () => {
        mockList.mockResolvedValue(
            page([
                job("01RUNNING", "RUNNING"),
                job("01OTHERRR", "RUNNING", { capabilities: { canCancel: false } }),
                job("01DONE000", "SUCCEEDED"),
            ])
        );
        mockCancel.mockResolvedValue([true, { jobId: "01RUNNING", state: "CANCELLED" }]);
        renderTable();
        await screen.findByText("Job ID: 01RUNNING");
        const buttons = screen.getAllByRole("button", { name: /^Cancel .* job / });
        expect(buttons).toHaveLength(1);
        await userEvent.click(buttons[0]);
        expect(mockCancel).not.toHaveBeenCalled();
        await userEvent.click(await screen.findByRole("button", { name: "Cancel job" }));
        await waitFor(() => expect(mockCancel).toHaveBeenCalledWith({ jobId: "01RUNNING" }));
        expect(await screen.findByText(/was cancelled/)).toBeInTheDocument();
    });

    it("disables cancel with a reason when the role's route listing denies it", async () => {
        mockAllowed = { ...ALL, "POST /jobs/{jobId}/cancel": false };
        mockList.mockResolvedValue(page([job("01RUNNING", "RUNNING")]));
        renderTable();
        await screen.findByText("Job ID: 01RUNNING");
        const button = screen.getByRole("button", { name: /^Cancel .* job / });
        expect(button).toHaveAttribute("aria-disabled", "true");
    });

    it("says so when the role may not list jobs and does not call the API", async () => {
        mockAllowed = {};
        renderTable();
        expect(await screen.findByText("Jobs are not available")).toBeInTheDocument();
        expect(mockList).not.toHaveBeenCalled();
    });

    it("reports a failed permission check without listing", async () => {
        mockPermissionsFailed = true;
        renderTable();
        expect(
            await screen.findByText("Your permissions could not be checked")
        ).toBeInTheDocument();
        expect(mockList).not.toHaveBeenCalled();
    });

    it("offers the shared view only when the listing allows it, and hides cancel for others' jobs", async () => {
        mockList.mockResolvedValue(page([]));
        mockAllUsers.mockResolvedValue(
            page([
                job("01OTHERRR", "RUNNING", {
                    ownerUserId: "bob",
                    capabilities: { canCancel: false },
                }),
            ])
        );
        renderTable({ databaseId: "db1", assetId: "a1" });
        await userEvent.click(await screen.findByText("Show all users"));
        expect(await screen.findByText("bob")).toBeInTheDocument();
        expect(mockAllUsers).toHaveBeenCalledWith(
            expect.objectContaining({ databaseId: "db1", assetId: "a1" })
        );
        expect(screen.queryByRole("button", { name: /^Cancel .* job / })).toBeNull();
    });

    it("does not offer the shared view on the global page or without the route", async () => {
        mockList.mockResolvedValue(page([]));
        renderTable();
        await screen.findByText("No jobs");
        expect(screen.queryByText("Show all users")).toBeNull();
    });

    it("sends the state filter to the API", async () => {
        mockList.mockResolvedValue(page([]));
        renderTable();
        await screen.findByText("No jobs");
        await userEvent.click(screen.getByRole("button", { name: /Filter jobs by status/ }));
        await userEvent.click(await screen.findByText("Failed"));
        await waitFor(() =>
            expect(mockList).toHaveBeenLastCalledWith(expect.objectContaining({ state: "FAILED" }))
        );
    });

    it("polls an open job and announces its change of state", async () => {
        jest.useFakeTimers();
        mockList
            .mockResolvedValueOnce(page([job("01AAAAAA", "RUNNING")]))
            .mockResolvedValue(page([job("01AAAAAA", "SUCCEEDED")]));
        renderTable();
        await act(async () => {
            await Promise.resolve();
        });
        expect(await screen.findByText("Running")).toBeInTheDocument();
        expect(screen.getByTestId("jobs-live-region")).toHaveTextContent("");
        await act(async () => {
            jest.advanceTimersByTime(JOB_POLL_INTERVAL_MS + 10);
        });
        await waitFor(() =>
            expect(screen.getByTestId("jobs-live-region")).toHaveTextContent(
                "Zip Archive job AAAAAA is now Succeeded."
            )
        );
        expect(within(screen.getByRole("table")).getByText("Succeeded")).toBeInTheDocument();
    });

    it("loads more with the page token", async () => {
        mockList
            .mockResolvedValueOnce(page([job("01BBBBBB", "SUCCEEDED")], "tok"))
            .mockResolvedValueOnce(page([job("01AAAAAA", "SUCCEEDED")]));
        renderTable();
        await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
        expect(await screen.findByText("Job ID: 01AAAAAA")).toBeInTheDocument();
        expect(mockList).toHaveBeenLastCalledWith(
            expect.objectContaining({ startingToken: "tok" })
        );
    });

    it("shows the scope of each job on the Jobs page and filters by scope level", async () => {
        mockList.mockResolvedValue(
            page([
                job("01ASSETJB", "SUCCEEDED"),
                job("01DATABASE", "SUCCEEDED", { assetId: null }),
                job("01DEPLOYMT", "SUCCEEDED", { databaseId: null, assetId: null }),
            ])
        );
        renderTable();
        await screen.findByText("Job ID: 01DATABASE");
        expect(screen.getByRole("columnheader", { name: /Scope/ })).toBeInTheDocument();
        expect(screen.getByText("Job ID: 01ASSETJB")).toBeInTheDocument();
        expect(screen.getByText("Job ID: 01DEPLOYMT")).toBeInTheDocument();
        await userEvent.click(screen.getByRole("button", { name: /Filter jobs by scope/ }));
        await userEvent.click(await screen.findByText("Database jobs"));
        await waitFor(() => expect(screen.queryByText("Job ID: 01ASSETJB")).toBeNull());
        expect(screen.getByText("Job ID: 01DATABASE")).toBeInTheDocument();
        expect(screen.queryByText("Job ID: 01DEPLOYMT")).toBeNull();
        // the scope filter is client-side: no extra API call carries it
        expect(mockList).toHaveBeenCalledTimes(1);
    });

    it("shows another user's job without a link to the detail page, and offers Download only for one output", async () => {
        mockList.mockResolvedValue(page([]));
        mockAllUsers.mockResolvedValue(
            page([
                job("01SINGLEOUT", "SUCCEEDED", {
                    ownerUserId: "bob",
                    outputs: [{ id: "o1", name: "a.zip" }] as any,
                    capabilities: { canCancel: false },
                }),
                job("01SEVERALOU", "SUCCEEDED", {
                    ownerUserId: "bob",
                    outputs: [{ id: "o1" }, { id: "o2" }] as any,
                    capabilities: { canCancel: false },
                }),
            ])
        );
        renderTable({ databaseId: "db1", assetId: "a1" });
        await userEvent.click(await screen.findByText("Show all users"));
        await screen.findByText("Job ID: 01SEVERALOU");
        expect(screen.queryByRole("link", { name: /Open details of/ })).toBeNull();
        expect(screen.queryByRole("link", { name: /View outputs of/ })).toBeNull();
        expect(screen.getByRole("button", { name: "Download a.zip" })).toBeInTheDocument();
    });

    it("says no loaded job has the chosen scope when only the scope filter hides the rows", async () => {
        mockList.mockResolvedValue(page([job("01ASSETJB", "SUCCEEDED")]));
        renderTable();
        await screen.findByText("Job ID: 01ASSETJB");
        await userEvent.click(screen.getByRole("button", { name: /Filter jobs by scope/ }));
        await userEvent.click(await screen.findByText("Database jobs"));
        expect(await screen.findByText("No matching jobs")).toBeInTheDocument();
        expect(screen.getByText("No loaded job has the chosen scope.")).toBeInTheDocument();
    });

    it("lists a database's own jobs with the database id alone, and its shared view", async () => {
        mockList.mockResolvedValue(page([job("01DATABASE", "SUCCEEDED", { assetId: null })]));
        mockAllUsers.mockResolvedValue(
            page([
                job("01OTHERDB", "SUCCEEDED", {
                    assetId: null,
                    ownerUserId: "bob",
                    capabilities: { canCancel: false },
                }),
            ])
        );
        renderTable({ databaseId: "db1" });
        await screen.findByText("Job ID: 01DATABASE");
        const first = mockList.mock.calls[0][0];
        expect(first.databaseId).toBe("db1");
        expect(first.assetId).toBeUndefined();
        expect(screen.queryByRole("columnheader", { name: /^Scope/ })).toBeNull();
        expect(screen.queryByRole("columnheader", { name: /^Asset/ })).toBeNull();
        await userEvent.click(screen.getByText("Show all users"));
        expect(await screen.findByText("bob")).toBeInTheDocument();
        const shared = mockAllUsers.mock.calls[0][0];
        expect(shared.databaseId).toBe("db1");
        expect(shared.assetId).toBeUndefined();
    });
});
