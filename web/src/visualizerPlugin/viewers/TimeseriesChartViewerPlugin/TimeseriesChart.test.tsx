/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, render, waitFor } from "@testing-library/react";

const mockCalls: { opts: any; data: any[][] }[] = [];
jest.mock("uplot", () => ({
    __esModule: true,
    default: jest.fn().mockImplementation((opts: any, data: any[][]) => {
        mockCalls.push({ opts, data });
        return { destroy: jest.fn(), setSize: jest.fn(), height: 300 };
    }),
}));
jest.mock("uplot/dist/uPlot.min.css", () => ({}), { virtual: true });

import TimeseriesChart from "./TimeseriesChart";

beforeEach(() => {
    mockCalls.length = 0;
});

describe("TimeseriesChart", () => {
    it("passes at most 10,000 points per series to uPlot", () => {
        const rows = Array.from({ length: 50_000 }, (_, i) => [i, Math.sin(i)]);
        render(
            <TimeseriesChart
                columns={[
                    { name: "t", type: "bigint" },
                    { name: "v", type: "double" },
                ]}
                rows={rows}
            />
        );
        const data = mockCalls[mockCalls.length - 1].data;
        expect(data[0].length).toBeLessThanOrEqual(10_000);
        expect(data[1].length).toBe(data[0].length);
    });

    it("converts ns integers and ISO timestamps to seconds for the axis", () => {
        render(
            <TimeseriesChart
                columns={[
                    { name: "ts", type: "bigint" },
                    { name: "v", type: "double" },
                ]}
                rows={[
                    ["1730000000123456789", 1],
                    ["1730000001123456789", 2],
                ]}
            />
        );
        expect(mockCalls[mockCalls.length - 1].data[0][0]).toBeCloseTo(1730000000.123456, 3);
        render(
            <TimeseriesChart
                columns={[
                    { name: "at", type: "timestamp" },
                    { name: "v", type: "double" },
                ]}
                rows={[
                    ["2024-10-27T03:33:20.000Z", 1],
                    ["2024-10-27T03:33:21.000Z", 2],
                ]}
            />
        );
        expect(mockCalls[mockCalls.length - 1].data[0]).toEqual([1730000000, 1730000001]);
    });

    it("draws without a choice", () => {
        render(
            <TimeseriesChart
                columns={[
                    { name: "label", type: "string" },
                    { name: "at", type: "timestamp" },
                    { name: "speed", type: "double" },
                ]}
                rows={[
                    ["a", "2024-10-27T03:33:20.000Z", 1.5],
                    ["b", "2024-10-27T03:33:21.000Z", 2.5],
                ]}
            />
        );
        const call = mockCalls[mockCalls.length - 1];
        expect(call.data[1]).toEqual([1.5, 2.5]);
        expect(call.opts.series[1].label).toBe("speed");
    });

    describe("theme tokens", () => {
        const two = {
            columns: [
                { name: "t", type: "bigint" },
                { name: "v", type: "double" },
            ],
            rows: [
                [1, 1],
                [2, 2],
            ],
        };

        it("draws axis, grid and line in the design-token colours, not fixed ones", () => {
            render(<TimeseriesChart {...two} />);
            const { opts } = mockCalls[mockCalls.length - 1];
            // jsdom cannot resolve the CSS variable, so the token's own fallback colour is used.
            expect(opts.axes[0].stroke).toBe("#0f141a");
            expect(opts.axes[1].stroke).toBe("#0f141a");
            expect(opts.axes[0].grid.stroke).toBe("#c6c6cd");
            expect(opts.series[1].stroke).toBe("#688ae8");
            expect(JSON.stringify(opts)).not.toContain("#0972d3");
        });

        it("uses the colour the active theme resolves a token to", () => {
            const real = window.getComputedStyle.bind(window);
            const spy = jest
                .spyOn(window, "getComputedStyle")
                .mockImplementation(
                    (el: Element) => ({ ...real(el), color: "rgb(1, 2, 3)" } as CSSStyleDeclaration)
                );
            render(<TimeseriesChart {...two} />);
            spy.mockRestore();
            expect(mockCalls[mockCalls.length - 1].opts.axes[0].stroke).toBe("rgb(1, 2, 3)");
        });

        it("paints its own opaque surface from the tokens and draws again when the theme changes", async () => {
            const { getByTestId } = render(<TimeseriesChart {...two} />);
            expect(getByTestId("timeseries-chart").style.background).toContain(
                "--color-background-container-content"
            );
            const before = mockCalls.length;
            await act(async () => {
                document.body.classList.add("awsui-dark-mode");
            });
            document.body.classList.remove("awsui-dark-mode");
            await waitFor(() => expect(mockCalls.length).toBeGreaterThan(before));
        });
    });
});
