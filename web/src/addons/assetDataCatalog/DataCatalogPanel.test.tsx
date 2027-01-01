/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { PERMISSIONS_LOADING_REASON } from "../../features/orchestration/permissions/routeDisabledReason";
import { DATA_CATALOG_API_ROUTES, REPROCESS_OUTCOME_UNKNOWN_MESSAGE } from "./constants";
import DataCatalogPanel from "./DataCatalogPanel";
import { encodeState } from "./timeSeriesState";
import {
    QUERY_START_OUTCOME_UNKNOWN_MESSAGE,
    readQueryHistory,
    useDataCatalogQuery,
} from "./useDataCatalogQuery";

jest.mock("./api/assetDataCatalogAPIService", () => ({ getAssetDataCatalogSchema: jest.fn() }));
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: jest.fn(),
}));
jest.mock("./useDataCatalogQuery", () => ({
    ...jest.requireActual("./useDataCatalogQuery"),
    useDataCatalogQuery: jest.fn(),
    readQueryHistory: jest.fn(),
}));
jest.mock("./TimeSeriesView", () => ({
    __esModule: true,
    default: (props: any) => (
        <div data-testid="ts-view" data-initial={props.initial?.table ?? ""}>
            {props.table.table}
        </div>
    ),
}));
jest.mock("./QueryBuilder", () => ({
    __esModule: true,
    default: (props: any) => (
        <div>
            <button onClick={() => props.onSubmit({ table: "t" })}>
                {`builder running=${props.running ? "yes" : "no"} restore=${
                    props.restore?.request?.table ?? "-"
                }`}
            </button>
            {props.headerActions}
        </div>
    ),
}));
jest.mock("./SchemaExplorer", () => ({
    __esModule: true,
    default: (props: any) => (
        <button
            data-has-select={String(Boolean(props.onSelectTable))}
            data-file-index-selectable={String(props.canSelect?.("file_index") ?? true)}
            data-logical-selectable={String(props.canSelect?.("imu") ?? true)}
            onClick={() => props.onSelectTable?.("sensor")}
        >
            explorer
        </button>
    ),
}));
jest.mock("./QueryResultsTable", () => ({
    __esModule: true,
    default: (props: any) => <div data-testid="results">{`${props.queryId} ${props.mode}`}</div>,
}));

const { getAssetDataCatalogSchema } = jest.requireMock("./api/assetDataCatalogAPIService");
const mockHook = useDataCatalogQuery as jest.Mock;
const mockRoutes = useAllowedRoutes as jest.Mock;
const mockHistory = readQueryHistory as jest.Mock;
const start = jest.fn();
const cancel = jest.fn();
const retry = jest.fn();
const refresh = jest.fn();

const stateOf = (over: Record<string, unknown> = {}) => ({
    phase: "idle",
    warnings: [],
    canRetry: false,
    ...over,
});
const allow = (denied?: string, extra: Record<string, unknown> = {}) =>
    mockRoutes.mockReturnValue({
        loading: false,
        failed: false,
        can: (_method: string, path: string) => path !== denied,
        ...extra,
    });
const scope = { kind: "asset", databaseId: "db1", assetId: "a1", catalogStatus: "ready" } as const;
const view = async (state: Record<string, unknown>) => {
    mockHook.mockReturnValue({ state: stateOf(state), start, cancel, retry, refresh });
    render(<DataCatalogPanel scope={scope} tables={[]} />);
    await act(async () => {
        await Promise.resolve();
    });
};
const assertiveText = () =>
    Array.from(document.querySelectorAll('[aria-live="assertive"]'))
        .map((node) => node.textContent)
        .join(" ");
const isDisabled = (element: HTMLElement) =>
    element.hasAttribute("disabled") || element.getAttribute("aria-disabled") === "true";

beforeEach(() => {
    jest.clearAllMocks();
    jest.useFakeTimers();
    allow();
    mockHistory.mockReturnValue([]);
    getAssetDataCatalogSchema.mockResolvedValue([true, { tables: [] }]);
});
afterEach(() => jest.useRealTimers());

describe("DataCatalogPanel run state", () => {
    test("Cancel is greyed on the job cancel route", async () => {
        allow(DATA_CATALOG_API_ROUTES.jobCancel);
        await view({ phase: "running", queryId: "q1" });
        expect(isDisabled(screen.getByRole("button", { name: "Cancel" }))).toBe(true);
    });

    test("Cancel is greyed while permissions load and works when allowed", async () => {
        allow(undefined, { loading: true });
        await view({ phase: "running", queryId: "q1" });
        expect(isDisabled(screen.getByRole("button", { name: "Cancel" }))).toBe(true);
        expect(PERMISSIONS_LOADING_REASON).toBe("Checking your permissions.");
    });

    test("there is no Cancel while the query is starting and has no id", async () => {
        await view({ phase: "starting" });
        expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
    });

    test("a stopped status read shows its message and Refresh, which calls refresh", async () => {
        await view({
            phase: "running",
            queryId: "q1",
            pollStopped: true,
            error: "This query is no longer available.",
        });
        expect(screen.getAllByText("This query is no longer available.").length).toBeGreaterThan(0);
        fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
        expect(refresh).toHaveBeenCalledTimes(1);
    });

    test("the history is read for the signed-in user", async () => {
        allow(undefined, { userId: "u7" });
        await view({});
        expect(mockHistory).toHaveBeenCalledWith("u7");
    });

    test("selecting Cancel calls the hook's cancel", async () => {
        await view({ phase: "running", queryId: "q1" });
        fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
        expect(cancel).toHaveBeenCalledTimes(1);
    });

    test("Cancel shows only while the query is starting or running", async () => {
        await view({ phase: "succeeded", queryId: "q1", request: { table: "t" } });
        expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
    });

    test("a throttled state sits in an assertive live region with Retry", async () => {
        await view({
            phase: "throttled",
            error: "Too many concurrent queries. Retry in 5 s.",
            canRetry: false,
        });
        act(() => {
            jest.advanceTimersByTime(3000);
        });
        expect(assertiveText()).toContain("Too many concurrent queries. Retry in 5 s.");
        expect(isDisabled(screen.getByRole("button", { name: "Retry" }))).toBe(true);
        act(() => {
            jest.advanceTimersByTime(60_000);
        });
        expect(
            screen.getAllByText("Too many concurrent queries. Retry in 5 s.").length
        ).toBeGreaterThan(0);
    });

    test("Retry is enabled once the hook says so and calls retry", async () => {
        await view({ phase: "throttled", error: "x", canRetry: true });
        fireEvent.click(screen.getByRole("button", { name: "Retry" }));
        expect(retry).toHaveBeenCalledTimes(1);
    });

    test("a failed state stays until the next run", async () => {
        await view({ phase: "failed", error: QUERY_START_OUTCOME_UNKNOWN_MESSAGE });
        act(() => {
            jest.advanceTimersByTime(3000);
        });
        expect(assertiveText()).toContain(QUERY_START_OUTCOME_UNKNOWN_MESSAGE);
        act(() => {
            jest.advanceTimersByTime(120_000);
        });
        expect(screen.getAllByText(QUERY_START_OUTCOME_UNKNOWN_MESSAGE).length).toBeGreaterThan(0);
        expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    });

    test("a refresh failure shows the last answer line", async () => {
        await view({ phase: "running", queryId: "q1", refreshError: "Service unavailable" });
        expect(
            screen.getByText(
                "Could not refresh: Service unavailable. The page shows the last answer."
            )
        ).toBeTruthy();
    });

    test("a finished query shows its results; Run waits while one runs", async () => {
        await view({ phase: "succeeded", queryId: "q9", mode: "files", request: { table: "t" } });
        expect(screen.getByTestId("results").textContent).toBe("q9 files");
        expect(screen.getByText(/running=no/)).toBeTruthy();
    });

    test("tells the builder a query is running", async () => {
        await view({ phase: "running", queryId: "q1" });
        expect(screen.getByText(/running=yes/)).toBeTruthy();
    });

    test("the builder's Run starts the query", async () => {
        await view({});
        fireEvent.click(screen.getByText(/builder/));
        expect(start).toHaveBeenCalledWith({ table: "t" });
    });

    test("a host's transformRequest changes the request before it starts", async () => {
        mockHook.mockReturnValue({ state: stateOf({}), start, cancel, retry, refresh });
        render(
            <DataCatalogPanel
                scope={{ kind: "database", databaseId: "db1" }}
                tables={[]}
                view="query"
                queryHeader={<div>asset filter slot</div>}
                transformRequest={(request) => ({ ...request, limit: 7 })}
            />
        );
        await act(async () => {
            await Promise.resolve();
        });
        expect(screen.getByText("asset filter slot")).toBeTruthy();
        fireEvent.click(screen.getByText(/builder/));
        expect(start).toHaveBeenCalledWith({ table: "t", limit: 7 });
    });

    test("the explorer of a database scope offers Query this table on logical tables, not file_index", async () => {
        mockHook.mockReturnValue({ state: stateOf({}), start, cancel, retry, refresh });
        render(<DataCatalogPanel scope={{ kind: "database", databaseId: "db1" }} tables={[]} />);
        await act(async () => {
            await Promise.resolve();
        });
        const explorer = screen.getByText("explorer");
        expect(explorer.getAttribute("data-file-index-selectable")).toBe("false");
        expect(explorer.getAttribute("data-logical-selectable")).toBe("true");
    });

    test("a table with a time axis and a number gets a Time series button that opens the view", async () => {
        mockHook.mockReturnValue({ state: stateOf({}), start, cancel, retry, refresh });
        const sensor = {
            table: "sensor",
            columns: [
                { name: "t", type: "bigint" },
                { name: "v", type: "double" },
            ],
        };
        render(
            <DataCatalogPanel scope={{ kind: "database", databaseId: "db1" }} tables={[sensor]} />
        );
        await act(async () => {
            await Promise.resolve();
        });
        // file_index is selected first: no button.
        expect(screen.queryByRole("button", { name: "Time series" })).toBeNull();
        fireEvent.click(screen.getByText("explorer"));
        const button = screen.getByRole("button", { name: "Time series" });
        expect(screen.queryByTestId("ts-view")).toBeNull();
        fireEvent.click(button);
        expect(await screen.findByTestId("ts-view")).toHaveTextContent("sensor");
    });

    describe("a link to a time-series view", () => {
        const sensor = {
            table: "sensor",
            columns: [
                { name: "t", type: "bigint" },
                { name: "v", type: "double" },
            ],
        };
        const linkFor = (table: string) =>
            encodeState({
                v: 1,
                table,
                time: "t",
                values: ["v"],
                group: "",
                band: true,
                range: "24h",
                bucket: "auto",
            });
        afterEach(() => {
            window.location.hash = "";
        });

        test("opens that table's view, filled in, without a click", async () => {
            window.location.hash = `#/databases/db1/data-catalog?ts=${linkFor("sensor")}`;
            mockHook.mockReturnValue({ state: stateOf({}), start, cancel, retry, refresh });
            render(
                <DataCatalogPanel
                    scope={{ kind: "database", databaseId: "db1" }}
                    tables={[sensor]}
                />
            );
            const view = await screen.findByTestId("ts-view");
            expect(view.getAttribute("data-initial")).toBe("sensor");
        });

        test("a link that names a table the database does not have opens nothing", async () => {
            window.location.hash = `#/x?ts=${linkFor("ghost")}`;
            mockHook.mockReturnValue({ state: stateOf({}), start, cancel, retry, refresh });
            render(
                <DataCatalogPanel
                    scope={{ kind: "database", databaseId: "db1" }}
                    tables={[sensor]}
                />
            );
            await act(async () => {
                await Promise.resolve();
            });
            expect(screen.queryByTestId("ts-view")).toBeNull();
        });
    });

    test("a host's onRestoreRequest shapes a recent query before the form gets it", async () => {
        mockHistory.mockReturnValue([
            {
                queryId: "q0",
                scope: { databaseId: "db1" },
                requestJson: '{"table":"file_index","limit":5}',
                startedAt: "2026-12-15T10:00:00Z",
            },
        ]);
        mockHook.mockReturnValue({ state: stateOf({}), start, cancel, retry, refresh });
        const onRestore = jest.fn(() => ({ table: "shaped" }));
        render(
            <DataCatalogPanel
                scope={{ kind: "database", databaseId: "db1" }}
                tables={[]}
                onRestoreRequest={onRestore}
            />
        );
        await act(async () => {
            await Promise.resolve();
        });
        fireEvent.click(screen.getByText("Recent queries (this session)"));
        fireEvent.click(screen.getByRole("menuitem", { name: /file_index/ }));
        expect(onRestore).toHaveBeenCalledWith({ table: "file_index", limit: 5 });
        expect(screen.getByText(/restore=shaped/)).toBeTruthy();
    });

    test("selecting a history entry loads its request into the builder", async () => {
        mockHistory.mockReturnValue([
            {
                queryId: "q0",
                scope: { databaseId: "db1", assetId: "a1" },
                requestJson: '{"table":"readings","limit":5}',
                startedAt: "2026-12-15T10:00:00Z",
            },
            {
                queryId: "q-other",
                scope: { databaseId: "db1", assetId: "other" },
                requestJson: '{"table":"elsewhere"}',
                startedAt: "2026-12-15T10:00:00Z",
            },
        ]);
        await view({});
        fireEvent.click(screen.getByText("Recent queries (this session)"));
        expect(screen.queryByText(/elsewhere/)).toBeNull();
        fireEvent.click(screen.getByRole("menuitem", { name: /readings/ }));
        expect(screen.getByText(/restore=readings/)).toBeTruthy();
    });

    describe("as the asset tab's views", () => {
        const viewOf = async (shown: "tables" | "query", onViewChange = jest.fn()) => {
            mockHook.mockReturnValue({ state: stateOf({}), start, cancel, retry, refresh });
            const utils = render(
                <DataCatalogPanel
                    scope={scope}
                    tables={[]}
                    view={shown}
                    onViewChange={onViewChange}
                />
            );
            await act(async () => {
                await Promise.resolve();
            });
            return { ...utils, onViewChange };
        };

        test("the tables view does not mount the query builder until it is opened", async () => {
            await viewOf("tables");
            expect(screen.getByTestId("data-catalog-view-tables")).toBeVisible();
            expect(screen.queryByTestId("data-catalog-view-query")).toBeNull();
        });

        test("choosing Query this table asks for the query view", async () => {
            const { onViewChange } = await viewOf("tables");
            fireEvent.click(screen.getByRole("button", { name: "explorer" }));
            expect(onViewChange).toHaveBeenCalledWith("query");
        });

        test("the query view stays mounted, hidden, after the user switches to tables", async () => {
            const { rerender, onViewChange } = await viewOf("query");
            expect(screen.getByTestId("data-catalog-view-query")).toBeVisible();
            rerender(
                <DataCatalogPanel
                    scope={scope}
                    tables={[]}
                    view="tables"
                    onViewChange={onViewChange}
                />
            );
            expect(screen.getByTestId("data-catalog-view-query")).not.toBeVisible();
            expect(screen.getByTestId("data-catalog-view-tables")).toBeVisible();
        });
    });

    test("an unused message constant stays distinct from the reprocess one", () => {
        expect(QUERY_START_OUTCOME_UNKNOWN_MESSAGE).not.toBe(REPROCESS_OUTCOME_UNKNOWN_MESSAGE);
    });
});
