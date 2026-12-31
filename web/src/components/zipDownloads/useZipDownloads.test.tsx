/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { act, renderHook, waitFor } from "@testing-library/react";
import { useZipDownloads } from "./useZipDownloads";
import { ZIP_POLL_INTERVAL_MS, ZipDownloadJob } from "./zipDownloads";

const mockAssetList = jest.fn();
const mockGlobalList = jest.fn();
const mockAllUsersList = jest.fn();
const mockDelete = jest.fn();
jest.mock("../../services/APIService", () => ({
    fetchAssetZipDownloads: (...a: any[]) => mockAssetList(...a),
    fetchZipDownloads: (...a: any[]) => mockGlobalList(...a),
    fetchAssetZipDownloadsAllUsers: (...a: any[]) => mockAllUsersList(...a),
    getZipDownloadUrl: jest.fn(),
    deleteZipDownload: (...a: any[]) => mockDelete(...a),
}));

let mockAllowed: Record<string, boolean> = {};
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: false,
        failed: false,
        retry: jest.fn(),
        can: (method: string, path: string) => !!mockAllowed[`${method} ${path}`],
    }),
}));

const ALL = {
    "GET /database/{databaseId}/assets/{assetId}/download/zip": true,
    "GET /download/zip": true,
    "GET /database/{databaseId}/assets/{assetId}/download/zip-all-users": true,
    "POST /database/{databaseId}/assets/{assetId}/download/zip/{requestId}/url": true,
    "DELETE /database/{databaseId}/assets/{assetId}/download/zip/{requestId}": true,
};

const job = (requestId: string, status: ZipDownloadJob["status"], over = {}): ZipDownloadJob => ({
    requestId,
    databaseId: "db1",
    assetId: "a1",
    status,
    archiveFormat: "zip",
    compression: "store",
    archiveFileName: `archive-${requestId}.zip`,
    createdAt: "2026-11-06T00:00:00Z",
    ...over,
});
const page = (items: ZipDownloadJob[], NextToken: string | null = null) => [
    true,
    { Items: items, NextToken },
];

describe("useZipDownloads", () => {
    beforeEach(() => {
        mockAllowed = { ...ALL };
        [mockAssetList, mockGlobalList, mockAllUsersList, mockDelete].forEach((m) => m.mockReset());
    });
    afterEach(() => jest.useRealTimers());

    it("lists the caller's jobs across assets when no asset is given", async () => {
        mockGlobalList.mockResolvedValue(page([job("1", "SUCCEEDED")]));
        const { result } = renderHook(() => useZipDownloads());
        await waitFor(() => expect(result.current.loaded).toBe(true));
        expect(result.current.jobs).toHaveLength(1);
        expect(result.current.assetScoped).toBe(false);
        expect(result.current.canListAllUsers).toBe(false);
        expect(mockAssetList).not.toHaveBeenCalled();
    });

    it("lists one asset's jobs, and the all-users list after the scope changes", async () => {
        mockAssetList.mockResolvedValue(page([job("1", "SUCCEEDED")]));
        mockAllUsersList.mockResolvedValue(page([job("9", "SUCCEEDED", { isOwn: false })]));
        const { result } = renderHook(() => useZipDownloads({ databaseId: "db1", assetId: "a1" }));
        await waitFor(() => expect(result.current.loaded).toBe(true));
        expect(result.current.canListAllUsers).toBe(true);
        act(() => result.current.setScope("all"));
        await waitFor(() => expect(result.current.jobs[0]?.requestId).toBe("9"));
        expect(result.current.showAllUsers).toBe(true);
    });

    it("does not list when the role's routes deny it, or while inactive", async () => {
        mockAllowed = {};
        const denied = renderHook(() => useZipDownloads());
        expect(denied.result.current.canList).toBe(false);
        mockAllowed = { ...ALL };
        renderHook(() => useZipDownloads({ isActive: false }));
        expect(mockGlobalList).not.toHaveBeenCalled();
    });

    it("polls while a job runs and stops once none is open", async () => {
        jest.useFakeTimers();
        mockGlobalList
            .mockResolvedValueOnce(page([job("1", "RUNNING")]))
            .mockResolvedValue(page([job("1", "SUCCEEDED")]));
        const { result } = renderHook(() => useZipDownloads());
        await act(async () => {
            await Promise.resolve();
        });
        expect(result.current.jobs[0].status).toBe("RUNNING");
        await act(async () => {
            jest.advanceTimersByTime(ZIP_POLL_INTERVAL_MS + 10);
        });
        expect(result.current.jobs[0].status).toBe("SUCCEEDED");
        const calls = mockGlobalList.mock.calls.length;
        await act(async () => {
            jest.advanceTimersByTime(ZIP_POLL_INTERVAL_MS * 3);
        });
        expect(mockGlobalList.mock.calls.length).toBe(calls);
    });

    it("offers the actions the API's row decision and the routes allow", async () => {
        mockGlobalList.mockResolvedValue(
            page([job("1", "SUCCEEDED", { canDownload: false }), job("2", "RUNNING")])
        );
        const { result } = renderHook(() => useZipDownloads());
        await waitFor(() => expect(result.current.loaded).toBe(true));
        const [done, running] = result.current.jobs;
        expect(result.current.rowActions(done).offerDownload).toBe(false);
        expect(result.current.rowActions(done).terminal).toBe(true);
        expect(result.current.rowActions(running).terminal).toBe(false);
        expect(result.current.rowActions(running).offerRemove).toBe(true);
    });

    it("cancels with the cancel intent, keeps a job that finished first, and deletes", async () => {
        mockGlobalList.mockResolvedValue(page([job("1", "RUNNING"), job("2", "SUCCEEDED")]));
        const { result } = renderHook(() => useZipDownloads());
        await waitFor(() => expect(result.current.loaded).toBe(true));

        mockDelete.mockResolvedValueOnce([true, { action: "ended" }]);
        act(() => result.current.setConfirm({ job: result.current.jobs[0], kind: "cancel" }));
        await act(async () => {
            await result.current.runConfirm();
        });
        expect(mockDelete).toHaveBeenCalledWith(
            expect.objectContaining({ requestId: "1", intent: "cancel" })
        );
        expect(result.current.notice?.type).toBe("info");

        mockDelete.mockResolvedValueOnce([true, { action: "deleted" }]);
        mockGlobalList.mockResolvedValue(page([job("1", "RUNNING")]));
        act(() =>
            result.current.setConfirm({
                job: result.current.jobs.find((j) => j.requestId === "2")!,
                kind: "delete",
            })
        );
        await act(async () => {
            await result.current.runConfirm();
        });
        expect(result.current.jobs.map((j) => j.requestId)).not.toContain("2");
        expect(result.current.notice?.type).toBe("success");
    });

    it("drops the previous list's rows and messages when the asset changes", async () => {
        mockAssetList.mockImplementation(({ assetId }: any) =>
            Promise.resolve(page([job(assetId, "SUCCEEDED", { assetId })]))
        );
        const { result, rerender } = renderHook(
            ({ assetId }) => useZipDownloads({ databaseId: "db1", assetId }),
            { initialProps: { assetId: "a1" } }
        );
        await waitFor(() => expect(result.current.jobs[0]?.requestId).toBe("a1"));
        rerender({ assetId: "a2" });
        expect(result.current.jobs).toHaveLength(0);
        await waitFor(() => expect(result.current.jobs[0]?.requestId).toBe("a2"));
    });

    it("reports the deployment's disabled answer", async () => {
        mockGlobalList.mockResolvedValue([
            false,
            "Zip downloads are not enabled for this deployment",
            404,
        ]);
        const { result } = renderHook(() => useZipDownloads());
        await waitFor(() => expect(result.current.disabled).toBe(true));
    });
});
