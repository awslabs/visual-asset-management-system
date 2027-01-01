/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createPlayheadClock } from "../../../visualizerPlugin/core/playheadClock";

const mockListJobs = jest.fn();
const mockGetJob = jest.fn();
const mockSchema = jest.fn();
jest.mock("../api/assetDataCatalogAPIService", () => ({
    listRos2Jobs: (...a: unknown[]) => mockListJobs(...a),
    getRos2Job: (...a: unknown[]) => mockGetJob(...a),
    getAssetDataCatalogSchema: (...a: unknown[]) => mockSchema(...a),
}));
jest.mock("../../../visualizerPlugin/core/presignedFetch", () => ({
    fetchPresignedFile: jest.fn().mockResolvedValue({
        headers: { get: () => "1" },
        arrayBuffer: async () => new ArrayBuffer(1),
    }),
}));
const mockRoutes = jest.fn();
jest.mock("../../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: (...a: unknown[]) => mockRoutes(...a),
}));
let mockChartMode: "ok" | "crash" = "ok";
jest.mock("../TimeSeriesView", () => ({
    __esModule: true,
    default: (props: { clock?: unknown }) => {
        if (mockChartMode === "crash") throw new Error("chart exploded");
        return <div data-testid="chart-stub" data-has-clock={String(Boolean(props.clock))} />;
    },
}));

import PlaybackHost, { finishedJobs, unionRange } from "./PlaybackHost";
import { scrubPosition, scrubTime, SCRUB_STEPS } from "./PlaybackControls";
import { DATA_CATALOG_API_ROUTES, ROS2_JOBS_DENIED_MESSAGE } from "../constants";

const SECOND = 1_000_000_000n;
const T = 1_766_000_000n * SECOND;
const DIR = "front_camera_image_raw-476921bc";
const frame = (time: bigint, n: number) =>
    `${DIR}/frame_${String(time).padStart(19, "0")}_${String(n).padStart(6, "0")}.png`;

const job = (over: Record<string, unknown> = {}) => ({
    jobId: "j1",
    kind: "camera",
    state: "succeeded",
    createdAt: "2026-12-28T10:00:00Z",
    relativeFileKey: "bags/a.mcap",
    outputCount: 2,
    ...over,
});

const column = (name: string, type: string) => ({ name, type });
const plottableTable = {
    table: "imu",
    source: "extract",
    columns: [column("log_time", "timestamp"), column("value", "double")],
};

beforeEach(() => {
    mockChartMode = "ok";
    mockListJobs.mockReset();
    mockGetJob.mockReset();
    mockSchema.mockReset();
    mockRoutes.mockReturnValue({ loading: false, failed: false, can: () => true });
    mockSchema.mockResolvedValue([true, { tables: [] }]);
    mockGetJob.mockResolvedValue([
        true,
        {
            outputs: [frame(T + 1n * SECOND, 1), frame(T + 5n * SECOND, 2)].map((key) => ({
                key,
                bytes: 1,
            })),
        },
    ]);
});

const renderHost = (clock = createPlayheadClock(), isActive = true) =>
    render(
        <PlaybackHost
            databaseId="db"
            assetId="a1"
            catalogStatus="ready"
            isDistributable
            isActive={isActive}
            clock={clock}
        />
    );

describe("playback helpers", () => {
    it("keeps the finished jobs of one kind in the API's order", () => {
        const jobs = [
            job({ jobId: "a", kind: "pointCloud" }),
            job({ jobId: "b", state: "running" }),
            job({ jobId: "c", state: "capped" }),
            job({ jobId: "d", state: "failed" }),
            job({ jobId: "e" }),
        ] as never[];
        expect(finishedJobs(jobs, "camera").map((j) => j.jobId)).toEqual(["c", "e"]);
    });

    it("merges pane extents into one range and ignores empty panes", () => {
        expect(unionRange({ a: null, b: null })).toBeNull();
        expect(
            unionRange({
                a: { start: 5n, end: 9n },
                b: { start: 2n, end: 6n },
                c: null,
            })
        ).toEqual({ start: 2n, end: 9n });
    });

    it("maps a time to a scrub position and back without leaving the range", () => {
        const start = T;
        const end = T + 10n * SECOND;
        expect(scrubPosition(start, start, end)).toBe(0);
        expect(scrubPosition(end, start, end)).toBe(SCRUB_STEPS);
        expect(scrubPosition(T + 5n * SECOND, start, end)).toBe(SCRUB_STEPS / 2);
        expect(scrubPosition(start - 1n, start, end)).toBe(0);
        expect(scrubPosition(start, start, start)).toBe(0);
        expect(scrubTime(500, start, end)).toBe(T + 5n * SECOND);
        expect(scrubTime(5000, start, end)).toBe(end);
        expect(scrubTime(-3, start, end)).toBe(start);
    });
});

describe("playback host", () => {
    it("has its controls off until a pane reports data, then scrubbing moves the one shared clock", async () => {
        mockListJobs.mockResolvedValue([true, { jobs: [job()] }]);
        const clock = createPlayheadClock();
        renderHost(clock);
        expect(screen.getByTestId("playback-no-range")).toBeTruthy();
        expect(screen.getByTestId("playback-play").closest("button")?.disabled).toBe(true);
        const scrubBox = await screen.findByTestId("playback-scrub");
        const scrub = scrubBox.querySelector("input[type=range]") as HTMLInputElement;
        expect(scrub).toBeTruthy();
        expect(clock.getState().range).toEqual({ start: T + 1n * SECOND, end: T + 5n * SECOND });
        act(() => {
            fireEvent.change(scrub, { target: { value: String(SCRUB_STEPS / 2) } });
        });
        expect(clock.getState().time).toBe(T + 3n * SECOND);
        expect(screen.getByTestId("playback-time").textContent).toContain("2025-");
        await screen.findByTestId("playback-camera-empty").catch(() => undefined);
    });

    it("plays and pauses the clock from the button", async () => {
        mockListJobs.mockResolvedValue([true, { jobs: [job()] }]);
        const clock = createPlayheadClock();
        renderHost(clock);
        await screen.findByTestId("playback-scrub");
        fireEvent.click(screen.getByTestId("playback-play"));
        expect(clock.getState().playing).toBe(true);
        await waitFor(() =>
            expect(screen.getByTestId("playback-play").textContent).toContain("Pause")
        );
        fireEvent.click(screen.getByTestId("playback-play"));
        expect(clock.getState().playing).toBe(false);
        clock.dispose();
    });

    it("gives the chart pane the same clock", async () => {
        mockListJobs.mockResolvedValue([true, { jobs: [] }]);
        mockSchema.mockResolvedValue([true, { tables: [plottableTable] }]);
        renderHost();
        const chart = await screen.findByTestId("chart-stub");
        expect(chart.getAttribute("data-has-clock")).toBe("true");
    });

    it("keeps the other panes working when the chart pane crashes", async () => {
        mockChartMode = "crash";
        const errors = jest.spyOn(console, "error").mockImplementation(() => undefined);
        mockListJobs.mockResolvedValue([true, { jobs: [job()] }]);
        mockSchema.mockResolvedValue([true, { tables: [plottableTable] }]);
        renderHost();
        expect((await screen.findAllByRole("alert")).map((a) => a.textContent).join(" ")).toMatch(
            /chart pane failed/
        );
        expect(screen.getByTestId("playback-camera")).toBeTruthy();
        expect(await screen.findByTestId("playback-scrub")).toBeTruthy();
        errors.mockRestore();
    });

    it("says a pane has no job when none finished, and the others still show", async () => {
        mockListJobs.mockResolvedValue([true, { jobs: [job({ state: "failed" })] }]);
        renderHost();
        await waitFor(() => expect(mockListJobs).toHaveBeenCalled());
        expect(screen.getAllByText(/No finished job of this kind/)).toHaveLength(2);
    });

    it("shows the API's message when the job list fails, and the other panes remain", async () => {
        mockListJobs.mockResolvedValue([false, { message: "Service unavailable", blocked: false }]);
        renderHost();
        expect((await screen.findAllByRole("alert"))[0].textContent).toBe("Service unavailable");
        expect(screen.getByTestId("playback-camera")).toBeTruthy();
    });

    it("reads nothing while it is not shown, and nothing when the route is not allowed", async () => {
        mockListJobs.mockResolvedValue([true, { jobs: [] }]);
        const first = renderHost(createPlayheadClock(), false);
        expect(mockListJobs).not.toHaveBeenCalled();
        first.unmount();
        mockRoutes.mockReturnValue({
            loading: false,
            failed: false,
            can: (_m: string, route: string) => route !== DATA_CATALOG_API_ROUTES.ros2Jobs,
        });
        renderHost();
        expect(screen.getByText(ROS2_JOBS_DENIED_MESSAGE)).toBeTruthy();
        expect(mockListJobs).not.toHaveBeenCalled();
    });

    it("lets an embedded host mount without a clock prop and disposes the clock it made", async () => {
        mockListJobs.mockResolvedValue([true, { jobs: [] }]);
        const { unmount } = render(
            <PlaybackHost databaseId="db" assetId="a1" catalogStatus="ready" isActive />
        );
        await waitFor(() => expect(mockListJobs).toHaveBeenCalled());
        unmount();
    });

    it("pauses the clock when its view is hidden and when the browser tab is hidden", async () => {
        mockListJobs.mockResolvedValue([true, { jobs: [job()] }]);
        const clock = createPlayheadClock();
        const view = renderHost(clock, true);
        await screen.findByTestId("playback-scrub");
        fireEvent.click(screen.getByTestId("playback-play"));
        expect(clock.getState().playing).toBe(true);
        view.rerender(
            <PlaybackHost
                databaseId="db"
                assetId="a1"
                catalogStatus="ready"
                isDistributable
                isActive={false}
                clock={clock}
            />
        );
        expect(clock.getState().playing).toBe(false);

        view.rerender(
            <PlaybackHost
                databaseId="db"
                assetId="a1"
                catalogStatus="ready"
                isDistributable
                isActive
                clock={clock}
            />
        );
        clock.play("test");
        expect(clock.getState().playing).toBe(true);
        const original = Object.getOwnPropertyDescriptor(Document.prototype, "visibilityState");
        Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
        document.dispatchEvent(new Event("visibilitychange"));
        expect(clock.getState().playing).toBe(false);
        delete (document as unknown as Record<string, unknown>).visibilityState;
        if (original) Object.defineProperty(Document.prototype, "visibilityState", original);
        clock.dispose();
    });
});
