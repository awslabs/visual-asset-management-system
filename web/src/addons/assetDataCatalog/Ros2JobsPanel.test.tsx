/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { BucketDisconnectedContext } from "../../context/BucketDisconnectedContext";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { PERMISSIONS_FAILED_REASON } from "../../features/orchestration/permissions/routeDisabledReason";
import { appCache } from "../../services/appCache";
import {
    cancelRos2Job,
    getRos2Job,
    listAssetBagFiles,
    listRos2Jobs,
    promoteRos2Job,
    startRos2Job,
} from "./api/assetDataCatalogAPIService";
import {
    DATA_CATALOG_API_ROUTES,
    ROS2_JOBS_DENIED_MESSAGE,
    ROS2_JOBS_EMPTY_TEXT,
    ROS2_START_DENIED_MESSAGE,
    ROS2_START_OUTCOME_UNKNOWN_MESSAGE,
} from "./constants";
import Ros2JobsPanel, {
    CATALOG_BAG_HINT,
    EMPTY_SEGMENT_HINT,
    MERGE_COUNT_HINT,
    NOT_A_BAG_HINT,
    NOT_YOUR_JOB_TEXT,
    bagPathOf,
    folderPathOf,
    promoteDoneText,
    formatBytes,
    reportValueText,
    startBodyOf,
} from "./Ros2JobsPanel";

jest.mock("../../services/APIService", () => ({ getJobOutputUrl: jest.fn() }));
jest.mock("../../components/zipDownloads/zipDownloads", () => ({
    triggerBrowserDownload: jest.fn(),
}));
// eslint-disable-next-line import/first
import { getJobOutputUrl } from "../../services/APIService";
// eslint-disable-next-line import/first
import { triggerBrowserDownload } from "../../components/zipDownloads/zipDownloads";
const mockOutputUrl = getJobOutputUrl as jest.Mock;
const mockTrigger = triggerBrowserDownload as jest.Mock;
jest.mock("./api/assetDataCatalogAPIService", () => ({
    listRos2Jobs: jest.fn(),
    listAssetBagFiles: jest.fn(),
    getRos2Job: jest.fn(),
    startRos2Job: jest.fn(),
    cancelRos2Job: jest.fn(),
    promoteRos2Job: jest.fn(),
}));
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: jest.fn(),
}));
const mockNotify = jest.fn();
jest.mock("../../features/orchestration/components/ToastProvider", () => ({
    useToast: () => ({ notify: mockNotify }),
}));

const mockList = listRos2Jobs as jest.Mock;
const mockGet = getRos2Job as jest.Mock;
const mockStart = startRos2Job as jest.Mock;
const mockCancel = cancelRos2Job as jest.Mock;
const mockPromote = promoteRos2Job as jest.Mock;
const mockRoutes = useAllowedRoutes as jest.Mock;
const mockBags = listAssetBagFiles as jest.Mock;

const job = (over: Record<string, unknown> = {}) => ({
    jobId: "0123456789abcdef0123456789abcdef",
    databaseId: "db1",
    assetId: "a1",
    kind: "camera",
    state: "succeeded",
    relativeFileKey: "bags/run1.mcap",
    versionId: "v1",
    createdBy: "user1",
    createdAt: "2026-12-28T10:00:00Z",
    updatedAt: "2026-12-28T10:05:00Z",
    outputCount: 3,
    outputBytes: 2048,
    ...over,
});

/** Grants the listed method/route pairs; every other pair is refused. */
const allow = (pairs: [string, string][], state: { loading?: boolean; failed?: boolean } = {}) =>
    mockRoutes.mockReturnValue({
        loading: state.loading ?? false,
        failed: state.failed ?? false,
        can: (method: string, route: string) => pairs.some(([m, r]) => m === method && r === route),
    });

const R = DATA_CATALOG_API_ROUTES;
const ALL: [string, string][] = [
    ["GET", R.jobs],
    ["POST", R.jobs],
    ["POST", R.jobCancel],
    ["POST", R.jobPromote],
    ["POST", R.jobOutputUrl],
];

const withKinds = (kinds: string[]) =>
    jest
        .spyOn(appCache, "getItem")
        .mockImplementation((key: string) =>
            key === "config" ? { featuresEnabled: kinds } : undefined
        );

const flush = () => act(async () => undefined);

/** Cloudscape marks a button with a disabledReason aria-disabled, not disabled. */
const isOff = (element: Element | null) =>
    !!element &&
    (element.hasAttribute("disabled") || element.getAttribute("aria-disabled") === "true");

const renderPanel = async (disconnected = false) => {
    const result = render(
        <BucketDisconnectedContext.Provider value={disconnected}>
            <Ros2JobsPanel databaseId="db1" assetId="a1" isActive />
        </BucketDisconnectedContext.Provider>
    );
    await flush();
    return result;
};

beforeEach(() => {
    jest.clearAllMocks();
    jest.useRealTimers();
    withKinds([
        "ASSET_DATA_CATALOG_ROS2_JOBS",
        "ASSET_DATA_CATALOG_ROS2_CAMERA",
        "ASSET_DATA_CATALOG_ROS2_CONVERSION",
    ]);
    allow(ALL);
    mockList.mockResolvedValue([true, { jobs: [job()] }]);
    // No bag listed: the form falls back to a typed path (the cases below that need choices set them).
    mockBags.mockResolvedValue([true, { paths: [], truncated: false }]);
    mockGet.mockResolvedValue([
        true,
        { ...job(), outputs: [{ key: "images/0001.png", bytes: 10 }] },
    ]);
});
afterEach(() => jest.restoreAllMocks());

describe("the start body", () => {
    const form = {
        kind: "camera" as const,
        bag: " bags/run1.mcap ",
        topics: "/cam, ,/cam2",
        operation: "convert",
        segmentSeconds: "",
        mergeWith: [] as string[],
    };

    test("trims the bag and drops empty topics", () => {
        expect(startBodyOf(form)).toEqual({
            kind: "camera",
            relativeFileKey: "/bags/run1.mcap",
            params: { topics: ["/cam", "/cam2"] },
        });
    });

    test("refuses a path that is not a bag, before any request", () => {
        expect(startBodyOf({ ...form, bag: "notes.txt" })).toBe(NOT_A_BAG_HINT);
        expect(startBodyOf({ ...form, bag: "run.mcap.txt" })).toBe(NOT_A_BAG_HINT);
        expect(startBodyOf({ ...form, bag: "RUN.DB3.ZSTD" })).not.toBe(NOT_A_BAG_HINT);
    });

    test("a typed path gains its leading slash; .vams-catalog/ and empty segments are refused", () => {
        expect(bagPathOf("bags/run1.mcap")).toEqual({ path: "/bags/run1.mcap" });
        expect(bagPathOf("/bags/run1.mcap")).toEqual({ path: "/bags/run1.mcap" });
        expect(bagPathOf("/.vams-catalog/ros2/x/out.mcap")).toEqual({ error: CATALOG_BAG_HINT });
        expect(bagPathOf(".VAMS-CATALOG/a.mcap")).toEqual({ error: CATALOG_BAG_HINT });
        // A user folder named catalog is ordinary.
        expect(bagPathOf("catalog/a.mcap")).toEqual({ path: "/catalog/a.mcap" });
        expect(bagPathOf("/a//b.mcap")).toEqual({ error: EMPTY_SEGMENT_HINT });
        expect(bagPathOf("  ")).toEqual({ error: "Choose the bag." });
    });

    test("a split needs whole seconds in range, a merge 1 to 15 bags", () => {
        const split = { ...form, kind: "conversion" as const, operation: "split", topics: "" };
        for (const bad of ["", "0", "1.5", "86401", "1e3x", "-1"]) {
            expect(typeof startBodyOf({ ...split, segmentSeconds: bad })).toBe("string");
        }
        expect(startBodyOf({ ...split, segmentSeconds: "60" })).toEqual({
            kind: "conversion",
            relativeFileKey: "/bags/run1.mcap",
            params: { operation: "split", segmentSeconds: 60 },
        });
        const merge = { ...form, kind: "conversion" as const, operation: "merge", topics: "" };
        expect(startBodyOf({ ...merge, mergeWith: [] })).toBe(MERGE_COUNT_HINT);
        const sixteen = Array.from({ length: 16 }, (_, i) => `/b${i}.mcap`);
        expect(startBodyOf({ ...merge, mergeWith: sixteen })).toBe(MERGE_COUNT_HINT);
        expect(startBodyOf({ ...merge, mergeWith: ["/bags/run1.mcap"] })).toBe(
            "A bag cannot be merged with itself."
        );
        expect(startBodyOf({ ...merge, mergeWith: ["/x.txt"] })).toBe(NOT_A_BAG_HINT);
        expect(startBodyOf({ ...merge, mergeWith: ["b.mcap", "/c.db3", "/b.mcap"] })).toMatchObject(
            {
                params: {
                    operation: "merge",
                    mergeWith: [{ relativeFileKey: "/b.mcap" }, { relativeFileKey: "/c.db3" }],
                },
            }
        );
    });
});

describe("report values", () => {
    test("are text, never markup, and cut at 2,000 characters", () => {
        expect(reportValueText("<img src=x onerror=alert(1)>")).toBe(
            "<img src=x onerror=alert(1)>"
        );
        expect(reportValueText({ a: [1, 2] })).toBe('{"a":[1,2]}');
        expect(reportValueText("x".repeat(5000))).toHaveLength(2001);
        const cyclic: any = {};
        cyclic.self = cyclic;
        expect(typeof reportValueText(cyclic)).toBe("string");
    });

    test("bytes", () => {
        expect(formatBytes(undefined)).toBe("-");
        expect(formatBytes(512)).toBe("512 B");
        expect(formatBytes(2048)).toBe("2.0 KiB");
    });

    test("a hostile report renders as text", async () => {
        mockGet.mockResolvedValue([
            true,
            { ...job(), stats: { "<b>name</b>": "<script>alert(1)</script>" }, outputs: [] },
        ]);
        const { container } = await renderPanel();
        fireEvent.click(screen.getByLabelText(/Open job/));
        await flush();
        expect(screen.getByText("<script>alert(1)</script>")).toBeInTheDocument();
        expect(screen.getByText("<b>name</b>")).toBeInTheDocument();
        expect(container.querySelector("script")).toBeNull();
        expect(container.querySelector("b")).toBeNull();
    });
});

describe("the list", () => {
    test("is read once the API says the role may list, and shows the jobs", async () => {
        await renderPanel();
        expect(mockList).toHaveBeenCalledWith("db1", "a1");
        expect(screen.getByText("bags/run1.mcap")).toBeInTheDocument();
        expect(screen.getByText("Succeeded")).toBeInTheDocument();
        expect(screen.getByText("3 (2.0 KiB)")).toBeInTheDocument();
    });

    test("shows the empty text", async () => {
        mockList.mockResolvedValue([true, { jobs: [] }]);
        await renderPanel();
        expect(screen.getByText(ROS2_JOBS_EMPTY_TEXT)).toBeInTheDocument();
    });

    test("a role the API refuses the list sends no request and says so", async () => {
        allow([]);
        await renderPanel();
        expect(mockList).not.toHaveBeenCalled();
        expect(screen.getByText(ROS2_JOBS_DENIED_MESSAGE)).toBeInTheDocument();
    });

    test("waits while the permissions load", async () => {
        allow(ALL, { loading: true });
        await renderPanel();
        expect(mockList).not.toHaveBeenCalled();
    });

    test("a failed list read shows the API's sentence", async () => {
        mockList.mockResolvedValue([false, { message: "Asset not found", blocked: false }]);
        await renderPanel();
        expect(screen.getByText("Asset not found")).toBeInTheDocument();
    });

    test("an unknown state and kind are shown as the API sent them", async () => {
        mockList.mockResolvedValue([true, { jobs: [job({ state: "weird", kind: "other" })] }]);
        await renderPanel();
        expect(screen.getByText("weird")).toBeInTheDocument();
        expect(screen.getByText("other")).toBeInTheDocument();
    });

    test("is read again while a job is active", async () => {
        jest.useFakeTimers();
        mockList.mockResolvedValue([true, { jobs: [job({ state: "running" })] }]);
        await renderPanel();
        expect(mockList).toHaveBeenCalledTimes(1);
        await act(async () => {
            jest.advanceTimersByTime(15_000);
        });
        expect(mockList).toHaveBeenCalledTimes(2);
        jest.useRealTimers();
    });

    test("is not read again when no job is active", async () => {
        jest.useFakeTimers();
        await renderPanel();
        await act(async () => {
            jest.advanceTimersByTime(60_000);
        });
        expect(mockList).toHaveBeenCalledTimes(1);
        jest.useRealTimers();
    });
});

describe("the gates", () => {
    test("Start is disabled with the reason when the API refuses the start route", async () => {
        allow([["GET", R.jobs]]);
        await renderPanel();
        const start = screen.getByText("Start job").closest("button")!;
        expect(isOff(start)).toBe(true);
        expect(document.body.textContent).toContain(ROS2_START_DENIED_MESSAGE);
    });

    test("Start is disabled when no kind's sub-switch is published", async () => {
        withKinds(["ASSET_DATA_CATALOG_ROS2_JOBS"]);
        await renderPanel();
        expect(isOff(screen.getByText("Start job").closest("button"))).toBe(true);
    });

    test("a disconnected bucket disables Start and Copy", async () => {
        await renderPanel(true);
        expect(isOff(screen.getByText("Start job").closest("button"))).toBe(true);
        expect(isOff(screen.getByLabelText(/Copy the outputs/))).toBe(true);
    });

    test("a failed permission check sends no read and disables Start with the reason", async () => {
        allow([], { failed: true });
        await renderPanel();
        expect(mockList).not.toHaveBeenCalled();
        expect(isOff(screen.getByText("Start job").closest("button"))).toBe(true);
        expect(document.body.textContent).toContain(PERMISSIONS_FAILED_REASON);
    });

    test("Cancel shows only on an active job and follows the cancel route", async () => {
        mockList.mockResolvedValue([true, { jobs: [job({ state: "running" })] }]);
        allow([["GET", R.jobs]]);
        await renderPanel();
        expect(isOff(screen.getByLabelText(/Cancel job/))).toBe(true);
        expect(screen.queryByLabelText(/Copy the outputs/)).toBeNull();
    });

    test("Copy shows only on a succeeded or capped job", async () => {
        mockList.mockResolvedValue([
            true,
            { jobs: [job({ state: "failed", jobId: "f".repeat(32) }), job({ state: "capped" })] },
        ]);
        await renderPanel();
        expect(screen.getAllByLabelText(/Copy the outputs/)).toHaveLength(1);
    });
});

describe("actions", () => {
    test("Start sends the form and reads the list again", async () => {
        mockStart.mockResolvedValue([true, job({ state: "submitted" })]);
        await renderPanel();
        fireEvent.click(screen.getByText("Start job"));
        fireEvent.change(screen.getByLabelText("Bag"), { target: { value: "bags/run2.mcap" } });
        await act(async () => {
            fireEvent.submit(document.querySelector("form")!);
        });
        expect(mockStart).toHaveBeenCalledWith("db1", "a1", {
            kind: "camera",
            relativeFileKey: "/bags/run2.mcap",
        });
        expect(mockList).toHaveBeenCalledTimes(2);
        expect(mockNotify).toHaveBeenCalledWith("success", expect.any(String));
    });

    test("a start that got no reply says the outcome is unknown and reads the list", async () => {
        mockStart.mockResolvedValue([
            false,
            { message: "Network", blocked: false, unanswered: true },
        ]);
        await renderPanel();
        fireEvent.click(screen.getByText("Start job"));
        fireEvent.change(screen.getByLabelText("Bag"), { target: { value: "b.mcap" } });
        await act(async () => {
            fireEvent.submit(document.querySelector("form")!);
        });
        expect(screen.getByText(ROS2_START_OUTCOME_UNKNOWN_MESSAGE)).toBeInTheDocument();
        expect(mockList).toHaveBeenCalledTimes(2);
    });

    test("a non-bag path is refused in the form and sends nothing", async () => {
        await renderPanel();
        fireEvent.click(screen.getByText("Start job"));
        fireEvent.change(screen.getByLabelText("Bag"), { target: { value: "notes.txt" } });
        await act(async () => {
            fireEvent.submit(document.querySelector("form")!);
        });
        expect(screen.getByText(NOT_A_BAG_HINT)).toBeInTheDocument();
        expect(mockStart).not.toHaveBeenCalled();
    });

    test("Cancel asks first, and calls the cancel route only once confirmed", async () => {
        mockList.mockResolvedValue([true, { jobs: [job({ state: "running" })] }]);
        mockCancel.mockResolvedValue([true, job({ state: "cancelled" })]);
        await renderPanel();
        fireEvent.click(screen.getByLabelText(/Cancel job/));
        expect(screen.getByText("Cancel this ROS 2 job?")).toBeInTheDocument();
        fireEvent.click(screen.getByText("Keep running"));
        expect(mockCancel).not.toHaveBeenCalled();
        fireEvent.click(screen.getByLabelText(/Cancel job/));
        await act(async () => {
            fireEvent.click(screen.getByText("Cancel job", { selector: "span" }));
        });
        expect(mockCancel).toHaveBeenCalledWith("db1", "a1", job().jobId);
    });

    test("a cancel the API answers 404 for a listed job says it is another user's job", async () => {
        mockList.mockResolvedValue([true, { jobs: [job({ state: "running" })] }]);
        mockCancel.mockResolvedValue([
            false,
            { status: 404, message: "Job not found", blocked: false },
        ]);
        await renderPanel();
        fireEvent.click(screen.getByLabelText(/Cancel job/));
        await act(async () => {
            fireEvent.click(screen.getByText("Cancel job", { selector: "span" }));
        });
        expect(mockNotify).toHaveBeenCalledWith("error", NOT_YOUR_JOB_TEXT, { duration: 0 });
    });

    test("the bag is chosen from the asset's bags when they can be listed", async () => {
        mockBags.mockResolvedValue([
            true,
            { paths: ["/bags/a.mcap", "/bags/b.db3"], truncated: false },
        ]);
        await renderPanel();
        fireEvent.click(screen.getByText("Start job"));
        await flush();
        expect(mockBags).toHaveBeenCalledWith("db1", "a1");
        // A choice list, not a free-text field.
        expect(screen.getByText("Choose a bag")).toBeInTheDocument();
        expect(screen.queryByPlaceholderText("/bags/run1.mcap")).toBeNull();
    });

    test("a bag listing that fails falls back to a typed path", async () => {
        mockBags.mockResolvedValue([false, { message: "denied", blocked: false, status: 403 }]);
        await renderPanel();
        fireEvent.click(screen.getByText("Start job"));
        await flush();
        expect(screen.getByPlaceholderText("/bags/run1.mcap")).toBeInTheDocument();
    });

    test("a typed path under .vams-catalog/ is refused in the form", async () => {
        await renderPanel();
        fireEvent.click(screen.getByText("Start job"));
        await flush();
        fireEvent.change(screen.getByLabelText("Bag"), {
            target: { value: "/.vams-catalog/ros2/x/out.mcap" },
        });
        await act(async () => {
            fireEvent.submit(document.querySelector("form")!);
        });
        expect(screen.getByText(CATALOG_BAG_HINT)).toBeInTheDocument();
        expect(mockStart).not.toHaveBeenCalled();
    });

    test("an output downloads through the core job output link", async () => {
        mockGet.mockResolvedValueOnce([
            true,
            { ...job(), outputs: [{ id: "o0", key: "images/0001.png", bytes: 10 }] },
        ]);
        mockOutputUrl.mockResolvedValueOnce([
            true,
            {
                jobId: job().jobId,
                outputId: "o0",
                url: "https://example.test/x",
                expiresInSeconds: 300,
            },
        ]);
        await renderPanel();
        fireEvent.click(screen.getByLabelText(/Open job/));
        await flush();
        await act(async () => {
            fireEvent.click(screen.getByLabelText("Download images/0001.png"));
        });
        expect(mockOutputUrl).toHaveBeenCalledWith({ jobId: job().jobId, outputId: "o0" });
        expect(mockTrigger).toHaveBeenCalledWith("https://example.test/x", "0001.png");
    });

    test("a refused download link is reported and starts nothing", async () => {
        mockGet.mockResolvedValueOnce([
            true,
            { ...job(), outputs: [{ id: "o0", key: "images/0001.png", bytes: 10 }] },
        ]);
        mockOutputUrl.mockResolvedValueOnce([false, "Output not found", 404]);
        await renderPanel();
        fireEvent.click(screen.getByLabelText(/Open job/));
        await flush();
        await act(async () => {
            fireEvent.click(screen.getByLabelText("Download images/0001.png"));
        });
        expect(mockTrigger).not.toHaveBeenCalled();
        expect(mockNotify).toHaveBeenCalledWith(
            "error",
            "Download of 0001.png failed: the output is not available to you.",
            { duration: 0 }
        );
    });

    test("Download is greyed without the output link route or an output id", async () => {
        allow(ALL.filter(([, r]) => r !== R.jobOutputUrl));
        mockGet.mockResolvedValueOnce([
            true,
            {
                ...job(),
                outputs: [
                    { id: "o0", key: "images/0001.png", bytes: 10 },
                    { key: "images/0002.png", bytes: 10 },
                ],
            },
        ]);
        await renderPanel();
        fireEvent.click(screen.getByLabelText(/Open job/));
        await flush();
        expect(isOff(screen.getByLabelText("Download images/0001.png"))).toBe(true);
        expect(isOff(screen.getByLabelText("Download images/0002.png"))).toBe(true);
    });

    test("opening a job reads it and pages its outputs", async () => {
        mockGet
            .mockResolvedValueOnce([
                true,
                { ...job(), outputs: [{ key: "images/0001.png", bytes: 10 }], outputsNextStart: 1 },
            ])
            .mockResolvedValueOnce([
                true,
                { ...job(), outputs: [{ key: "images/0002.png", bytes: 10 }] },
            ]);
        await renderPanel();
        fireEvent.click(screen.getByLabelText(/Open job/));
        await flush();
        const report = screen.getByTestId("ros2-job-report");
        expect(within(report).getByText("images/0001.png")).toBeInTheDocument();
        await act(async () => {
            fireEvent.click(within(report).getByText("Show more outputs"));
        });
        expect(mockGet).toHaveBeenLastCalledWith("db1", "a1", job().jobId, {
            outputsStart: 1,
            outputsPageSize: 100,
        });
        expect(within(report).getByText("images/0001.png")).toBeInTheDocument();
        expect(within(report).getByText("images/0002.png")).toBeInTheDocument();
    });
});

describe("the copy dialog", () => {
    const openDialog = async () => {
        await renderPanel();
        fireEvent.click(screen.getByLabelText(/Copy the outputs/));
    };

    test("walks the batches into the folder the first batch chose", async () => {
        mockPromote
            .mockResolvedValueOnce([
                true,
                {
                    jobId: "j",
                    destinationFolder: "bags/run1-ros2",
                    copied: ["images/0001.png", "images/0002.png"],
                    total: 3,
                    skipped: [],
                    nextStart: 2,
                },
            ])
            .mockResolvedValueOnce([
                true,
                {
                    jobId: "j",
                    destinationFolder: "bags/run1-ros2",
                    copied: [],
                    total: 3,
                    skipped: [{ key: "images/x.png", reason: "blockedExtension" }],
                },
            ]);
        await openDialog();
        await act(async () => {
            fireEvent.click(screen.getByText("Copy"));
        });
        await waitFor(() => expect(mockPromote).toHaveBeenCalledTimes(2));
        expect(mockPromote.mock.calls[0]).toEqual(["db1", "a1", job().jobId, {}, undefined]);
        expect(mockPromote.mock.calls[1]).toEqual([
            "db1",
            "a1",
            job().jobId,
            { destinationFolder: "bags/run1-ros2" },
            2,
        ]);
        expect(
            screen.getByText(
                "Copied 2 files to bags/run1-ros2: images/0001.png, images/0002.png; 1 skipped."
            )
        ).toBeInTheDocument();
        expect(screen.getByText("blockedExtension")).toBeInTheDocument();
    });

    test("a copy the API answers 404 says the job is another user's", async () => {
        mockPromote.mockResolvedValueOnce([
            false,
            { status: 404, message: "Job not found", blocked: false },
        ]);
        await openDialog();
        await act(async () => {
            fireEvent.click(screen.getByText("Copy"));
        });
        expect(screen.getByText(NOT_YOUR_JOB_TEXT)).toBeInTheDocument();
    });

    test("a refusal stops the walk and shows the API's sentence", async () => {
        mockPromote.mockResolvedValueOnce([
            false,
            { status: 409, message: "A file already exists at the destination.", blocked: false },
        ]);
        await openDialog();
        fireEvent.change(screen.getByLabelText("Folder"), { target: { value: "out" } });
        await act(async () => {
            fireEvent.click(screen.getByText("Copy"));
        });
        expect(mockPromote).toHaveBeenCalledTimes(1);
        // A typed folder gains the slashes the promote route requires.
        expect(mockPromote.mock.calls[0][3]).toEqual({ destinationFolder: "/out/" });
        expect(screen.getByText("A file already exists at the destination.")).toBeInTheDocument();
    });

    test("stops after the most batches one run sends", async () => {
        mockPromote.mockImplementation(
            async (_d: string, _a: string, _j: string, _b: unknown, start?: number) => [
                true,
                {
                    jobId: "j",
                    destinationFolder: "f",
                    copied: [`f${start ?? 0}.png`],
                    total: 100,
                    skipped: [],
                    nextStart: (start ?? 0) + 1,
                },
            ]
        );
        await openDialog();
        await act(async () => {
            fireEvent.click(screen.getByText("Copy"));
        });
        await waitFor(() => expect(mockPromote).toHaveBeenCalledTimes(50));
        expect(screen.getByText(/most batches one run sends/)).toBeInTheDocument();
    });
});

describe("stable test ids and the copy folder (round 5)", () => {
    test("the Start job form's controls carry one test id each", async () => {
        mockBags.mockResolvedValue([true, { paths: ["/bags/a.mcap"], truncated: false }]);
        await renderPanel();
        fireEvent.click(screen.getByTestId("ros2-start-open"));
        await flush();
        const form = screen.getByTestId("ros2-start-form");
        expect(within(form).getAllByTestId("ros2-start-kind")).toHaveLength(1);
        expect(within(form).getAllByTestId("ros2-start-bag-select")).toHaveLength(1);
        expect(within(form).queryByTestId("ros2-start-bag-input")).toBeNull();
        expect(within(form).getAllByTestId("ros2-start-submit")).toHaveLength(1);
        // The kind starts on the first one the deployment runs, so a spec need not pick it.
        expect(
            within(screen.getByTestId("ros2-start-kind")).getByText("Camera images")
        ).toBeTruthy();
    });

    test("a typed bag path field carries its own test id, and its submit button starts the job", async () => {
        mockStart.mockResolvedValue([true, job({ state: "submitted" })]);
        await renderPanel();
        fireEvent.click(screen.getByTestId("ros2-start-open"));
        await flush();
        const input = screen.getByTestId("ros2-start-bag-input").querySelector("input")!;
        fireEvent.change(input, { target: { value: "bags/run3.mcap" } });
        await act(async () => {
            fireEvent.click(screen.getByTestId("ros2-start-submit"));
        });
        expect(mockStart).toHaveBeenCalledWith("db1", "a1", {
            kind: "camera",
            relativeFileKey: "/bags/run3.mcap",
        });
    });

    test("folderPathOf gives the folder the promote route takes", () => {
        expect(folderPathOf("")).toBe("");
        expect(folderPathOf("   ")).toBe("");
        expect(folderPathOf("out")).toBe("/out/");
        expect(folderPathOf("/out")).toBe("/out/");
        expect(folderPathOf("out/")).toBe("/out/");
        expect(folderPathOf(" /a/b/ ")).toBe("/a/b/");
    });

    test("the copy dialog sends a typed folder with its slashes and shows the result by test id", async () => {
        mockPromote.mockResolvedValueOnce([
            true,
            {
                jobId: "j",
                destinationFolder: "/e2e-out/",
                copied: ["a.png", "b.png", "c.png"],
                skipped: [],
                total: 3,
            },
        ]);
        await renderPanel();
        fireEvent.click(screen.getByLabelText(/Copy the outputs/));
        const dialog = screen.getByTestId("ros2-promote-dialog");
        fireEvent.change(
            within(dialog).getByTestId("ros2-promote-folder").querySelector("input")!,
            {
                target: { value: "e2e-out" },
            }
        );
        await act(async () => {
            fireEvent.click(within(dialog).getByTestId("ros2-promote-submit"));
        });
        expect(mockPromote.mock.calls[0][3]).toEqual({ destinationFolder: "/e2e-out/" });
        expect(screen.getByTestId("ros2-promote-done").textContent).toContain(
            "Copied 3 files to /e2e-out/"
        );
    });
});

describe("the promote answer as the API sends it (round 6, deploy smoke D2 and D3)", () => {
    // The exact body of a recorded promote call on the deployed stack (deploy-D1 evidence, ros2/promote.txt):
    // `copied` is the list of output keys this call copied, `total` the number of outputs.
    const RECORDED_PROMOTE_ANSWER = {
        jobId: "dda03d65938f44bc8e4524bcb57183b2",
        destinationFolder: "/rec/sensors-conversion-dda03d65/",
        copied: ["converted/sensors.mcap", "index.json"],
        skipped: [],
        total: 2,
    };

    test("the result counts the copied keys and names them, never prints the list as text", async () => {
        mockPromote.mockResolvedValueOnce([true, RECORDED_PROMOTE_ANSWER]);
        await renderPanel();
        fireEvent.click(screen.getByLabelText(/Copy the outputs/));
        await act(async () => {
            fireEvent.click(screen.getByTestId("ros2-promote-submit"));
        });
        const done = screen.getByTestId("ros2-promote-done").textContent ?? "";
        expect(done).toContain(
            "Copied 2 files to /rec/sensors-conversion-dda03d65/: converted/sensors.mcap, index.json."
        );
        expect(done).not.toMatch(/Copied 0/);
        expect(done).not.toContain("converted/sensors.mcap,index.json");
        expect(screen.getByText("Copied 2 of 3")).toBeInTheDocument(); // the job's outputCount is 3
    });

    test("batches add their lists; a long list names three and says how many more", async () => {
        const keys = (from: number, count: number) =>
            Array.from({ length: count }, (_, i) => `camera_image-abc/frame_${from + i}.png`);
        mockPromote
            .mockResolvedValueOnce([
                true,
                { ...RECORDED_PROMOTE_ANSWER, copied: keys(0, 200), total: 232, nextStart: 200 },
            ])
            .mockResolvedValueOnce([
                true,
                { ...RECORDED_PROMOTE_ANSWER, copied: keys(200, 32), total: 232 },
            ]);
        await renderPanel();
        fireEvent.click(screen.getByLabelText(/Copy the outputs/));
        await act(async () => {
            fireEvent.click(screen.getByTestId("ros2-promote-submit"));
        });
        await waitFor(() => expect(mockPromote).toHaveBeenCalledTimes(2));
        expect(screen.getByTestId("ros2-promote-done").textContent).toBe(
            "Copied 232 files to /rec/sensors-conversion-dda03d65/: camera_image-abc/frame_0.png, " +
                "camera_image-abc/frame_1.png, camera_image-abc/frame_2.png and 229 more."
        );
    });

    test("promoteDoneText for none, one and skips", () => {
        expect(promoteDoneText([], "/o/", 2)).toBe("Copied 0 files to /o/; 2 skipped.");
        expect(promoteDoneText(["a.png"], "/o/", 0)).toBe("Copied 1 file to /o/: a.png.");
    });

    test("D3: a typed 'out' is sent as '/out/', and the field says what it accepts", async () => {
        mockPromote.mockResolvedValueOnce([
            true,
            { ...RECORDED_PROMOTE_ANSWER, destinationFolder: "/out/" },
        ]);
        await renderPanel();
        fireEvent.click(screen.getByLabelText(/Copy the outputs/));
        const dialog = screen.getByTestId("ros2-promote-dialog");
        expect(dialog.textContent).toContain(
            "A folder path of this asset, such as /recordings/run1-images/."
        );
        expect(dialog.textContent).toContain("A name without a leading or trailing / gets them.");
        fireEvent.change(
            within(dialog).getByTestId("ros2-promote-folder").querySelector("input")!,
            {
                target: { value: "out" },
            }
        );
        await act(async () => {
            fireEvent.click(within(dialog).getByTestId("ros2-promote-submit"));
        });
        expect(mockPromote.mock.calls[0][3]).toEqual({ destinationFolder: "/out/" });
    });
});

describe("the API's cancel decision", () => {
    test("an active job the API says cannot be cancelled shows no Cancel", async () => {
        mockList.mockResolvedValue([
            true,
            { jobs: [{ ...job({ state: "running" }), canCancel: false }] },
        ]);
        await renderPanel();
        expect(screen.queryByLabelText(/Cancel job/)).toBeNull();
    });
});
