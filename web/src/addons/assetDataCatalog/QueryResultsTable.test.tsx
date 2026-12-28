/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import {
    BucketDisconnectedContext,
    BUCKET_DISCONNECTED_REASON,
} from "../../context/BucketDisconnectedContext";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import * as api from "./api/assetDataCatalogAPIService";
import { DATA_CATALOG_API_ROUTES } from "./constants";
import { toCsv } from "./csvExport";
import QueryResultsTable from "./QueryResultsTable";

jest.mock("./api/assetDataCatalogAPIService", () => ({
    getDataCatalogQueryResults: jest.fn(),
}));
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: jest.fn(),
}));
jest.mock("./OpenFilesPanel", () => ({
    __esModule: true,
    default: () => <div data-testid="open-files-panel" />,
}));

jest.mock("../../visualizerPlugin/viewers/TimeseriesChartViewerPlugin/TimeseriesChart", () => ({
    __esModule: true,
    default: ({ columns, rows }: { columns: { name: string }[]; rows: unknown[][] }) => (
        <div data-testid="timeseries-chart">
            {columns.map((c) => c.name).join(",")}:{rows.length}
        </div>
    ),
}));

const mockResults = api.getDataCatalogQueryResults as jest.Mock;
const mockRoutes = useAllowedRoutes as jest.Mock;
const Q = "Asset is quarantined and cannot be queried";

const allow = (denied?: string, extra: Record<string, unknown> = {}) =>
    mockRoutes.mockReturnValue({
        loading: false,
        failed: false,
        can: (_method: string, path: string) => path !== denied,
        ...extra,
    });
const page = (over: Record<string, unknown> = {}) => [
    true,
    {
        columns: [
            { name: "ts", type: "bigint" },
            { name: "label", type: "string" },
        ],
        rows: [["1730000000123456789", "1730000000123456789"]],
        NextToken: null,
        truncated: false,
        warnings: [],
        ...over,
    },
];
const request = { table: "t", mode: "rows" as const };
const scope = { databaseId: "db1", assetId: "a1" };
const view = async (props: Record<string, unknown> = {}, mode = "rows") => {
    const result = render(
        <QueryResultsTable
            queryId="q1"
            mode={mode}
            request={request}
            scope={scope}
            {...(props as object)}
        />
    );
    await act(async () => {
        await Promise.resolve();
    });
    return result;
};

beforeEach(() => {
    jest.clearAllMocks();
    allow();
    mockResults.mockResolvedValue(page());
});

describe("QueryResultsTable", () => {
    test("Chart renders TimeseriesChart on the result columns", async () => {
        await view();
        expect(screen.queryByTestId("timeseries-chart")).toBeNull();
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Chart results" }));
        });
        expect(await screen.findByTestId("timeseries-chart")).toHaveTextContent("ts,label:1");
    });

    test("Chart results reads every page of a result with more than one, 1,000 rows at a time", async () => {
        mockResults.mockResolvedValueOnce(page({ NextToken: "t1" }));
        await view({ request: { table: "t", mode: "rows", limit: 5000 } });
        mockResults
            .mockResolvedValueOnce(
                page({
                    rows: [
                        ["1", "a"],
                        ["2", "b"],
                    ],
                    NextToken: "t2",
                })
            )
            .mockResolvedValueOnce(page({ rows: [["3", "c"]], NextToken: null }));
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Chart results" }));
        });
        await waitFor(() =>
            expect(screen.getByTestId("timeseries-chart")).toHaveTextContent("ts,label:3")
        );
        expect(mockResults).toHaveBeenCalledWith(
            "q1",
            { startingToken: undefined, pageSize: 1000 },
            expect.anything()
        );
        expect(mockResults).toHaveBeenCalledWith(
            "q1",
            { startingToken: "t2", pageSize: 1000 },
            expect.anything()
        );
        expect(screen.getByTestId("data-catalog-chart-caption")).toHaveTextContent(
            "Showing 3 rows of the query result."
        );
        expect(screen.getByTestId("data-catalog-chart-source")).toHaveTextContent(
            "Source: Data Catalog table t of this asset."
        );
    });

    test("the chart caption says when the result was cut at the limit", async () => {
        mockResults.mockResolvedValue(
            page({
                rows: [
                    ["1", "a"],
                    ["2", "b"],
                ],
            })
        );
        await view({ request: { table: "t", mode: "rows", limit: 2 } });
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Chart results" }));
        });
        expect(screen.getByTestId("data-catalog-chart-caption")).toHaveTextContent(
            "The result is cut at the limit (2 rows). Narrow the time range to see more."
        );
    });

    test("a failed chart read stops, says so and plots the rows read so far", async () => {
        mockResults.mockResolvedValueOnce(page({ NextToken: "t1" }));
        await view();
        mockResults
            .mockResolvedValueOnce(page({ rows: [["1", "a"]], NextToken: "t2" }))
            .mockResolvedValueOnce([false, { status: 403, message: "Forbidden", blocked: false }]);
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Chart results" }));
        });
        expect(await screen.findByText(/The read stopped \(Forbidden\)/)).toBeInTheDocument();
        expect(screen.getByTestId("timeseries-chart")).toHaveTextContent("ts,label:1");
        // No further page is asked for after the refusal.
        expect(mockResults).toHaveBeenCalledTimes(3);
    });

    test("Cancel stops the chart read", async () => {
        mockResults.mockResolvedValueOnce(page({ NextToken: "t1" }));
        await view();
        mockResults.mockImplementation(() => new Promise(() => undefined));
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Chart results" }));
        });
        expect(screen.getByTestId("data-catalog-chart-progress")).toBeInTheDocument();
        fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
        expect(await screen.findByText(/The read was stopped/)).toBeInTheDocument();
    });

    test("a throttled chart page waits and is asked for once more", async () => {
        mockResults.mockResolvedValueOnce(page({ NextToken: "t1" }));
        await view();
        mockResults
            .mockResolvedValueOnce([
                false,
                { status: 429, message: "Slow down", blocked: false, retryAfterSeconds: 0 },
            ])
            .mockResolvedValueOnce(page({ rows: [["1", "a"]], NextToken: null }));
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Chart results" }));
        });
        expect(await screen.findByTestId("timeseries-chart")).toHaveTextContent("ts,label:1");
        expect(mockResults).toHaveBeenCalledTimes(3);
    });

    test("a cancel before any row was read charts no rows, not the page on screen", async () => {
        mockResults.mockResolvedValueOnce(page({ NextToken: "t1" }));
        await view();
        mockResults.mockImplementation(() => new Promise(() => undefined));
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Chart results" }));
        });
        fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
        expect(await screen.findByTestId("timeseries-chart")).toHaveTextContent("ts,label:0");
        expect(screen.getByTestId("data-catalog-chart-caption")).toHaveTextContent(
            "Showing 0 rows"
        );
    });

    test("an integer above 2^53 and a nanosecond timestamp keep every digit in the grid", async () => {
        await view();
        expect(screen.getAllByText("1730000000123456789")).toHaveLength(2);
    });

    test("pages with NextToken; Previous shows page 1 without a call", async () => {
        mockResults.mockResolvedValueOnce(page({ NextToken: "t1" }));
        await view();
        mockResults.mockResolvedValueOnce(page({ rows: [["2", "second"]], NextToken: null }));
        fireEvent.click(screen.getByRole("button", { name: "Next page" }));
        await act(async () => {
            await Promise.resolve();
        });
        expect(mockResults).toHaveBeenLastCalledWith(
            "q1",
            { startingToken: "t1", pageSize: 200 },
            expect.anything()
        );
        expect(screen.getByText("second")).toBeTruthy();
        expect(mockResults).toHaveBeenCalledTimes(2);
        fireEvent.click(screen.getByRole("button", { name: "Previous page" }));
        await act(async () => {
            await Promise.resolve();
        });
        expect(mockResults).toHaveBeenCalledTimes(2);
        expect(screen.getAllByText("1730000000123456789")).toHaveLength(2);
    });

    test("shows warnings, truncated and data scanned", async () => {
        mockResults.mockResolvedValue(
            page({
                warnings: [
                    "excluded:quarantined",
                    "truncated:assets",
                    "ignoredField:foo",
                    "custom:x",
                ],
                truncated: true,
            })
        );
        await view({ dataScannedInBytes: 2048 });
        expect(screen.getByText("Assets in quarantine were left out of the results.")).toBeTruthy();
        expect(screen.getByText(/only some of the assets/i)).toBeTruthy();
        expect(screen.getByText('The request field "foo" was ignored.')).toBeTruthy();
        expect(screen.getByText("custom:x")).toBeTruthy();
        expect(screen.getByText(/cut at the limit/)).toBeTruthy();
        expect(screen.getByText("Data scanned: 2.0 KB")).toBeTruthy();
    });

    test.each([[[]], [["excluded:quarantined"]]])(
        "shows each start warning once (page warnings %j)",
        async (pageWarnings) => {
            mockResults.mockResolvedValue(page({ warnings: pageWarnings }));
            await view({ startWarnings: ["excluded:quarantined"] });
            expect(
                screen.getAllByText("Assets in quarantine were left out of the results.")
            ).toHaveLength(1);
        }
    );

    test("an A8 page refused for a quarantined asset shows the API's refusal and no CSV", async () => {
        mockResults.mockResolvedValue([false, { status: 400, message: Q, blocked: false }]);
        await view();
        expect(screen.getByText(Q)).toBeTruthy();
        expect(
            screen.getByRole("button", { name: "Download page as CSV" }).hasAttribute("disabled")
        ).toBe(true);
    });

    test("a WAF block shows the block message with its request id", async () => {
        const message = "Request blocked by the deployment's AWS WAF web ACL (request ID r-1)";
        mockResults.mockResolvedValue([
            false,
            { status: 403, blocked: true, requestId: "r-1", message },
        ]);
        await view();
        expect(screen.getByText(message)).toBeTruthy();
    });

    test("Download page as CSV writes toCsv of the current page", async () => {
        const created: Blob[] = [];
        (URL as any).createObjectURL = jest.fn((blob: Blob) => {
            created.push(blob);
            return "blob:x";
        });
        (URL as any).revokeObjectURL = jest.fn();
        const click = jest
            .spyOn(HTMLAnchorElement.prototype, "click")
            .mockImplementation(() => undefined);
        await view();
        fireEvent.click(screen.getByRole("button", { name: "Download page as CSV" }));
        expect(created).toHaveLength(1);
        expect(created[0].type).toBe("text/csv;charset=utf-8");
        const text = await new Promise<string>((resolve) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result));
            reader.readAsText(created[0]);
        });
        const bytes = await new Promise<Uint8Array>((resolve) => {
            const reader = new FileReader();
            reader.onload = () => resolve(new Uint8Array(reader.result as ArrayBuffer));
            reader.readAsArrayBuffer(created[0]);
        });
        expect(Array.from(bytes.slice(0, 3))).toEqual([0xef, 0xbb, 0xbf]);
        // readAsText drops the byte-order mark
        expect(text).toBe(
            toCsv(
                [
                    { name: "ts", type: "bigint" },
                    { name: "label", type: "string" },
                ],
                [["1730000000123456789", "1730000000123456789"]]
            ).slice(1)
        );
        click.mockRestore();
    });

    test("a failed page offers Retry, and Retry reads the page again", async () => {
        mockResults.mockResolvedValueOnce([
            false,
            { status: 503, message: "Service unavailable", blocked: false },
        ]);
        await view();
        expect(screen.getByText("Service unavailable")).toBeTruthy();
        fireEvent.click(screen.getByRole("button", { name: "Retry" }));
        await act(async () => {
            await Promise.resolve();
        });
        expect(mockResults).toHaveBeenCalledTimes(2);
        expect(screen.getAllByText("1730000000123456789")).toHaveLength(2);
        expect(screen.queryByText("Service unavailable")).toBeNull();
    });

    test("Chart is unavailable while the page failed and works after Retry", async () => {
        mockResults.mockResolvedValueOnce([
            false,
            { status: 503, message: "Service unavailable", blocked: false },
        ]);
        await view();
        expect(screen.getByRole("button", { name: "Chart results" })).toBeDisabled();
        fireEvent.click(screen.getByRole("button", { name: "Retry" }));
        await act(async () => {
            await Promise.resolve();
        });
        expect(screen.getByRole("button", { name: "Chart results" })).not.toBeDisabled();
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Chart results" }));
        });
        expect(await screen.findByTestId("timeseries-chart")).toBeInTheDocument();
    });

    test("offers no column sorting", async () => {
        await view();
        expect(document.querySelectorAll("th [role='button'], th[aria-sort]")).toHaveLength(0);
    });

    test("Open files appears only in files mode", async () => {
        await view({}, "rows");
        expect(screen.queryByRole("button", { name: "Open files" })).toBeNull();
    });

    test("Open files in files mode opens the panel", async () => {
        await view({}, "files");
        fireEvent.click(screen.getByRole("button", { name: "Open files" }));
        expect(await screen.findByTestId("open-files-panel")).toBeTruthy();
    });

    test("Open files is greyed without the resolve route and while permissions load", async () => {
        allow(DATA_CATALOG_API_ROUTES.queryResolve);
        const { unmount } = await view({}, "files");
        expect(
            screen.getByRole("button", { name: "Open files" }).getAttribute("aria-disabled")
        ).toBe("true");
        unmount();
        allow(undefined, { loading: true });
        await view({}, "files");
        expect(
            screen.getByRole("button", { name: "Open files" }).getAttribute("aria-disabled")
        ).toBe("true");
    });

    test("an asset-scope query on a disconnected bucket shows the reason in place of Open files", async () => {
        const { unmount } = render(
            <BucketDisconnectedContext.Provider value={true}>
                <QueryResultsTable queryId="q1" mode="files" request={request} scope={scope} />
            </BucketDisconnectedContext.Provider>
        );
        await act(async () => {
            await Promise.resolve();
        });
        expect(screen.getByText(BUCKET_DISCONNECTED_REASON)).toBeTruthy();
        expect(screen.queryByRole("button", { name: "Open files" })).toBeNull();
        unmount();
        render(
            <BucketDisconnectedContext.Provider value={true}>
                <QueryResultsTable
                    queryId="q1"
                    mode="files"
                    request={request}
                    scope={{ databaseId: "db1" }}
                />
            </BucketDisconnectedContext.Provider>
        );
        await act(async () => {
            await Promise.resolve();
        });
        expect(screen.getByRole("button", { name: "Open files" })).toBeTruthy();
    });
});

describe("asset name column of a database query", () => {
    const rowsPage = () =>
        page({
            columns: [
                { name: "asset_id", type: "string" },
                { name: "file_name", type: "string" },
            ],
            rows: [
                ["a1", "x.csv"],
                ["a2", "y.csv"],
            ],
        });

    it("shows a linked name beside asset_id, the id when no name is known, and asks for the ids", async () => {
        allow();
        mockResults.mockResolvedValue(rowsPage());
        const requestNames = jest.fn();
        await view(
            {
                scope: { databaseId: "db1" },
                assetNames: { a1: { name: "Robot arm" } },
                requestAssetNames: requestNames,
            },
            "rows"
        );
        expect(screen.getByRole("columnheader", { name: /asset name/i })).toBeTruthy();
        expect(screen.getByRole("link", { name: "Robot arm" }).getAttribute("href")).toBe(
            "#/databases/db1/assets/a1?tab=assetDataCatalog"
        );
        expect(screen.getByRole("link", { name: "a2" })).toBeTruthy();
        expect(requestNames).toHaveBeenCalledWith(["a1", "a2"]);
    });

    it("adds no name column for an asset query", async () => {
        allow();
        mockResults.mockResolvedValue(rowsPage());
        await view({}, "rows");
        expect(screen.queryByRole("columnheader", { name: /asset name/i })).toBeNull();
    });
});

describe("logical-table coverage of a database query", () => {
    const coveragePage = () =>
        page({
            columns: [
                { name: "asset_id", type: "string" },
                { name: "v", type: "bigint" },
            ],
            rows: [["a1", 1]],
        });

    it("says N of M assets and what was left out, as counts", async () => {
        allow();
        mockResults.mockResolvedValue(coveragePage());
        await view(
            {
                scope: { databaseId: "db1" },
                assetsIncluded: 2,
                assetsHolding: 3,
                assetsExcluded: { schemaMismatch: 1, noSuchTable: 0, outOfTimeRange: 0 },
            },
            "rows"
        );
        expect(screen.getByTestId("data-catalog-asset-coverage").textContent).toBe(
            "2 of 3 assets queried."
        );
        expect(screen.getByText(/1 asset left out because a column type differs/)).toBeTruthy();
    });

    it("shows nothing for an asset query or a response without counts", async () => {
        allow();
        mockResults.mockResolvedValue(coveragePage());
        await view({ assetsIncluded: 2, assetsHolding: 3 }, "rows");
        expect(screen.queryByTestId("data-catalog-asset-coverage")).toBeNull();
    });
});
