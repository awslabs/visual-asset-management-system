/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import { BUCKET_ALIAS } from "./bucketAdapter";

const mockStart = jest.fn();
let mockState: Record<string, unknown> = { phase: "idle", warnings: [], canRetry: false };
// The view holds two queries, the plot's and the extent's, in that order; the extent stays idle here.
let mockHookCalls = 0;
jest.mock("./useDataCatalogQuery", () => ({
    useDataCatalogQuery: () =>
        mockHookCalls++ % 2 === 0
            ? {
                  state: mockState,
                  start: mockStart,
                  cancel: jest.fn(),
                  retry: jest.fn(),
                  refresh: jest.fn(),
              }
            : {
                  state: { phase: "idle", warnings: [], canRetry: false },
                  start: jest.fn(),
                  cancel: jest.fn(),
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
        default: MockReact.forwardRef(() => <div data-testid="plot-mock" />),
    };
});

import TimeSeriesView from "./TimeSeriesView";
import { readSavedViews, stateFromHash, type TimeSeriesViewState } from "./timeSeriesState";

const table = {
    table: "imu",
    columns: [
        { name: "log_time_ns", type: "bigint" },
        { name: "topic", type: "string" },
        { name: "ax", type: "double" },
        { name: "ay", type: "double" },
    ],
};
const scope = { kind: "database", databaseId: "db1" } as const;
const WINDOW = { from: 1_760_000_000_000, to: 1_760_003_600_000 };
const linked: TimeSeriesViewState = {
    v: 1,
    table: "imu",
    time: "log_time_ns",
    values: ["ay"],
    group: "topic",
    band: false,
    range: "7d",
    bucket: "60000",
    window: WINDOW,
};

const flush = async () => {
    await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
    });
};
const succeed = (view: ReturnType<typeof render>, props: Record<string, unknown> = {}) => {
    mockState = { phase: "succeeded", queryId: "q1", warnings: [], canRetry: false };
    mockHookCalls = 0;
    view.rerender(<TimeSeriesView scope={scope} table={table} {...(props as object)} />);
};
const selects = () => createWrapper(document.body).findAllSelects();

beforeEach(() => {
    jest.clearAllMocks();
    window.localStorage.clear();
    mockState = { phase: "idle", warnings: [], canRetry: false };
    mockHookCalls = 0;
    mockRoutes.mockReturnValue({ loading: false, failed: false, can: () => true, userId: "u1" });
    mockResults.mockResolvedValue([
        true,
        {
            columns: [
                { name: BUCKET_ALIAS, type: "bigint" },
                { name: "series_group", type: "string" },
                { name: "v0_avg", type: "double" },
            ],
            rows: [
                ["0", "asset-1", 1],
                ["0", "asset-2", 2],
            ],
            truncated: false,
            warnings: [],
        },
    ]);
});

describe("a link", () => {
    test("fills the controls, says so, and the first Plot uses the window of the link", async () => {
        render(<TimeSeriesView scope={scope} table={table} initial={linked} />);
        expect(screen.getByText(/opened from a link/)).toBeTruthy();
        expect(mockStart).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole("button", { name: "Plot" }));
        await flush();
        const request = mockStart.mock.calls[0][0];
        // log_time_ns counts nanoseconds: the window goes out as integers in that unit.
        expect(request.where.from).toBe(BigInt(WINDOW.from) * BigInt(1_000_000));
        expect(request.where.to).toBe(BigInt(WINDOW.to) * BigInt(1_000_000));
        expect(
            request.select.some((p: any) => p.kind === "column" && p.ref.column === "topic")
        ).toBe(true);
        expect(request.select.filter((p: any) => p.kind === "aggregate")).toHaveLength(1);
        expect(screen.queryByText(/opened from a link/)).toBeNull();
    });

    test("names the table does not have are ignored, not trusted", async () => {
        render(
            <TimeSeriesView
                scope={scope}
                table={table}
                initial={{
                    ...linked,
                    time: "nope",
                    values: ["ghost"],
                    group: "ghost",
                    window: undefined,
                }}
            />
        );
        fireEvent.click(screen.getByRole("button", { name: "Plot" }));
        await flush();
        const request = mockStart.mock.calls[0][0];
        const bucket = request.select.find((p: any) => p.kind === "bucket");
        expect(bucket.ref.column).toBe("log_time_ns");
        const text = JSON.stringify(request, (_k, v) => (typeof v === "bigint" ? v.toString() : v));
        expect(text).not.toContain("ghost");
    });

    test("a link keeps the time unit of an integer column", async () => {
        const writeText = jest.fn().mockResolvedValue(undefined);
        Object.assign(navigator, { clipboard: { writeText } });
        render(
            <TimeSeriesView scope={scope} table={table} initial={{ ...linked, timeUnit: "us" }} />
        );
        fireEvent.click(screen.getByRole("button", { name: "Plot" }));
        await flush();
        expect(mockStart.mock.calls[0][0].where.from).toBe(BigInt(WINDOW.from) * BigInt(1000));
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
        });
        const link = writeText.mock.calls[0][0] as string;
        expect(stateFromHash(link.slice(link.indexOf("#")))!.timeUnit).toBe("us");
    });

    test("a link made here carries the settings and no data", async () => {
        const writeText = jest.fn().mockResolvedValue(undefined);
        Object.assign(navigator, { clipboard: { writeText } });
        render(<TimeSeriesView scope={scope} table={table} initial={linked} />);
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
        });
        const link = writeText.mock.calls[0][0] as string;
        const state = stateFromHash(link.slice(link.indexOf("#")))!;
        expect(state).toMatchObject({ table: "imu", values: ["ay"], group: "topic", band: false });
        expect(screen.getByTestId("timeseries-share-message").textContent).toMatch(/Link copied/);
    });

    test("when the clipboard is refused the link is shown to copy by hand", async () => {
        Object.assign(navigator, {
            clipboard: { writeText: jest.fn().mockRejectedValue(new Error("no")) },
        });
        render(<TimeSeriesView scope={scope} table={table} />);
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
        });
        expect((screen.getByLabelText("Link to this view") as HTMLInputElement).value).toContain(
            "ts="
        );
    });
});

describe("saved views", () => {
    const save = (name: string) => {
        fireEvent.change(screen.getByLabelText("Name of the view to save"), {
            target: { value: name },
        });
        fireEvent.click(screen.getByRole("button", { name: "Save view" }));
    };

    test("a saved view is in this browser, survives a reload and fills the controls", async () => {
        const first = render(<TimeSeriesView scope={scope} table={table} initial={linked} />);
        save("My IMU");
        expect(readSavedViews("u1")[0].name).toBe("My IMU");
        expect(readSavedViews("u1")[0].state.window).toBeUndefined();
        first.unmount();
        // A reload: a new view reads the store.
        render(<TimeSeriesView scope={scope} table={table} />);
        const picker = selects().find((s) =>
            s.findTrigger().getElement().textContent?.includes("Choose a view")
        )!;
        picker.openDropdown();
        picker.selectOption(1);
        expect(screen.getByTestId("timeseries-share-message").textContent).toMatch(
            /Loaded "My IMU"/
        );
        fireEvent.click(screen.getByRole("button", { name: "Plot" }));
        await flush();
        const request = mockStart.mock.calls[0][0];
        expect(request.select.filter((p: any) => p.kind === "aggregate")).toHaveLength(1);
        expect(
            request.select.some((p: any) => p.kind === "column" && p.ref.column === "topic")
        ).toBe(true);
    });

    test("saved views of another database are not offered", () => {
        const view = render(<TimeSeriesView scope={scope} table={table} initial={linked} />);
        save("mine");
        view.unmount();
        render(<TimeSeriesView scope={{ kind: "database", databaseId: "db2" }} table={table} />);
        expect(screen.queryByText("Saved views")).toBeNull();
    });

    test("Delete removes the loaded view from this browser", () => {
        const view = render(<TimeSeriesView scope={scope} table={table} initial={linked} />);
        save("gone");
        view.unmount();
        render(<TimeSeriesView scope={scope} table={table} />);
        const picker = selects().find((s) =>
            s.findTrigger().getElement().textContent?.includes("Choose a view")
        )!;
        picker.openDropdown();
        picker.selectOption(1);
        fireEvent.click(screen.getByRole("button", { name: 'Delete "gone"' }));
        expect(readSavedViews("u1")).toEqual([]);
    });

    test("a signed-out browser cannot save and says why", () => {
        mockRoutes.mockReturnValue({ loading: false, failed: false, can: () => true });
        render(<TimeSeriesView scope={scope} table={table} />);
        save("x");
        expect(screen.getByTestId("timeseries-share-message").textContent).toMatch(/signed in/);
    });
});

describe("overlay across assets", () => {
    test("one line per asset, named by the asset, with the ids asked for", async () => {
        const requestNames = jest.fn();
        const names = { "asset-1": { name: "Robot A" }, "asset-2": { name: "Robot B" } };
        const view = render(
            <TimeSeriesView
                scope={scope}
                table={table}
                assetNames={names}
                requestAssetNames={requestNames}
            />
        );
        fireEvent.click(screen.getByLabelText(/Overlay the .*: one line per/));
        fireEvent.click(screen.getByRole("button", { name: "Plot" }));
        await flush();
        const request = mockStart.mock.calls[0][0];
        expect(request.groupBy).toEqual([{ column: "asset_id" }]);
        succeed(view, { assetNames: names, requestAssetNames: requestNames });
        await flush();
        expect(requestNames).toHaveBeenCalledWith(["asset-1", "asset-2"]);
        expect(screen.getByRole("button", { name: "Robot A" })).toBeTruthy();
        expect(screen.getByRole("button", { name: "Robot B" })).toBeTruthy();
    });

    test("an asset without a name shows its id; two with one name stay apart", async () => {
        const names = { "asset-1": { name: "Same" }, "asset-2": { name: "Same" } };
        const view = render(<TimeSeriesView scope={scope} table={table} assetNames={names} />);
        fireEvent.click(screen.getByLabelText(/Overlay the .*: one line per/));
        fireEvent.click(screen.getByRole("button", { name: "Plot" }));
        await flush();
        succeed(view, { assetNames: names });
        await flush();
        expect(screen.getByRole("button", { name: "Same (asset-1)" })).toBeTruthy();
        expect(screen.getByRole("button", { name: "Same (asset-2)" })).toBeTruthy();
    });

    test("an asset scope has no overlay switch", () => {
        render(
            <TimeSeriesView
                scope={{ kind: "asset", databaseId: "db1", assetId: "a1", catalogStatus: "ready" }}
                table={table}
            />
        );
        expect(screen.queryByLabelText(/Overlay the/)).toBeNull();
    });
});
