/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import { BUCKET_ALIAS } from "./bucketAdapter";

const mockStart = jest.fn();
const mockCancel = jest.fn();
const mockRetry = jest.fn();
let mockState: Record<string, unknown> = { phase: "idle", warnings: [], canRetry: false };
// The view holds two queries, the plot's and the extent's (for "All the data"), in that order.
const mockExtentStart = jest.fn();
let mockExtentState: Record<string, unknown> = { phase: "idle", warnings: [], canRetry: false };
let mockHookCalls = 0;
jest.mock("./useDataCatalogQuery", () => ({
    useDataCatalogQuery: () =>
        mockHookCalls++ % 2 === 0
            ? {
                  state: mockState,
                  start: mockStart,
                  cancel: mockCancel,
                  retry: mockRetry,
                  refresh: jest.fn(),
              }
            : {
                  state: mockExtentState,
                  start: mockExtentStart,
                  cancel: mockCancel,
                  retry: jest.fn(),
                  refresh: jest.fn(),
              },
}));
const mockRoutes = jest.fn();
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: (...args: unknown[]) => mockRoutes(...args),
}));
const mockResults = jest.fn();
jest.mock("./api/assetDataCatalogAPIService", () => ({
    ...jest.requireActual("./api/assetDataCatalogAPIService"),
    getDataCatalogQueryResults: (...args: unknown[]) => mockResults(...args),
}));
jest.mock("./TimeSeriesPlot", () => {
    const MockReact = require("react");
    return {
        __esModule: true,
        default: MockReact.forwardRef((props: any, ref: any) => {
            MockReact.useImperativeHandle(ref, () => ({
                toPng: async () => null,
                colors: () => ["#111111"],
            }));
            return (
                <div data-testid="plot-mock" data-visible={props.visibleKeys.length}>
                    <span data-testid="plot-view">{`${props.view.from}-${props.view.to}`}</span>
                    <button onClick={() => props.onZoom(props.view.from, props.view.from + 60_000)}>
                        mock zoom
                    </button>
                </div>
            );
        }),
    };
});

import TimeSeriesView from "./TimeSeriesView";

const table = {
    table: "imu",
    columns: [
        { name: "log_time_ns", type: "bigint" },
        { name: "topic", type: "string" },
        { name: "ax", type: "double" },
    ],
};
const databaseScope = { kind: "database", databaseId: "db1" } as const;
const allow = (denied = false) =>
    mockRoutes.mockReturnValue({
        loading: false,
        failed: false,
        can: () => !denied,
    });
const bucketRows = (groups: number) =>
    Array.from({ length: groups }, (_, g) => ["0", `g${g}`, 1, 0, 2]);
const page = (rows: unknown[][], extra: Record<string, unknown> = {}) => [
    true,
    {
        columns: [
            { name: BUCKET_ALIAS, type: "bigint" },
            { name: "series_group", type: "string" },
            { name: "v0_avg", type: "double" },
            { name: "v0_min", type: "double" },
            { name: "v0_max", type: "double" },
        ],
        rows,
        truncated: false,
        warnings: [],
        ...extra,
    },
];

/** The range of a request in milliseconds (the time column counts nanoseconds). */
const spanMs = (request: any): number =>
    Number((BigInt(request.where.to) - BigInt(request.where.from)) / BigInt(1_000_000));
const bucketOf = (request: any) => request.select.find((p: any) => p.kind === "bucket");

const flush = async () => {
    await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
    });
};

const renderView = (props: Record<string, unknown> = {}) =>
    render(<TimeSeriesView scope={databaseScope} table={table} {...(props as object)} />);

const plot = async (groupBy = true) => {
    if (groupBy) {
        const wrapper = createWrapper(document.body);
        // Time column, Time unit (an integer time column), then Group by.
        const select = wrapper.findAllSelects()[2];
        select.openDropdown();
        select.selectOption(2);
    }
    fireEvent.click(screen.getByRole("button", { name: "Plot" }));
    await flush();
};

beforeEach(() => {
    jest.clearAllMocks();
    jest.useFakeTimers();
    mockState = { phase: "idle", warnings: [], canRetry: false };
    mockExtentState = { phase: "idle", warnings: [], canRetry: false };
    mockHookCalls = 0;
    allow();
    mockResults.mockResolvedValue(page(bucketRows(2)));
});
afterEach(() => jest.useRealTimers());

describe("TimeSeriesView", () => {
    test("Plot starts one bucketed aggregate query over the chosen range", async () => {
        renderView();
        await plot(false);
        expect(mockStart).toHaveBeenCalledTimes(1);
        const request = mockStart.mock.calls[0][0];
        expect(request.mode).toBe("aggregate");
        expect(request.table).toBe("imu");
        expect(bucketOf(request)).toMatchObject({ kind: "bucket", ref: { column: "log_time_ns" } });
        expect(bucketOf(request).unit).toBeUndefined();
        expect(request.groupBy).toBeUndefined();
        expect(request.limit).toBe(10000);
        expect(request.where.kind).toBe("timeRange");
        expect(typeof request.where.from).toBe("bigint");
        expect(spanMs(request)).toBe(86_400_000);
    });

    test("the host's request transform (the asset filter) is applied", async () => {
        const transform = jest.fn((request: any) => ({ ...request, limit: 5 }));
        renderView({ transformRequest: transform });
        await plot(false);
        expect(mockStart.mock.calls[0][0].limit).toBe(5);
    });

    test("Plot is greyed with the reason for a role that may not query", async () => {
        allow(true);
        renderView();
        const button = screen.getByRole("button", { name: "Plot" });
        expect(
            button.hasAttribute("disabled") || button.getAttribute("aria-disabled") === "true"
        ).toBe(true);
        fireEvent.click(button);
        expect(mockStart).not.toHaveBeenCalled();
    });

    test("a finished query is read and drawn: summary, caption and a data table", async () => {
        const view = renderView();
        await plot();
        mockState = { phase: "succeeded", queryId: "q1", warnings: [], canRetry: false };
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        await flush();
        expect(mockResults).toHaveBeenCalledWith(
            "q1",
            expect.objectContaining({ pageSize: 1000 }),
            expect.anything()
        );
        expect(screen.getByTestId("plot-mock")).toBeTruthy();
        expect(screen.getByTestId("timeseries-summary").textContent).toContain("2 lines");
        expect(screen.getByTestId("timeseries-caption").textContent).toContain("Times are UTC");
        fireEvent.click(screen.getByLabelText("Show the values as a table"));
        expect(screen.getByTestId("timeseries-data-table")).toBeTruthy();
    });

    test("more than twelve lines: twelve drawn, the rest listed and capped", async () => {
        mockResults.mockResolvedValue(page(bucketRows(15)));
        const view = renderView();
        await plot();
        mockState = { phase: "succeeded", queryId: "q1", warnings: [], canRetry: false };
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        await flush();
        expect(screen.getByTestId("plot-mock").getAttribute("data-visible")).toBe("12");
        expect(screen.getByText(/15 lines came back; 12 are drawn/)).toBeTruthy();
        const off = screen.getByRole("button", { name: "g9" });
        expect(off.getAttribute("aria-pressed")).toBe("false");
        expect(off.hasAttribute("disabled")).toBe(true);
        fireEvent.click(screen.getByRole("button", { name: "g0" }));
        expect(screen.getByTestId("plot-mock").getAttribute("data-visible")).toBe("11");
        expect(screen.getByRole("button", { name: "g9" }).hasAttribute("disabled")).toBe(false);
    });

    test("zoom asks again after a pause, with a finer bucket, and Reset zoom restores the range", async () => {
        const view = renderView();
        await plot(false);
        mockState = { phase: "succeeded", queryId: "q1", warnings: [], canRetry: false };
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        await flush();
        const first = bucketOf(mockStart.mock.calls[0][0]);
        mockStart.mockClear();
        fireEvent.click(screen.getByText("mock zoom"));
        expect(mockStart).not.toHaveBeenCalled();
        act(() => {
            jest.advanceTimersByTime(500);
        });
        expect(mockStart).toHaveBeenCalledTimes(1);
        const zoomed = mockStart.mock.calls[0][0];
        expect(spanMs(zoomed)).toBe(60_000);
        expect(bucketOf(zoomed).width).toBeLessThan(first.width);
        mockStart.mockClear();
        fireEvent.click(screen.getByRole("button", { name: "Reset zoom" }));
        // The first view is in the cache, so nothing is asked again.
        expect(mockStart).not.toHaveBeenCalled();
        const [from, to] = screen.getByTestId("plot-view").textContent!.split("-").map(Number);
        expect(to - from).toBe(86_400_000);
    });

    test("keys zoom, pan and reset", async () => {
        const view = renderView();
        await plot(false);
        mockState = { phase: "succeeded", queryId: "q1", warnings: [], canRetry: false };
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        await flush();
        mockStart.mockClear();
        const group = screen.getByTestId("timeseries-view");
        fireEvent.keyDown(group, { key: "+" });
        act(() => {
            jest.advanceTimersByTime(500);
        });
        const zoomed = mockStart.mock.calls[0][0];
        expect(spanMs(zoomed)).toBe(43_200_000);
        mockStart.mockClear();
        fireEvent.keyDown(group, { key: "0" });
        const [from, to] = screen.getByTestId("plot-view").textContent!.split("-").map(Number);
        expect(to - from).toBe(86_400_000);
        mockStart.mockClear();
        fireEvent.keyDown(group, { key: "q" });
        expect(mockStart).not.toHaveBeenCalled();
    });

    test("a repeated view comes from the cache, with no second query", async () => {
        const view = renderView();
        await plot(false);
        mockState = { phase: "succeeded", queryId: "q1", warnings: [], canRetry: false };
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        await flush();
        mockStart.mockClear();
        fireEvent.click(screen.getByRole("button", { name: "Reset zoom" }));
        expect(mockStart).not.toHaveBeenCalled();
    });

    test("a result that lacks the bucket column says so", async () => {
        mockResults.mockResolvedValue([
            true,
            { columns: [{ name: "x", type: "int" }], rows: [], truncated: false, warnings: [] },
        ]);
        const view = renderView();
        await plot(false);
        mockState = { phase: "succeeded", queryId: "q1", warnings: [], canRetry: false };
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        await flush();
        expect(screen.getByText(/does not hold the time buckets/)).toBeTruthy();
    });

    test("a page that fails to read says so and draws nothing", async () => {
        mockResults.mockResolvedValue([false, { message: "boom", blocked: false }]);
        const view = renderView();
        await plot(false);
        mockState = { phase: "succeeded", queryId: "q1", warnings: [], canRetry: false };
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        await flush();
        expect(screen.getByText(/buckets could not be read/)).toBeTruthy();
        expect(screen.queryByTestId("plot-mock")).toBeNull();
    });

    test("Export CSV saves the plotted buckets", async () => {
        const create = jest.fn(() => "blob:x");
        (URL as any).createObjectURL = create;
        (URL as any).revokeObjectURL = jest.fn();
        const view = renderView();
        await plot(false);
        mockState = { phase: "succeeded", queryId: "q1", warnings: [], canRetry: false };
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        await flush();
        fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));
        expect(create).toHaveBeenCalledTimes(1);
        const blob = (create.mock.calls[0] as unknown[])[0] as Blob;
        expect(blob.type).toContain("text/csv");
    });

    test("the time unit of an integer column changes the range and width it sends", async () => {
        const ms = {
            table: "telemetry",
            columns: [
                { name: "t_ms", type: "bigint" },
                { name: "v", type: "double" },
            ],
        };
        render(<TimeSeriesView scope={databaseScope} table={ms} />);
        const unit = createWrapper(document.body).findAllSelects()[1];
        expect(unit.findTrigger().getElement().textContent).toContain("Milliseconds");
        fireEvent.click(screen.getByRole("button", { name: "Plot" }));
        await flush();
        const request = mockStart.mock.calls[0][0];
        expect(request.where.kind).toBe("between");
        const [from, last] = request.where.literals;
        expect(BigInt(last) - BigInt(from)).toBe(BigInt(86_400_000 - 1));
        // One day, 1,000 buckets at most: the next ladder step is 5 min, written in milliseconds.
        expect(bucketOf(request).width).toBe(300_000);
    });

    test("a timestamp column sends a calendar unit and timestamp literals, and shows no unit picker", async () => {
        const stamped = {
            table: "events",
            columns: [
                { name: "ts", type: "timestamp" },
                { name: "v", type: "double" },
            ],
        };
        render(<TimeSeriesView scope={databaseScope} table={stamped} />);
        expect(screen.queryByText("Time unit")).toBeNull();
        fireEvent.click(screen.getByRole("button", { name: "Plot" }));
        await flush();
        const request = mockStart.mock.calls[0][0];
        expect(bucketOf(request)).toEqual({
            kind: "bucket",
            ref: { column: "ts" },
            unit: "hour",
            as: "bucket_start",
        });
        expect(request.where.from.kind).toBe("timestamp");
    });

    test("the API's buckets:overLimit warning is shown as a cut result", async () => {
        const view = renderView();
        await plot(false);
        mockState = {
            phase: "succeeded",
            queryId: "q1",
            warnings: ["buckets:overLimit"],
            canRetry: false,
        };
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        await flush();
        expect(screen.getByText(/Some buckets were left out/)).toBeTruthy();
    });

    test("All the data asks the table for its first and last time, then plots that window", async () => {
        const view = renderView();
        const range = createWrapper(document.body)
            .findAllSelects()
            .find((s) => s.findTrigger().getElement().textContent?.includes("Last 24 hours"))!;
        range.openDropdown();
        range.selectOptionByValue("data");
        fireEvent.click(screen.getByRole("button", { name: "Plot" }));
        await flush();
        expect(mockStart).not.toHaveBeenCalled();
        const extentRequest = mockExtentStart.mock.calls[0][0];
        expect(extentRequest).toMatchObject({ table: "imu", mode: "aggregate", limit: 1 });
        expect(extentRequest.where).toBeUndefined();
        // A recording from 2023, far outside any "last N days" range.
        mockResults.mockResolvedValueOnce([
            true,
            {
                columns: [
                    { name: "time_first", type: "bigint" },
                    { name: "time_last", type: "bigint" },
                ],
                rows: [["1700000000000000000", "1700000060000000000"]],
                truncated: false,
                warnings: [],
            },
        ]);
        mockExtentState = { phase: "succeeded", queryId: "e1", warnings: [], canRetry: false };
        mockHookCalls = 0;
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        await flush();
        expect(mockResults).toHaveBeenCalledWith("e1", { pageSize: 1 }, expect.anything());
        const plotRequest = mockStart.mock.calls[0][0];
        expect(plotRequest.where.from).toBe(BigInt("1700000000000000000"));
        expect(BigInt(plotRequest.where.to)).toBeGreaterThan(BigInt("1700000060000000000"));
    });

    test("an extent query that finishes without a Plot draws nothing", async () => {
        mockExtentState = { phase: "succeeded", queryId: "e9", warnings: [], canRetry: false };
        renderView();
        await flush();
        expect(mockResults).not.toHaveBeenCalled();
        expect(mockStart).not.toHaveBeenCalled();
    });

    test("the real-data CSV case: a text time column and a plain integer get no time axis, and nothing is sent", async () => {
        const csv = {
            table: "runs",
            columns: [
                { name: "t", type: "string" },
                { name: "x", type: "bigint" },
                { name: "y", type: "double" },
            ],
        };
        render(<TimeSeriesView scope={databaseScope} table={csv} />);
        expect(screen.getByTestId("timeseries-no-time-column").textContent).toMatch(
            /no column the time series can use/
        );
        const plot = screen.getByRole("button", { name: "Plot" });
        expect(plot.hasAttribute("disabled") || plot.getAttribute("aria-disabled") === "true").toBe(
            true
        );
        fireEvent.click(plot);
        await flush();
        expect(mockStart).not.toHaveBeenCalled();
        expect(mockExtentStart).not.toHaveBeenCalled();
    });

    test("an extractor time column keeps timeRange; the API takes it there", async () => {
        renderView();
        await plot(false);
        expect(mockStart.mock.calls[0][0].where.kind).toBe("timeRange");
    });

    test("a truncated result is flagged", async () => {
        const view = renderView();
        await plot(false);
        mockState = {
            phase: "succeeded",
            queryId: "q1",
            warnings: ["truncated:rows"],
            canRetry: false,
        };
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        await flush();
        expect(screen.getByText(/Some buckets were left out/)).toBeTruthy();
    });

    test("a throttled plot offers Retry once the API's wait is over", async () => {
        const view = renderView();
        await plot(false);
        const throttled = (canRetry: boolean) => {
            mockState = {
                phase: "throttled",
                error: "Too many concurrent queries. Retry in 5 s.",
                warnings: [],
                canRetry,
            };
            mockHookCalls = 0;
            view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        };
        mockState = { phase: "starting", warnings: [], canRetry: false };
        mockHookCalls = 0;
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        throttled(false);
        const retry = screen.getByRole("button", { name: "Retry" });
        expect(
            retry.hasAttribute("disabled") || retry.getAttribute("aria-disabled") === "true"
        ).toBe(true);
        throttled(true);
        fireEvent.click(screen.getByRole("button", { name: "Retry" }));
        expect(mockRetry).toHaveBeenCalledTimes(1);
    });

    test("Plot again hides the last plot's throttle message while the extent is read", async () => {
        const view = renderView();
        await plot(false);
        // The hook passes through "starting" on every start, then the API says no.
        mockState = { phase: "starting", warnings: [], canRetry: false };
        mockHookCalls = 0;
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        mockState = {
            phase: "throttled",
            error: "Too many concurrent queries. Retry in 5 s.",
            warnings: [],
            canRetry: false,
        };
        mockHookCalls = 0;
        view.rerender(<TimeSeriesView scope={databaseScope} table={table} />);
        expect(screen.getByTestId("timeseries-query-error").textContent).toMatch(
            /Too many concurrent queries/
        );
        const range = createWrapper(document.body)
            .findAllSelects()
            .find((s) => s.findTrigger().getElement().textContent?.includes("Last 24 hours"))!;
        range.openDropdown();
        range.selectOptionByValue("data");
        fireEvent.click(screen.getByRole("button", { name: "Plot" }));
        await flush();
        expect(mockExtentStart).toHaveBeenCalledTimes(1);
        expect(screen.queryByTestId("timeseries-query-error")).toBeNull();
    });

    // D5, the numbers from a deployed ROS 2 extract table: 30 rows in two runs of about 3 s, at
    // 0-3 s and 100-103 s, in nanoseconds. "All the data" plots 12 half-second buckets; the first
    // zoom lands in the gap between the runs and comes back empty.
    test("All the data on a table with a gap: a zoom into the gap keeps the controls to come back", async () => {
        const camera = {
            table: "camera_image",
            columns: [
                { name: "height", type: "bigint" },
                { name: "log_time_ns", type: "bigint" },
                { name: "publish_time_ns", type: "bigint" },
            ],
        };
        const assetScope = {
            kind: "asset",
            databaseId: "r3d2-ros",
            assetId: "a1",
            catalogStatus: "ready",
        } as const;
        const first = BigInt("1767225600000000000");
        const halfSecond = BigInt(500_000_000);
        const offsets = [0, 1, 2, 3, 4, 5, 200, 201, 202, 203, 204, 205];
        const rows = offsets.map((n) => [
            (first + BigInt(n) * halfSecond).toString(),
            240.0,
            240,
            240,
        ]);
        const bucketPage = (body: unknown[][]) => [
            true,
            {
                columns: [
                    { name: BUCKET_ALIAS, type: "bigint" },
                    { name: "v0_avg", type: "double" },
                    { name: "v0_min", type: "bigint" },
                    { name: "v0_max", type: "bigint" },
                ],
                rows: body,
                truncated: false,
                warnings: [],
            },
        ];
        const rerender = (view: ReturnType<typeof render>) => {
            mockHookCalls = 0;
            view.rerender(<TimeSeriesView scope={assetScope} table={camera} />);
        };

        const view = render(<TimeSeriesView scope={assetScope} table={camera} />);
        const range = createWrapper(document.body)
            .findAllSelects()
            .find((s) => s.findTrigger().getElement().textContent?.includes("Last 24 hours"))!;
        range.openDropdown();
        range.selectOptionByValue("data");
        fireEvent.click(screen.getByRole("button", { name: "Plot" }));
        await flush();
        mockResults.mockResolvedValueOnce([
            true,
            {
                columns: [
                    { name: "time_first", type: "bigint" },
                    { name: "time_last", type: "bigint" },
                ],
                rows: [["1767225600000000000", "1767225702900000000"]],
                truncated: true,
                warnings: [],
            },
        ]);
        mockExtentState = { phase: "succeeded", queryId: "e1", warnings: [], canRetry: false };
        rerender(view);
        await flush();
        const request = mockStart.mock.calls[0][0];
        expect(request.where.kind).toBe("timeRange");
        expect(request.where.from).toBe(first);
        expect(bucketOf(request).width).toBe(500_000_000);

        mockResults.mockResolvedValueOnce(bucketPage(rows));
        mockState = { phase: "succeeded", queryId: "q1", warnings: [], canRetry: false };
        rerender(view);
        await flush();
        expect(screen.getByTestId("timeseries-caption").textContent).toContain(
            "Showing 12 buckets"
        );

        // Zoom in: the middle half of the window, 26-77 s, holds no row.
        mockStart.mockClear();
        fireEvent.keyDown(screen.getByTestId("timeseries-view"), { key: "+" });
        act(() => {
            jest.advanceTimersByTime(500);
        });
        expect(mockStart).toHaveBeenCalledTimes(1);
        mockResults.mockResolvedValueOnce(bucketPage([]));
        mockState = { phase: "succeeded", queryId: "q2", warnings: [], canRetry: false };
        rerender(view);
        await flush();
        expect(screen.getByTestId("timeseries-zoom-empty").textContent).toMatch(
            /No buckets in this zoomed window/
        );
        expect(screen.queryByText("No buckets in this range.")).toBeNull();
        expect(screen.queryByRole("button", { name: "Export CSV" })).toBeNull();

        // Reset zoom comes back from the cache: the 12 buckets, no new query.
        mockStart.mockClear();
        fireEvent.click(screen.getByRole("button", { name: "Reset zoom" }));
        expect(mockStart).not.toHaveBeenCalled();
        expect(screen.getByTestId("timeseries-caption").textContent).toContain(
            "Showing 12 buckets"
        );
    });
});
