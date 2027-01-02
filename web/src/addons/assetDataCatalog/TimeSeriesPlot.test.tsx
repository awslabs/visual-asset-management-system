/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

const mockCalls: { opts: any; data: any[][]; destroy: jest.Mock }[] = [];
jest.mock("uplot", () => ({
    __esModule: true,
    default: jest.fn().mockImplementation((opts: any, data: any[][]) => {
        const destroy = jest.fn();
        mockCalls.push({ opts, data, destroy });
        return {
            destroy,
            setSize: jest.fn(),
            height: 300,
            over: undefined,
            select: { left: 100, width: 50, top: 0, height: 0 },
            cursor: { idx: 1, left: 10, top: 5 },
            posToVal: (pos: number) => 1000 + pos,
            setSelect: jest.fn(),
        };
    }),
}));
jest.mock("uplot/dist/uPlot.min.css", () => ({}), { virtual: true });

import TimeSeriesPlot, { dashOf, withAlpha } from "./TimeSeriesPlot";
import type { SeriesModel } from "./timeSeriesModel";

const model: SeriesModel = {
    x: [0, 60, 120],
    bucketCount: 3,
    series: [
        {
            key: "a",
            label: "a",
            group: "a",
            valuePath: "ax",
            avg: [1, 2, 3],
            min: [0, 1, 2],
            max: [2, 3, 4],
        },
        { key: "b", label: "b", group: "b", valuePath: "ax", avg: [5, null, 7] },
    ],
};
const view = { from: 0, to: 120_000 };

beforeEach(() => {
    mockCalls.length = 0;
});

describe("TimeSeriesPlot", () => {
    test("draws each visible line with its own dash, a band for min and max, and gaps unspanned", () => {
        render(
            <TimeSeriesPlot
                model={model}
                visibleKeys={["a", "b"]}
                view={view}
                onZoom={jest.fn()}
                ariaLabel="summary"
            />
        );
        const call = mockCalls[mockCalls.length - 1];
        // x, a avg, a min, a max, b avg
        expect(call.data).toHaveLength(5);
        const lines = call.opts.series.filter((s: any) => s.label && !/ (min|max)$/.test(s.label));
        expect(lines.map((s: any) => s.dash)).toEqual([dashOf(0), dashOf(1)]);
        expect(dashOf(0)).not.toEqual(dashOf(1));
        expect(lines.every((s: any) => s.spanGaps === false)).toBe(true);
        expect(call.opts.bands).toHaveLength(1);
        expect(call.opts.legend.show).toBe(false);
        expect(call.opts.scales.x.range()).toEqual([0, 120]);
    });

    test("a line switched off is not drawn", () => {
        render(
            <TimeSeriesPlot
                model={model}
                visibleKeys={["b"]}
                view={view}
                onZoom={jest.fn()}
                ariaLabel="summary"
            />
        );
        expect(mockCalls[mockCalls.length - 1].data).toHaveLength(2);
    });

    test("a drag over the plot asks the host to zoom to that span and clears the selection", () => {
        const onZoom = jest.fn();
        render(
            <TimeSeriesPlot
                model={model}
                visibleKeys={["a"]}
                view={view}
                onZoom={onZoom}
                ariaLabel="summary"
            />
        );
        const call = mockCalls[mockCalls.length - 1];
        const u = {
            select: { left: 100, width: 50, top: 0, height: 0 },
            posToVal: (pos: number) => 1000 + pos,
            setSelect: jest.fn(),
        };
        call.opts.hooks.setSelect[0](u);
        expect(onZoom).toHaveBeenCalledWith(1_100_000, 1_150_000);
        expect(u.setSelect).toHaveBeenCalled();
        onZoom.mockClear();
        call.opts.hooks.setSelect[0]({ ...u, select: { left: 1, width: 2, top: 0, height: 0 } });
        expect(onZoom).not.toHaveBeenCalled();
    });

    test("the tooltip shows exact values of the hovered bucket in UTC", () => {
        render(
            <TimeSeriesPlot
                model={model}
                visibleKeys={["a", "b"]}
                view={view}
                onZoom={jest.fn()}
                ariaLabel="summary"
            />
        );
        const call = mockCalls[mockCalls.length - 1];
        act(() => {
            call.opts.hooks.setCursor[0]({ cursor: { idx: 1, left: 10, top: 5 } });
        });
        const tip = screen.getByTestId("timeseries-tooltip");
        expect(tip.textContent).toContain("1970-01-01T00:01:00.000Z UTC");
        expect(tip.textContent).toContain("a: avg 2, min 1, max 3");
        // b has no value in the hovered bucket.
        expect(tip.textContent).not.toContain("b:");
        act(() => {
            call.opts.hooks.setCursor[0]({ cursor: { idx: null } });
        });
        expect(screen.queryByTestId("timeseries-tooltip")).toBeNull();
    });

    test("Ctrl with the wheel zooms about the pointer; the plain wheel does nothing", () => {
        const onZoom = jest.fn();
        render(
            <TimeSeriesPlot
                model={model}
                visibleKeys={["a"]}
                view={view}
                onZoom={onZoom}
                ariaLabel="summary"
            />
        );
        const host = screen.getByRole("img");
        fireEvent.wheel(host, { deltaY: -100 });
        expect(onZoom).not.toHaveBeenCalled();
        fireEvent.wheel(host, { deltaY: -100, ctrlKey: true, clientX: 0 });
        expect(onZoom).toHaveBeenCalledTimes(1);
        const [from, to] = onZoom.mock.calls[0];
        expect(to - from).toBe(60_000);
    });

    test("the plot is labelled with the text summary and destroyed on unmount", () => {
        const { unmount } = render(
            <TimeSeriesPlot
                model={model}
                visibleKeys={["a"]}
                view={view}
                onZoom={jest.fn()}
                ariaLabel="2 lines of 3 buckets"
            />
        );
        expect(screen.getByRole("img").getAttribute("aria-label")).toBe("2 lines of 3 buckets");
        const call = mockCalls[mockCalls.length - 1];
        unmount();
        expect(call.destroy).toHaveBeenCalled();
    });

    test("withAlpha reads rgb and hex colours", () => {
        expect(withAlpha("rgb(1, 2, 3)", 0.5)).toBe("rgba(1, 2, 3, 0.5)");
        expect(withAlpha("#0a0b0c", 0.2)).toBe("rgba(10, 11, 12, 0.2)");
        expect(withAlpha("red", 0.2)).toBe("red");
    });
});
