/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import { BucketDisconnectedContext } from "../../context/BucketDisconnectedContext";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { PERMISSIONS_FAILED_REASON } from "../../features/orchestration/permissions/routeDisabledReason";
import { appCache } from "../../services/appCache";
import { useWebRouteAllowed } from "../../hooks/useWebRouteAllowed";
import { NETWORK_FAILURE_MESSAGE } from "../../services/networkFailure";
import {
    getAssetDataCatalogStatus,
    reprocessAssetDataCatalog,
} from "./api/assetDataCatalogAPIService";
import {
    DATABASE_DATA_CATALOG_WEB_ROUTE,
    DATA_CATALOG_API_ROUTES,
    NOT_SET_TEXT,
    REPROCESS_OUTCOME_UNKNOWN_MESSAGE,
    SETTING_UP_TEXT,
} from "./constants";
import { clearDataCatalogStatusCache, setCachedAssetStatus } from "./dataCatalogStatusCache";
import DataCatalogTab from "./DataCatalogTab";

jest.mock("./api/assetDataCatalogAPIService", () => ({
    getAssetDataCatalogStatus: jest.fn(),
    reprocessAssetDataCatalog: jest.fn(),
    getAssetDataCatalogSchema: jest.fn(async () => [
        true,
        { databaseId: "db1", assetId: "a1", schemaHash: null, tables: [] },
    ]),
}));
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: jest.fn(),
}));
jest.mock("./TopicHealthPanel", () => ({
    __esModule: true,
    default: () => <div data-testid="topic-health-panel" />,
}));
jest.mock("./Ros2JobsPanel", () => ({
    __esModule: true,
    default: (props: { isActive: boolean }) => (
        <div data-testid="ros2-jobs-panel" data-active={String(props.isActive)} />
    ),
}));
jest.mock("./playback/PlaybackHost", () => ({
    __esModule: true,
    default: (props: { isActive: boolean }) => (
        <div data-testid="playback-host-stub" data-active={String(props.isActive)} />
    ),
}));
jest.mock("../../hooks/useWebRouteAllowed", () => ({ useWebRouteAllowed: jest.fn() }));
const mockNotify = jest.fn();
jest.mock("../../features/orchestration/components/ToastProvider", () => ({
    useToast: () => ({ notify: mockNotify }),
}));

const mockStatus = getAssetDataCatalogStatus as jest.Mock;
const mockReprocess = reprocessAssetDataCatalog as jest.Mock;
const mockRoutes = useAllowedRoutes as jest.Mock;
const mockWebRoute = useWebRouteAllowed as jest.Mock;

const status = (over: Record<string, unknown> = {}) => ({
    databaseId: "db1",
    assetId: "a1",
    capabilityEnabled: true,
    catalogStatus: "ready",
    generation: 3,
    schemaSource: "inferred",
    lastCatalogExecutionId: "e-1#",
    lastCatalogCompletedAt: "2026-12-01T10:00:00Z",
    tables: [
        { table: "file_index", source: "extract" },
        { table: "readings", source: "csv" },
    ],
    failureReason: null,
    ...over,
});

/** Opens the Overview view, where the status fields and Reprocess are, when it is not showing. */
const openOverview = () => {
    const overview = screen.queryAllByText("Overview")[0];
    if (overview) fireEvent.click(overview);
};

/** Renders the tab and opens Overview (a ready catalog with data tables opens on Query). */
const renderTab = (disconnected = false) => {
    const result = renderTabOnDefaultView(disconnected);
    openOverview();
    return result;
};

const renderTabOnDefaultView = (disconnected = false) =>
    render(
        <BucketDisconnectedContext.Provider value={disconnected}>
            <DataCatalogTab databaseId="db1" assetId="a1" assetName="asset" isActive={true} />
        </BucketDisconnectedContext.Provider>
    );

const seed = (over: Record<string, unknown> = {}) => {
    setCachedAssetStatus("db1", "a1", status(over) as any);
};

beforeEach(() => {
    jest.useFakeTimers();
    jest.clearAllMocks();
    jest.spyOn(console, "log").mockImplementation(() => undefined);
    clearDataCatalogStatusCache();
    mockRoutes.mockReturnValue({ loading: false, failed: false, can: () => true });
    mockWebRoute.mockReturnValue(true);
    mockStatus.mockResolvedValue([true, status()]);
});
afterEach(() => jest.useRealTimers());

const flush = async () => {
    await act(async () => {
        await Promise.resolve();
    });
};

describe("status header", () => {
    test("reads the cached body without a second call", () => {
        seed();
        renderTab();
        expect(mockStatus).not.toHaveBeenCalled();
        expect(screen.getByText("Ready")).toBeTruthy();
    });

    test("shows the header fields and the execution link", () => {
        seed();
        renderTab();
        expect(screen.getByText("3")).toBeTruthy();
        expect(screen.getByText("Inferred from the files")).toBeTruthy();
        expect(screen.queryByText("inferred")).toBeNull();
        expect(screen.getByRole("link", { name: "Last catalog run" }).getAttribute("href")).toBe(
            `#/executions/${encodeURIComponent("e-1#")}`
        );
    });

    test("reads A1 once when nothing is cached", async () => {
        renderTab();
        await flush();
        expect(mockStatus).toHaveBeenCalledTimes(1);
        expect(screen.getByText("Ready")).toBeTruthy();
    });

    test("a first read that fails shows the error state with Refresh", async () => {
        mockStatus.mockResolvedValue([false, { status: 500, message: "Boom", blocked: false }]);
        renderTab();
        await flush();
        expect(screen.getByText("Boom")).toBeTruthy();
        expect(screen.getByRole("button", { name: "Refresh" })).toBeTruthy();
    });

    test("failureReason shows in plain words", () => {
        seed({ catalogStatus: "failed", failureReason: "DataCatalogSchemaIncompatible" });
        renderTab();
        expect(
            screen.getByText(
                "Every table in this run was taken out of the catalog because the asset's data does not match the declared schema. Fix the data or .vams-catalog/schema.json, then reprocess."
            )
        ).toBeTruthy();
    });

    test("the failure detail shows as text: the count of objects, no name", () => {
        const detail =
            "3 objects in the asset's .vams-catalog/ folder are not catalog files. Remove them; the next run or a reprocess recovers the asset.";
        seed({
            catalogStatus: "failed",
            failureReason: "DataCatalogFolderConflict",
            failureDetail: detail,
        });
        const { container } = renderTab();
        const shown = screen.getByTestId("data-catalog-failure-detail");
        expect(shown.textContent).toBe(detail);
        expect(container.querySelector("img")).toBeNull();
    });

    test("an unknown failure code gets the generic text", () => {
        seed({ catalogStatus: "failed", failureReason: "Whatever" });
        renderTab();
        expect(screen.getByText("The last catalog build failed.")).toBeTruthy();
    });

    test.each([
        ["notEnabled", "Not enabled"],
        ["deregistered", "Removed"],
    ])("a %s asset shows its status and no panel", (catalogStatus, text) => {
        // The API reports no capability: the asset is really not set (or no longer set).
        seed({ catalogStatus, capabilityEnabled: false });
        renderTab();
        expect(screen.getByText(text)).toBeTruthy();
        expect(screen.queryByText("file_index")).toBeNull();
    });
});

describe("empty state", () => {
    test.each([
        ["only file_index", [{ table: "file_index", source: "extract" }]],
        ["no tables", []],
    ])("ready with %s is an empty state, not an error", async (_n, tables) => {
        seed({ tables });
        renderTab();
        expect(screen.getByText("No data tables")).toBeTruthy();
        expect(
            screen.getByText(
                "This asset has no file that Asset Data Catalog reads as a table. The file_index table lists its files and can be queried."
            )
        ).toBeTruthy();
        fireEvent.click(screen.getAllByText("Tables")[0]);
        expect((await screen.findAllByText("file_index")).length).toBeGreaterThan(0);
        expect(document.querySelector('[class*="awsui_type-error"]')).toBeNull();
        expect(screen.queryByText(/directly at the root/)).toBeNull();
    });

    test("names root data files and the fix when the status reports noTableReason", async () => {
        seed({
            tables: [{ table: "file_index", source: "extract" }],
            noTableReason: "dataFilesAtAssetRoot",
            rootDataFileCount: 2,
        });
        renderTab();
        expect(
            screen.getByText(
                "2 data files sit directly at the root of this asset, and a file at the root never forms a table. Put the data files in a sub-folder of the asset, then reprocess."
            )
        ).toBeTruthy();
        fireEvent.click(screen.getAllByText("Tables")[0]);
        expect((await screen.findAllByText("file_index")).length).toBeGreaterThan(0);
    });

    test("a single root file reads in the singular", () => {
        seed({
            tables: [{ table: "file_index", source: "extract" }],
            noTableReason: "dataFilesAtAssetRoot",
            rootDataFileCount: 1,
        });
        renderTab();
        expect(screen.getByText(/^1 data file sits directly at the root/)).toBeTruthy();
    });

    test("says the last build skipped the folder data files when the status reports dataFilesSkipped", () => {
        seed({
            tables: [{ table: "file_index", source: "extract" }],
            noTableReason: "dataFilesSkipped",
            folderDataFileCount: 3,
        });
        renderTab();
        expect(
            screen.getByText(
                /^3 data files in the folders of this asset were skipped by the last catalog build/
            )
        ).toBeTruthy();
        expect(screen.queryByText(/directly at the root/)).toBeNull();
    });

    test("says the asset has no live file when the status reports noLiveFiles", () => {
        seed({
            tables: [{ table: "file_index", source: "extract" }],
            noTableReason: "noLiveFiles",
        });
        renderTab();
        expect(screen.getByText(/has no live file outside its catalog folder/)).toBeTruthy();
    });
});

describe("links and controls", () => {
    test("controls are named by their visible text", () => {
        seed();
        renderTab();
        expect(screen.getByRole("button", { name: "Reprocess" })).toBeTruthy();
        const link = screen.getByRole("link", { name: "Search files across this database" });
        expect(link.getAttribute("href")).toBe("#/databases/db1/data-catalog");
    });

    test("Search files across this database shows only when the web route is allowed", () => {
        seed();
        mockWebRoute.mockReturnValue(false);
        renderTab();
        expect(
            screen.queryByRole("link", { name: "Search files across this database" })
        ).toBeNull();
        expect(mockWebRoute).toHaveBeenCalledWith(DATABASE_DATA_CATALOG_WEB_ROUTE);
    });
});

describe("Reprocess", () => {
    const button = () => screen.getByRole("button", { name: "Reprocess" });

    test("is gated on its API route", () => {
        seed();
        mockRoutes.mockReturnValue({
            loading: false,
            failed: false,
            can: (m: string, p: string) =>
                !(m === "POST" && p === DATA_CATALOG_API_ROUTES.reprocess),
        });
        renderTab();
        expect(button().getAttribute("aria-disabled")).toBe("true");
        fireEvent.click(button());
        expect(mockReprocess).not.toHaveBeenCalled();
    });

    test("is disabled while permissions load or when the check failed", () => {
        seed();
        mockRoutes.mockReturnValue({ loading: true, failed: false, can: () => false });
        const first = renderTab();
        expect(button().getAttribute("aria-disabled")).toBe("true");
        first.unmount();
        mockRoutes.mockReturnValue({ loading: false, failed: true, can: () => false });
        renderTab();
        expect(button().getAttribute("aria-disabled")).toBe("true");
        expect(PERMISSIONS_FAILED_REASON.length).toBeGreaterThan(0);
    });

    test("a queued reprocess sets building and is announced", async () => {
        seed({ catalogStatus: "failed", failureReason: "DataCatalogCommitFailed" });
        mockReprocess.mockResolvedValue([true, { runId: "r1", status: "queued" }]);
        renderTab();
        fireEvent.click(button());
        await flush();
        expect(mockNotify).toHaveBeenCalledWith("success", expect.any(String));
        expect(screen.getByText("Building")).toBeTruthy();
    });

    test("alreadyQueued is announced as info", async () => {
        seed();
        mockReprocess.mockResolvedValue([true, { runId: "r1", status: "alreadyQueued" }]);
        renderTab();
        fireEvent.click(button());
        await flush();
        expect(mockNotify).toHaveBeenCalledWith(
            "info",
            "A reprocess is already queued for this asset."
        );
    });

    test("a 403 shows the permission sentence", async () => {
        seed();
        mockReprocess.mockResolvedValue([
            false,
            { status: 403, message: "Forbidden", blocked: false },
        ]);
        renderTab();
        fireEvent.click(button());
        await flush();
        expect(mockNotify).toHaveBeenCalledWith(
            "error",
            "You do not have permission to reprocess this asset.",
            {
                duration: 0,
            }
        );
        expect(
            screen.getAllByText("You do not have permission to reprocess this asset.").length
        ).toBeGreaterThan(0);
    });

    test("a WAF block shows the block message", async () => {
        seed();
        const message = "Request blocked by the deployment's AWS WAF web ACL (request ID r-1)";
        mockReprocess.mockResolvedValue([
            false,
            { status: 403, blocked: true, requestId: "r-1", message },
        ]);
        renderTab();
        fireEvent.click(button());
        await flush();
        expect(screen.getAllByText(message).length).toBeGreaterThan(0);
        expect(
            screen.queryByText("You do not have permission to reprocess this asset.")
        ).toBeNull();
    });

    test("a 409 for a disconnected bucket shows the API's message", async () => {
        seed();
        mockReprocess.mockResolvedValue([
            false,
            { status: 409, message: "Not connected", blocked: false },
        ]);
        renderTab();
        fireEvent.click(button());
        await flush();
        expect(screen.getAllByText("Not connected").length).toBeGreaterThan(0);
    });

    test("no reply says the outcome is unknown and reads the status once", async () => {
        seed();
        mockReprocess.mockResolvedValue([
            false,
            { message: NETWORK_FAILURE_MESSAGE, blocked: false, unanswered: true },
        ]);
        renderTab();
        fireEvent.click(button());
        await flush();
        await flush();
        expect(screen.getAllByText(REPROCESS_OUTCOME_UNKNOWN_MESSAGE).length).toBeGreaterThan(0);
        expect(screen.queryByText(NETWORK_FAILURE_MESSAGE)).toBeNull();
        expect(mockNotify).toHaveBeenCalledWith("error", REPROCESS_OUTCOME_UNKNOWN_MESSAGE, {
            duration: 0,
        });
        act(() => {
            jest.advanceTimersByTime(60_000);
        });
        expect(screen.getAllByText(REPROCESS_OUTCOME_UNKNOWN_MESSAGE).length).toBeGreaterThan(0);
        expect(mockStatus).toHaveBeenCalledTimes(1);
    });
});

describe("Reprocess while building and after a request", () => {
    test("is disabled while the catalog is building, with a reason", () => {
        seed({ catalogStatus: "building" });
        renderTab();
        const button = screen.getByRole("button", { name: "Reprocess" });
        expect(button.getAttribute("aria-disabled")).toBe("true");
        fireEvent.click(button);
        expect(mockReprocess).not.toHaveBeenCalled();
    });

    test("an answer that still describes the earlier build is not shown as the result", async () => {
        seed();
        mockReprocess.mockResolvedValue([true, { runId: "r1", status: "queued" }]);
        // The launcher has not marked the asset building: the poll reads the same ready build.
        mockStatus
            .mockResolvedValueOnce([true, status()])
            .mockResolvedValueOnce([true, status({ catalogStatus: "building" })])
            .mockResolvedValue([
                true,
                status({ generation: 4, lastCatalogCompletedAt: "2026-12-01T11:00:00Z" }),
            ]);
        renderTab();
        fireEvent.click(screen.getByRole("button", { name: "Reprocess" }));
        await flush();
        await act(async () => {
            jest.advanceTimersByTime(1000);
        });
        expect(mockStatus).toHaveBeenCalledTimes(1);
        expect(screen.getByText("Building")).toBeTruthy();
        expect(screen.queryByText("Ready")).toBeNull();
        await act(async () => {
            jest.advanceTimersByTime(2000);
        });
        expect(screen.getByText("Building")).toBeTruthy();
        await act(async () => {
            jest.advanceTimersByTime(4000);
        });
        expect(screen.getByText("Ready")).toBeTruthy();
    });
});

describe("disconnected bucket", () => {
    test("shows the reason in place of Reprocess and does not poll", () => {
        seed({ catalogStatus: "building" });
        renderTab(true);
        expect(screen.getByText(/is not connected to this deployment/)).toBeTruthy();
        expect(screen.queryByRole("button", { name: "Reprocess" })).toBeNull();
        act(() => {
            jest.advanceTimersByTime(20_000);
        });
        expect(mockStatus).not.toHaveBeenCalled();
        expect(screen.getByText("Building")).toBeTruthy();
    });
});

describe("polling", () => {
    test("polls at 1, 2, 4, 8, 10 s while building and stops after 2 minutes with Refresh", async () => {
        seed({ catalogStatus: "building" });
        mockStatus.mockResolvedValue([true, status({ catalogStatus: "building" })]);
        renderTab();
        const times: number[] = [];
        let elapsed = 0;
        for (const step of [1000, 2000, 4000, 8000, 10000]) {
            await act(async () => {
                jest.advanceTimersByTime(step - 1);
            });
            expect(mockStatus).toHaveBeenCalledTimes(times.length);
            await act(async () => {
                jest.advanceTimersByTime(1);
            });
            elapsed += step;
            times.push(elapsed);
            expect(mockStatus).toHaveBeenCalledTimes(times.length);
        }
        for (let i = 0; i < 20; i += 1) {
            await act(async () => {
                jest.advanceTimersByTime(10_000);
            });
        }
        const calls = mockStatus.mock.calls.length;
        await act(async () => {
            jest.advanceTimersByTime(60_000);
        });
        expect(mockStatus).toHaveBeenCalledTimes(calls);
        expect(screen.getByRole("button", { name: "Refresh" })).toBeTruthy();
    });

    test("a failed poll keeps the last status and says so, and the line goes on the next answer", async () => {
        seed({ catalogStatus: "building" });
        mockStatus
            .mockResolvedValueOnce([
                false,
                { status: 503, message: "Service unavailable", blocked: false },
            ])
            .mockResolvedValue([true, status({ catalogStatus: "building" })]);
        renderTab();
        await act(async () => {
            jest.advanceTimersByTime(1000);
        });
        expect(screen.getByText("Building")).toBeTruthy();
        expect(
            screen.getByText(
                "Could not refresh: Service unavailable. The page shows the last answer."
            )
        ).toBeTruthy();
        await act(async () => {
            jest.advanceTimersByTime(2000);
        });
        expect(screen.queryByText(/Could not refresh/)).toBeNull();
    });

    test("unmounting aborts the poll in flight", async () => {
        seed({ catalogStatus: "building" });
        let signal: AbortSignal | undefined;
        mockStatus.mockImplementation((_d: string, _a: string, options: any) => {
            signal = options.signal;
            return new Promise(() => undefined);
        });
        const view = renderTab();
        await act(async () => {
            jest.advanceTimersByTime(1000);
        });
        expect(signal?.aborted).toBe(false);
        view.unmount();
        expect(signal?.aborted).toBe(true);
        const calls = mockStatus.mock.calls.length;
        jest.advanceTimersByTime(60_000);
        expect(mockStatus).toHaveBeenCalledTimes(calls);
    });
});

describe("a non-distributable asset", () => {
    const renderWith = (isDistributable: boolean | undefined) =>
        render(
            <BucketDisconnectedContext.Provider value={false}>
                <DataCatalogTab
                    databaseId="db1"
                    assetId="a1"
                    assetName="asset"
                    isActive={true}
                    isDistributable={isDistributable}
                />
            </BucketDisconnectedContext.Provider>
        );
    const runButton = async () => {
        await flush();
        await flush();
        return screen.getByRole("button", { name: "Run" });
    };

    test("greys Run with the reason when the asset record says so", async () => {
        seed();
        renderWith(false);
        const button = await runButton();
        expect(
            button.hasAttribute("disabled") || button.getAttribute("aria-disabled") === "true"
        ).toBe(true);
        fireEvent.focus(button);
        expect(document.body.textContent).toContain("not distributable");
    });
});

describe("views", () => {
    test("a ready catalog with data tables opens on Query", async () => {
        seed();
        renderTabOnDefaultView();
        await flush();
        expect(screen.getByTestId("data-catalog-view-query")).toBeVisible();
        expect(screen.queryByTestId("data-catalog-view-overview")).toBeNull();
        expect(screen.getByText("Ready")).toBeTruthy();
    });

    test("a ready catalog with no data tables opens on Overview and offers Go to Query", async () => {
        seed({ tables: [{ table: "file_index", source: "extract" }] });
        renderTabOnDefaultView();
        expect(screen.getByTestId("data-catalog-view-overview")).toBeTruthy();
        expect(screen.queryByTestId("data-catalog-view-query")).toBeNull();
        fireEvent.click(screen.getByRole("button", { name: "Go to Query" }));
        await flush();
        expect(screen.getByTestId("data-catalog-view-query")).toBeVisible();
    });

    test.each(["building", "failed", "notEnabled", "deregistered"])(
        "a %s catalog opens on Overview and its Tables and Query views are closed",
        (catalogStatus) => {
            seed({
                catalogStatus,
                capabilityEnabled:
                    catalogStatus !== "notEnabled" && catalogStatus !== "deregistered",
            });
            renderTabOnDefaultView();
            expect(screen.getByTestId("data-catalog-view-overview")).toBeTruthy();
            expect(screen.queryByTestId("data-catalog-view-query")).toBeNull();
            expect(screen.getByText(/Tables and Query/)).toBeTruthy();
        }
    );

    test("switching views keeps the query view mounted", async () => {
        seed();
        renderTabOnDefaultView();
        await flush();
        fireEvent.click(screen.getAllByText("Tables")[0]);
        await flush();
        expect(screen.getByTestId("data-catalog-view-query")).not.toBeVisible();
        expect(screen.getByTestId("data-catalog-view-tables")).toBeVisible();
        fireEvent.click(screen.getAllByText("Overview")[0]);
        expect(screen.getByTestId("data-catalog-view-overview")).toBeTruthy();
        fireEvent.click(screen.getAllByText("Query")[0]);
        expect(screen.getByTestId("data-catalog-view-query")).toBeVisible();
    });

    test("a reprocess keeps the query view mounted, hidden, while the catalog builds", async () => {
        mockReprocess.mockResolvedValue([true, { status: "queued" }]);
        seed();
        renderTabOnDefaultView();
        await flush();
        const queryView = screen.getByTestId("data-catalog-view-query");
        fireEvent.click(screen.getAllByText("Overview")[0]);
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Reprocess" }));
        });
        await flush();
        expect(screen.getByText("Building")).toBeTruthy();
        expect(screen.getByTestId("data-catalog-view-query")).toBe(queryView);
        expect(queryView).not.toBeVisible();
    });

    test("the keyboard moves between the views like any segmented control", async () => {
        seed({ tables: [{ table: "file_index", source: "extract" }] });
        renderTabOnDefaultView();
        const overview = screen.getAllByRole("button", { name: "Overview" })[0];
        overview.focus();
        expect(document.activeElement).toBe(overview);
        // Cloudscape segments are buttons: Enter and Space press the focused one.
        const query = screen.getAllByRole("button", { name: "Query" })[0];
        query.focus();
        fireEvent.click(query);
        await flush();
        expect(screen.getByTestId("data-catalog-view-query")).toBeVisible();
    });

    test("Reprocess stays greyed with its reason for a role without the route", () => {
        mockRoutes.mockReturnValue({
            loading: false,
            failed: false,
            can: (_m: string, path: string) => path !== DATA_CATALOG_API_ROUTES.reprocess,
        });
        seed();
        renderTab();
        const button = screen.getByRole("button", { name: "Reprocess" });
        expect(
            button.hasAttribute("disabled") || button.getAttribute("aria-disabled") === "true"
        ).toBe(true);
    });
});

describe("schema reads", () => {
    const { getAssetDataCatalogSchema } = jest.requireMock("./api/assetDataCatalogAPIService");

    test("Query this table in the Tables view opens the Query view with that table chosen", async () => {
        getAssetDataCatalogSchema.mockResolvedValueOnce([
            true,
            {
                databaseId: "db1",
                assetId: "a1",
                schemaHash: null,
                tables: [
                    { table: "file_index", columns: [{ name: "a", type: "string" }] },
                    { table: "readings", columns: [{ name: "v", type: "double" }] },
                ],
            },
        ]);
        seed();
        renderTabOnDefaultView();
        await flush();
        fireEvent.click(screen.getAllByText("Tables")[0]);
        await flush();
        const tablesView = screen.getByTestId("data-catalog-view-tables");
        fireEvent.click(within(tablesView).getByRole("button", { name: /^readings\b/ }));
        // An asset offers the button on file_index too; the explorer lists file_index first.
        const buttons = within(tablesView).getAllByRole("button", { name: "Query this table" });
        fireEvent.click(buttons[buttons.length - 1]);
        await flush();
        const queryView = screen.getByTestId("data-catalog-view-query");
        expect(queryView).toBeVisible();
        expect(tablesView).not.toBeVisible();
        const table = createWrapper(queryView).findAllSelects()[0];
        expect(table.findTrigger().getElement().textContent).toContain("readings");
    });

    test("the schema is read once, however often the tab re-renders or the view changes", async () => {
        seed();
        const { rerender } = renderTabOnDefaultView();
        await flush();
        expect(getAssetDataCatalogSchema).toHaveBeenCalledTimes(1);

        const again = (
            <BucketDisconnectedContext.Provider value={false}>
                <DataCatalogTab databaseId="db1" assetId="a1" assetName="asset" isActive={true} />
            </BucketDisconnectedContext.Provider>
        );
        rerender(again);
        rerender(again);
        for (const name of ["Tables", "Overview", "Query", "Tables", "Query"]) {
            fireEvent.click(screen.getAllByText(name)[0]);
            await flush();
        }
        expect(getAssetDataCatalogSchema).toHaveBeenCalledTimes(1);
    });

    test("a status read that answers with the same generation reads no schema", async () => {
        seed();
        renderTabOnDefaultView();
        await flush();
        mockStatus.mockResolvedValue([true, status()]);
        for (let i = 0; i < 3; i++) {
            fireEvent.click(
                screen.getByRole("button", { name: "Refresh the Data Catalog status" })
            );
            await flush();
        }
        expect(getAssetDataCatalogSchema).toHaveBeenCalledTimes(1);
    });

    test("a rebuild, which raises the generation, reads the schema once more", async () => {
        seed();
        renderTabOnDefaultView();
        await flush();
        mockStatus.mockResolvedValue([true, status({ generation: 4 })]);
        fireEvent.click(screen.getByRole("button", { name: "Refresh the Data Catalog status" }));
        await flush();
        await flush();
        expect(getAssetDataCatalogSchema).toHaveBeenCalledTimes(2);
    });
});

describe("Topics view", () => {
    const withSwitch = (on: boolean) =>
        jest
            .spyOn(appCache, "getItem")
            .mockImplementation((key: string) =>
                key === "config"
                    ? { featuresEnabled: on ? ["ASSET_DATA_CATALOG_ROS2_HEALTH_STATS"] : [] }
                    : undefined
            );
    afterEach(() => jest.restoreAllMocks());

    test("is offered, and mounts the panel only once opened, while the switch is published", () => {
        withSwitch(true);
        seed();
        renderTabOnDefaultView();
        expect(screen.queryByTestId("topic-health-panel")).toBeNull();
        fireEvent.click(screen.getByText("Topics"));
        expect(screen.getByTestId("topic-health-panel")).toBeTruthy();
    });

    test("is not offered while the switch is not published", () => {
        withSwitch(false);
        seed();
        renderTabOnDefaultView();
        expect(screen.queryByText("Topics")).toBeNull();
    });
});

describe("ROS 2 jobs view", () => {
    const withSwitch = (on: boolean) =>
        jest
            .spyOn(appCache, "getItem")
            .mockImplementation((key: string) =>
                key === "config"
                    ? { featuresEnabled: on ? ["ASSET_DATA_CATALOG_ROS2_JOBS"] : [] }
                    : undefined
            );
    afterEach(() => jest.restoreAllMocks());

    test("is offered while the switch is published, and mounts the panel only once opened", () => {
        withSwitch(true);
        seed();
        renderTabOnDefaultView();
        expect(screen.queryByTestId("ros2-jobs-panel")).toBeNull();
        fireEvent.click(screen.getByText("ROS 2 jobs"));
        const panel = screen.getByTestId("ros2-jobs-panel");
        expect(panel.getAttribute("data-active")).toBe("true");
        // Leaving the view keeps the panel mounted, hidden and not polling.
        openOverview();
        expect(screen.getByTestId("ros2-jobs-panel").getAttribute("data-active")).toBe("false");
    });

    test("opens while the catalog builds or failed: jobs read the bags, not the tables", () => {
        withSwitch(true);
        seed({ catalogStatus: "failed", failureReason: "DataCatalogFolderConflict" });
        renderTabOnDefaultView();
        fireEvent.click(screen.getByText("ROS 2 jobs"));
        expect(screen.getByTestId("ros2-jobs-panel")).toBeTruthy();
    });

    test("stays closed while the asset is not set for Data Catalog", () => {
        withSwitch(true);
        seed({ catalogStatus: "notEnabled", capabilityEnabled: false, tables: [] });
        renderTabOnDefaultView();
        fireEvent.click(screen.getByText("ROS 2 jobs"));
        expect(screen.queryByTestId("ros2-jobs-panel")).toBeNull();
        expect(screen.getByTestId("data-catalog-view-overview")).toBeTruthy();
    });

    test("is not offered while the switch is not published", () => {
        withSwitch(false);
        seed();
        renderTabOnDefaultView();
        expect(screen.queryByText("ROS 2 jobs")).toBeNull();
        expect(screen.queryByText("Playback")).toBeNull();
    });

    test("Playback mounts once opened, stays mounted hidden and is active only while shown", () => {
        withSwitch(true);
        seed();
        renderTabOnDefaultView();
        expect(screen.queryByTestId("playback-host-stub")).toBeNull();
        fireEvent.click(screen.getByText("Playback"));
        expect(screen.getByTestId("playback-host-stub").getAttribute("data-active")).toBe("true");
        expect(screen.getByTestId("data-catalog-playback").hasAttribute("hidden")).toBe(false);
        openOverview();
        expect(screen.getByTestId("playback-host-stub").getAttribute("data-active")).toBe("false");
        expect(screen.getByTestId("data-catalog-playback").hasAttribute("hidden")).toBe(true);
    });

    test("Playback stays closed while the asset is not set for Data Catalog", () => {
        withSwitch(true);
        seed({ catalogStatus: "notEnabled", capabilityEnabled: false, tables: [] });
        renderTabOnDefaultView();
        fireEvent.click(screen.getByText("Playback"));
        expect(screen.queryByTestId("playback-host-stub")).toBeNull();
    });
});

describe("an asset just set for Data Catalog (L3)", () => {
    // The API reports the capability, but the catalog has no record until its first run starts.
    const settingUp = (over: Record<string, unknown> = {}) =>
        status({
            catalogStatus: "notEnabled",
            tables: [],
            lastCatalogCompletedAt: null,
            generation: null,
            ...over,
        });

    test.each(["notEnabled", "deregistered"])(
        "a %s catalog whose capability is set says it is being set up, never that the asset is not set",
        (catalogStatus) => {
            setCachedAssetStatus("db1", "a1", settingUp({ catalogStatus }) as any);
            renderTab();
            expect(screen.getAllByText("Setting up").length).toBeGreaterThan(0);
            expect(screen.getByText(SETTING_UP_TEXT)).toBeTruthy();
            expect(screen.queryByText(NOT_SET_TEXT)).toBeNull();
            expect(screen.queryByText(/is not set for Data Catalog/)).toBeNull();
        }
    );

    test("the tab reads the status again while setting up and opens when the first run is built", async () => {
        setCachedAssetStatus("db1", "a1", settingUp() as any);
        mockStatus
            .mockResolvedValueOnce([true, settingUp()])
            .mockResolvedValue([true, status({ catalogStatus: "ready" })]);
        renderTabOnDefaultView();
        expect(screen.getByText(SETTING_UP_TEXT)).toBeTruthy();
        await act(async () => {
            jest.advanceTimersByTime(1000);
        });
        await act(async () => {
            jest.advanceTimersByTime(2000);
        });
        expect(mockStatus).toHaveBeenCalledTimes(2);
        expect(screen.queryByText(SETTING_UP_TEXT)).toBeNull();
    });

    test("the ROS 2 jobs view opens while setting up: the job routes check the capability themselves", () => {
        jest.spyOn(appCache, "getItem").mockImplementation((key: string) =>
            key === "config" ? { featuresEnabled: ["ASSET_DATA_CATALOG_ROS2_JOBS"] } : undefined
        );
        setCachedAssetStatus("db1", "a1", settingUp() as any);
        renderTabOnDefaultView();
        fireEvent.click(screen.getByText("ROS 2 jobs"));
        expect(screen.getByTestId("ros2-jobs-panel")).toBeTruthy();
        jest.restoreAllMocks();
    });
});
