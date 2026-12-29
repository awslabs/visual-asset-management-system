/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import fixture from "./testdata/trajectoryFixture.json";
import transformFixture from "./testdata/transformFixture.json";
import type { DataCatalogSchemaTable } from "./api/assetDataCatalogAPIService";
import {
    getTrajectory,
    isTrajectoryVisible,
    resetTrajectory,
} from "../../visualizerPlugin/overlays/trajectoryOverlay";

const mockStart = jest.fn();
const mockStatus = jest.fn();
const mockResults = jest.fn();
jest.mock("./api/assetDataCatalogAPIService", () => ({
    ...jest.requireActual("./api/assetDataCatalogAPIService"),
    startAssetDataCatalogQuery: (...args: unknown[]) => mockStart(...args),
    getDataCatalogQuery: (...args: unknown[]) => mockStatus(...args),
    getDataCatalogQueryResults: (...args: unknown[]) => mockResults(...args),
}));
const mockRoutes = jest.fn();
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: (...args: unknown[]) => mockRoutes(...args),
}));
// Polling waits are not part of what is tested.
jest.mock("./constants", () => ({
    ...jest.requireActual("./constants"),
    nextPollDelayMs: () => 0,
}));

import TrajectoryView, { TRAJECTORY_NOT_SET_TEXT } from "./TrajectoryView";
import { runAssetQuery } from "./trajectoryRunner";

const tableOf = (name: keyof typeof fixture.tables, as: string): DataCatalogSchemaTable => ({
    table: as,
    columns: fixture.tables[name].map(([n, type]) => ({ name: n, type })),
});
const tables = [tableOf("nav_msgs/msg/Odometry", "odom"), tableOf("tf2_msgs/msg/TFMessage", "tf")];
const scope = {
    kind: "asset",
    databaseId: "db1",
    assetId: "a1",
    catalogStatus: "ready",
} as const;

const allow = (denied = false) =>
    mockRoutes.mockReturnValue({
        loading: false,
        failed: false,
        can: () => !denied,
    });

/** What each query of the run answers, by the shape of its request. */
function answer(
    options: {
        frames?: unknown[][];
        pairs?: unknown[][];
        path?: { columns: unknown[]; rows: unknown[][] };
    } = {}
) {
    const results = new Map<string, unknown>();
    let counter = 0;
    mockStart.mockImplementation(async (_db: string, _asset: string, body: any) => {
        const id = `q${++counter}`;
        const select = body.select as { as: string }[];
        const aliases = select.map((s) => s.as);
        if (aliases.includes("parent_frame")) {
            results.set(id, {
                columns: transformFixture.pairsResult.columns,
                rows: options.pairs ?? transformFixture.pairsResult.rows,
            });
        } else if (aliases.includes("frame_name")) {
            results.set(id, {
                columns: fixture.framesResult.columns,
                rows: options.frames ?? fixture.framesResult.rows,
            });
        } else if (aliases.includes("time_first")) {
            results.set(id, {
                columns: [
                    { name: "time_first", type: "bigint" },
                    { name: "time_last", type: "bigint" },
                ],
                rows: [["1766000000000000000", "1766000099950000000"]],
            });
        } else {
            results.set(id, options.path ?? fixture.pathResult);
        }
        return [true, { queryId: id, status: "QUEUED", warnings: [] }];
    });
    mockStatus.mockResolvedValue([true, { status: "SUCCEEDED" }]);
    mockResults.mockImplementation(async (id: string) => [
        true,
        { ...(results.get(id) as object), NextToken: null, truncated: false, warnings: [] },
    ]);
}

beforeEach(() => {
    jest.clearAllMocks();
    resetTrajectory();
    allow();
});

describe("TrajectoryView", () => {
    it("says why there is nothing to draw, and asks to reprocess an older catalog with a tf list table", () => {
        render(<TrajectoryView scope={scope} tables={[tables[1]]} />);
        expect(screen.getByTestId("trajectory-not-set")).toHaveTextContent(TRAJECTORY_NOT_SET_TEXT);
        expect(screen.getByTestId("trajectory-transform-note")).toHaveTextContent(
            /reprocess the asset/
        );
    });

    it("is refused on a database scope: a path is one recording", () => {
        render(<TrajectoryView scope={{ kind: "database", databaseId: "db1" }} tables={tables} />);
        expect(screen.getByText(/read from one asset/)).toBeInTheDocument();
        expect(screen.queryByTestId("trajectory-load")).toBeNull();
    });

    it("loads a path through three queries and publishes it for the viewer", async () => {
        answer();
        render(<TrajectoryView scope={scope} tables={tables} />);
        expect(screen.getByTestId("trajectory-source")).toHaveTextContent(
            "pose.pose.position with orientation"
        );
        fireEvent.click(
            screen.getByTestId("trajectory-load").querySelector("button") ??
                screen.getByTestId("trajectory-load")
        );
        await waitFor(() => expect(getTrajectory()).not.toBeNull());
        expect(mockStart).toHaveBeenCalledTimes(3);
        const path = getTrajectory()!;
        expect(path.frameId).toBe("odom");
        expect(path.timesNs.length).toBe(998);
        expect(screen.getByTestId("trajectory-summary")).toHaveTextContent(
            "998 points in frame odom"
        );
        expect(screen.getByText(/2 time buckets had no finite position/)).toBeInTheDocument();
        // the path query is the frame's, a bounded number of rows
        const body = mockStart.mock.calls[2][2];
        expect(body.limit).toBe(5001);
        expect(JSON.stringify(body.where)).toContain("odom");
    });

    it("refuses to mix frames: it asks which one and loads only that frame", async () => {
        answer({
            frames: [
                ["odom", 2000],
                ["map", 100],
            ],
        });
        render(<TrajectoryView scope={scope} tables={tables} />);
        fireEvent.click(
            screen.getByTestId("trajectory-load").querySelector("button") ??
                screen.getByTestId("trajectory-load")
        );
        await screen.findByTestId("trajectory-frame");
        expect(getTrajectory()).toBeNull();
        expect(mockStart).toHaveBeenCalledTimes(1);
        fireEvent.click(
            screen.getByTestId("trajectory-load-frame").querySelector("button") ??
                screen.getByTestId("trajectory-load-frame")
        );
        await waitFor(() => expect(getTrajectory()).not.toBeNull());
        expect(getTrajectory()!.frameId).toBe("odom");
        expect(JSON.stringify(mockStart.mock.calls[2][2].where)).toContain('"odom"');
    });

    it("shows the API's sentence when a query is refused, and publishes nothing", async () => {
        mockStart.mockResolvedValue([
            false,
            { message: "You do not have permission.", blocked: true },
        ]);
        render(<TrajectoryView scope={scope} tables={tables} />);
        fireEvent.click(
            screen.getByTestId("trajectory-load").querySelector("button") ??
                screen.getByTestId("trajectory-load")
        );
        expect(await screen.findByTestId("trajectory-error")).toHaveTextContent(
            "You do not have permission."
        );
        expect(getTrajectory()).toBeNull();
    });

    it("greys Load path with the reason when the route is not allowed for the caller", () => {
        allow(true);
        render(<TrajectoryView scope={scope} tables={tables} />);
        const load = screen.getByTestId("trajectory-load");
        const button = load.tagName === "BUTTON" ? load : load.querySelector("button");
        expect(
            button?.hasAttribute("disabled") || button?.getAttribute("aria-disabled") === "true"
        ).toBe(true);
    });

    it("fails with the reason when the path has no finite position", async () => {
        answer({
            path: {
                columns: fixture.pathResult.columns,
                rows: [["1766000000000000000", "NaN", "NaN", "NaN", 0, 0, 0, 1]],
            },
        });
        render(<TrajectoryView scope={scope} tables={tables} />);
        fireEvent.click(
            screen.getByTestId("trajectory-load").querySelector("button") ??
                screen.getByTestId("trajectory-load")
        );
        expect(await screen.findByTestId("trajectory-error")).toHaveTextContent(/finite position/);
        expect(getTrajectory()).toBeNull();
    });

    it("hides the path with a keyboard-operable checkbox and removes it", async () => {
        answer();
        render(<TrajectoryView scope={scope} tables={tables} />);
        fireEvent.click(
            screen.getByTestId("trajectory-load").querySelector("button") ??
                screen.getByTestId("trajectory-load")
        );
        await waitFor(() => expect(getTrajectory()).not.toBeNull());
        const checkbox = screen.getByLabelText("Draw the path in the 3D viewer");
        fireEvent.click(checkbox);
        expect(isTrajectoryVisible()).toBe(false);
        fireEvent.click(
            screen.getByTestId("trajectory-remove").querySelector("button") ??
                screen.getByTestId("trajectory-remove")
        );
        expect(getTrajectory()).toBeNull();
    });
});

describe("runAssetQuery", () => {
    const request = { table: "odom", mode: "aggregate" } as any;

    it("reads every page, and reports a cut result", async () => {
        mockStart.mockResolvedValue([true, { queryId: "q", status: "QUEUED", warnings: ["w1"] }]);
        mockStatus.mockResolvedValue([true, { status: "SUCCEEDED" }]);
        mockResults
            .mockResolvedValueOnce([
                true,
                {
                    columns: [{ name: "a", type: "int" }],
                    rows: [[1]],
                    NextToken: "t",
                    truncated: false,
                    warnings: [],
                },
            ])
            .mockResolvedValueOnce([
                true,
                {
                    columns: [{ name: "a", type: "int" }],
                    rows: [[2]],
                    NextToken: null,
                    truncated: true,
                    warnings: ["truncated:rows"],
                },
            ]);
        const run = await runAssetQuery(
            "db",
            "a",
            request,
            new AbortController().signal,
            async () => undefined
        );
        expect(run.ok && run.value.rows).toEqual([[1], [2]]);
        expect(run.ok && run.value.truncated).toBe(true);
        expect(run.ok && run.value.warnings.sort()).toEqual(["truncated:rows", "w1"]);
    });

    it("keeps polling while the query runs and stops on a failure with its message", async () => {
        mockStart.mockResolvedValue([true, { queryId: "q", status: "QUEUED", warnings: [] }]);
        mockStatus
            .mockResolvedValueOnce([true, { status: "RUNNING" }])
            .mockResolvedValueOnce([true, { status: "FAILED", message: "Too much data." }]);
        const run = await runAssetQuery(
            "db",
            "a",
            request,
            new AbortController().signal,
            async () => undefined
        );
        expect(run).toEqual({ ok: false, message: "Too much data." });
        expect(mockStatus).toHaveBeenCalledTimes(2);
    });

    it("stops without reading when the run is aborted", async () => {
        mockStart.mockResolvedValue([true, { queryId: "q", status: "QUEUED", warnings: [] }]);
        const own = new AbortController();
        const run = await runAssetQuery("db", "a", request, own.signal, async () => {
            own.abort();
        });
        expect(run.ok).toBe(false);
        expect(mockResults).not.toHaveBeenCalled();
    });
});

describe("TrajectoryView on a derived transforms table", () => {
    const tfTables = [transformFixture.table as DataCatalogSchemaTable];
    const click = (id: string) => {
        const element = screen.getByTestId(id);
        fireEvent.click(element.querySelector("button") ?? element);
    };

    it("asks for the fixed and moving frame, and loads that direct edge only", async () => {
        answer({ path: transformFixture.pathResult });
        render(<TrajectoryView scope={scope} tables={tfTables} />);
        expect(screen.getByTestId("trajectory-source")).toHaveTextContent("one direct edge");
        click("trajectory-load");
        await screen.findByTestId("trajectory-fixed-frame");
        expect(getTrajectory()).toBeNull();
        expect(screen.getByText(/2000 transforms of base_link in odom/)).toBeInTheDocument();
        click("trajectory-load-pair");
        await waitFor(() => expect(getTrajectory()).not.toBeNull());
        const path = getTrajectory()!;
        expect(path.frameId).toBe("odom");
        expect(path.timesNs.length).toBe(1000);
        const body = mockStart.mock.calls[2][2];
        expect(JSON.stringify(body.where)).toContain("base_link");
        expect(JSON.stringify(body.where)).toContain("child_frame_id");
    });

    it("says plainly when the chosen pair has no direct edge, and does not load", async () => {
        answer({ path: transformFixture.pathResult });
        render(<TrajectoryView scope={scope} tables={tfTables} />);
        click("trajectory-load");
        await screen.findByTestId("trajectory-fixed-frame");
        // choose map -> base_link: recorded only through odom
        const fixed = createWrapper(document.body).findSelect(
            '[data-testid="trajectory-fixed-frame"]'
        )!;
        fixed.openDropdown();
        fixed.selectOptionByValue("map");
        expect(screen.getByTestId("trajectory-no-edge")).toHaveTextContent(
            "No transform from map to base_link is recorded directly"
        );
        const load = screen.getByTestId("trajectory-load-pair");
        const button = load.tagName === "BUTTON" ? load : load.querySelector("button");
        expect(
            button?.hasAttribute("disabled") || button?.getAttribute("aria-disabled") === "true"
        ).toBe(true);
        expect(mockStart).toHaveBeenCalledTimes(1);
    });

    it("loads at once when the table holds one pair", async () => {
        answer({ pairs: [["odom", "base_link", 2000]], path: transformFixture.pathResult });
        render(<TrajectoryView scope={scope} tables={tfTables} />);
        click("trajectory-load");
        await waitFor(() => expect(getTrajectory()).not.toBeNull());
        expect(getTrajectory()!.frameId).toBe("odom");
    });

    it("refuses a table with more frame pairs than the bound", async () => {
        const many = Array.from({ length: 101 }, (_, i) => ["odom", `f${i}`, 1]);
        answer({ pairs: many });
        render(<TrajectoryView scope={scope} tables={tfTables} />);
        click("trajectory-load");
        expect(await screen.findByTestId("trajectory-error")).toHaveTextContent(
            "more than 100 frame pairs"
        );
    });
});
