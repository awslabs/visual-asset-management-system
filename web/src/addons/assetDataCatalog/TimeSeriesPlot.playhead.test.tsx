/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

const mockPlots: any[] = [];
jest.mock("uplot", () => ({
    __esModule: true,
    default: jest.fn().mockImplementation((opts: any, data: any[][]) => {
        const over = globalThis.document.createElement("div");
        over.getBoundingClientRect = () =>
            ({ left: 10, top: 0, width: 400, height: 200 } as DOMRect);
        const plot = {
            opts,
            data,
            over,
            destroy: jest.fn(),
            setSize: jest.fn(),
            redraw: jest.fn(),
            height: 300,
            bbox: { left: 0, top: 0, width: 1000, height: 400 },
            // one pixel per second in the mock's canvas space
            valToPos: (value: number) => value - 1_766_000_000,
            posToVal: (pos: number) => 1000 + pos,
            ctx: {
                save: jest.fn(),
                restore: jest.fn(),
                beginPath: jest.fn(),
                moveTo: jest.fn(),
                lineTo: jest.fn(),
                stroke: jest.fn(),
                setLineDash: jest.fn(),
            },
        };
        mockPlots.push(plot);
        return plot;
    }),
}));
jest.mock("uplot/dist/uPlot.min.css", () => ({}), { virtual: true });

import TimeSeriesPlot from "./TimeSeriesPlot";
import type { SeriesModel } from "./timeSeriesModel";
import { createPlayheadClock, secondsToNs } from "../../visualizerPlugin/core/playheadClock";

const T = 1_766_000_000; // epoch seconds
const model: SeriesModel = {
    x: [T, T + 60, T + 120],
    bucketCount: 3,
    series: [{ key: "a", label: "a", group: "a", valuePath: "v", avg: [1, 2, 3] }],
};
const view = { from: T * 1000, to: (T + 120) * 1000 };

const renderPlot = (clock?: ReturnType<typeof createPlayheadClock> | null) =>
    render(
        <TimeSeriesPlot
            model={model}
            visibleKeys={["a"]}
            view={view}
            onZoom={jest.fn()}
            ariaLabel="summary"
            clock={clock}
        />
    );
const last = () => mockPlots[mockPlots.length - 1];

beforeEach(() => {
    mockPlots.length = 0;
});

describe("TimeSeriesPlot with a shared playhead", () => {
    test("without a clock nothing about the plot changes", () => {
        renderPlot();
        const wrapper = screen.getByTestId("timeseries-view-plot");
        expect(wrapper.getAttribute("tabindex")).toBeNull();
        expect(wrapper.getAttribute("role")).toBeNull();
        act(() => {
            fireEvent.mouseDown(last().over, { clientX: 50 });
            fireEvent.click(last().over, { clientX: 50 });
        });
        fireEvent.keyDown(wrapper, { key: "ArrowRight" });
    });

    test("the first plot tells the clock the data extent and the clock keeps its own range after", () => {
        const clock = createPlayheadClock();
        renderPlot(clock);
        expect(clock.getState().range).toEqual({
            start: secondsToNs(T),
            end: secondsToNs(T + 120),
        });
        expect(clock.getState().time).toBe(secondsToNs(T));
        const own = { start: 5n, end: 9n };
        const other = createPlayheadClock({ initialRange: own });
        renderPlot(other);
        expect(other.getState().range).toEqual(own);
    });

    test("draws a cursor line at the playhead and redraws, not rebuilds, when it moves", () => {
        const clock = createPlayheadClock();
        renderPlot(clock);
        const plot = last();
        const built = mockPlots.length;
        act(() => clock.seek(secondsToNs(T + 30), "other"));
        expect(mockPlots).toHaveLength(built);
        expect(plot.redraw).toHaveBeenCalled();
        plot.opts.hooks.draw[0](plot);
        expect(plot.ctx.moveTo).toHaveBeenCalledWith(30, 0);
        expect(plot.ctx.lineTo).toHaveBeenCalledWith(30, 400);
        expect(plot.ctx.stroke).toHaveBeenCalled();
    });

    test("draws no line when the playhead lies outside the plot", () => {
        const clock = createPlayheadClock({
            initialRange: { start: secondsToNs(T), end: secondsToNs(T + 5000) },
        });
        renderPlot(clock);
        const plot = last();
        plot.bbox = { left: 0, top: 0, width: 100, height: 400 };
        act(() => clock.seek(secondsToNs(T + 4000), "other"));
        plot.opts.hooks.draw[0](plot);
        expect(plot.ctx.stroke).not.toHaveBeenCalled();
    });

    test("a click publishes the time under the pointer; a drag does not", () => {
        const clock = createPlayheadClock({
            initialRange: { start: 0n, end: secondsToNs(5000) },
        });
        const seen: (string | undefined)[] = [];
        clock.subscribe((_s, c) => seen.push(c.source));
        renderPlot(clock);
        const plot = last();
        fireEvent.mouseDown(plot.over, { clientX: 110 });
        fireEvent.click(plot.over, { clientX: 112 });
        // posToVal(112 - 10) = 1102 seconds
        expect(clock.getState().time).toBe(secondsToNs(1102));
        expect(seen).toContain("timeseries");
        fireEvent.mouseDown(plot.over, { clientX: 110 });
        fireEvent.click(plot.over, { clientX: 300 });
        expect(clock.getState().time).toBe(secondsToNs(1102));
    });

    test("arrow keys, Home and End move the playhead inside the visible window", () => {
        const clock = createPlayheadClock();
        renderPlot(clock);
        const wrapper = screen.getByTestId("timeseries-view-plot");
        expect(wrapper.getAttribute("tabindex")).toBe("0");
        expect(wrapper.getAttribute("aria-label")).toMatch(/arrow keys/);
        act(() => {
            fireEvent.keyDown(wrapper, { key: "ArrowRight" });
        });
        // 1% of a 120 s window
        expect(clock.getState().time).toBe(secondsToNs(T + 1.2));
        act(() => {
            fireEvent.keyDown(wrapper, { key: "ArrowRight", shiftKey: true });
        });
        expect(clock.getState().time).toBe(secondsToNs(T + 1.2 + 12));
        act(() => {
            fireEvent.keyDown(wrapper, { key: "End" });
        });
        expect(clock.getState().time).toBe(secondsToNs(T + 120));
        act(() => {
            fireEvent.keyDown(wrapper, { key: "Home" });
        });
        expect(clock.getState().time).toBe(secondsToNs(T));
    });

    test("stops following when the clock is removed", () => {
        const clock = createPlayheadClock();
        const { rerender } = renderPlot(clock);
        const plot = last();
        rerender(
            <TimeSeriesPlot
                model={model}
                visibleKeys={["a"]}
                view={view}
                onZoom={jest.fn()}
                ariaLabel="summary"
                clock={null}
            />
        );
        const calls = last().redraw.mock.calls.length;
        act(() => clock.seek(secondsToNs(T + 50), "other"));
        expect(last().redraw.mock.calls.length).toBe(calls);
        expect(plot).toBeDefined();
    });
});
