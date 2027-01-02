/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import TopicHealthPanel, {
    TOPIC_HEALTH_EMPTY_TEXT,
    TOPIC_HEALTH_REQUEST,
} from "./TopicHealthPanel";
import { useDataCatalogQuery } from "./useDataCatalogQuery";

jest.mock("./api/assetDataCatalogAPIService", () => ({ getDataCatalogQueryResults: jest.fn() }));
jest.mock("./useDataCatalogQuery", () => ({ useDataCatalogQuery: jest.fn() }));

const { getDataCatalogQueryResults } = jest.requireMock("./api/assetDataCatalogAPIService");
const mockHook = useDataCatalogQuery as jest.Mock;
const start = jest.fn();

const stats = (topics: unknown[], truncated = false) =>
    JSON.stringify({ version: 1, truncated, topics });
const topic = (over: Record<string, unknown> = {}) => ({
    topic: "/imu",
    message_count: 120,
    first_time_ns: 0,
    last_time_ns: 1_000_000_000,
    max_gap_ns: 5_000_000_000,
    out_of_order_count: 0,
    clock_jump_count: 0,
    rate_hz: 119,
    ...over,
});

beforeEach(() => {
    jest.clearAllMocks();
    mockHook.mockReturnValue({
        state: { phase: "succeeded", queryId: "q1", warnings: [], canRetry: false },
        start,
        refresh: jest.fn(),
    });
});

test("starts one file_index read of the bag files, without recording it in the history", () => {
    getDataCatalogQueryResults.mockResolvedValue([
        true,
        { columns: [], rows: [], truncated: false },
    ]);
    render(<TopicHealthPanel databaseId="d" assetId="a" />);
    expect(start).toHaveBeenCalledTimes(1);
    expect(start).toHaveBeenCalledWith(TOPIC_HEALTH_REQUEST);
    expect(TOPIC_HEALTH_REQUEST.table).toBe("file_index");
    expect(mockHook).toHaveBeenCalledWith(
        { databaseId: "d", assetId: "a" },
        { recordHistory: false }
    );
});

test("lists each topic of each bag and warns about out-of-order messages and clock jumps", async () => {
    getDataCatalogQueryResults.mockResolvedValue([
        true,
        {
            columns: [],
            truncated: false,
            rows: [
                [
                    "/bags/a_0.db3",
                    stats([
                        topic(),
                        topic({ topic: "/gps", out_of_order_count: 2, clock_jump_count: 1 }),
                    ]),
                ],
            ],
        },
    ]);
    render(<TopicHealthPanel databaseId="d" assetId="a" />);
    expect(await screen.findByText("/imu")).toBeInTheDocument();
    expect(screen.getByText("/gps")).toBeInTheDocument();
    expect(screen.getAllByText("/bags/a_0.db3")).toHaveLength(2);
    expect(screen.getAllByText("5.0 s")).toHaveLength(2);
    expect(
        screen.getByText("1 topic with out-of-order messages or clock jumps.")
    ).toBeInTheDocument();
});

test("a bag with no statistics gives the empty text that names the reprocess", async () => {
    getDataCatalogQueryResults.mockResolvedValue([
        true,
        { columns: [], rows: [], truncated: false },
    ]);
    render(<TopicHealthPanel databaseId="d" assetId="a" />);
    expect(await screen.findByText(TOPIC_HEALTH_EMPTY_TEXT)).toBeInTheDocument();
});

test("a read that fails shows the API's sentence", async () => {
    getDataCatalogQueryResults.mockResolvedValue([
        false,
        { message: "Results expired", blocked: false },
    ]);
    render(<TopicHealthPanel databaseId="d" assetId="a" />);
    expect(await screen.findByText("Results expired")).toBeInTheDocument();
});

test("a failed query shows its error", async () => {
    mockHook.mockReturnValue({
        state: { phase: "failed", error: "The query failed.", warnings: [], canRetry: false },
        start,
        refresh: jest.fn(),
    });
    render(<TopicHealthPanel databaseId="d" assetId="a" />);
    await waitFor(() => expect(screen.getByText("The query failed.")).toBeInTheDocument());
});

test("a truncated document says the list is not complete", async () => {
    getDataCatalogQueryResults.mockResolvedValue([
        true,
        { columns: [], truncated: false, rows: [["/b.mcap", stats([topic()], true)]] },
    ]);
    render(<TopicHealthPanel databaseId="d" assetId="a" />);
    expect(await screen.findByText(/Not every topic or file is listed/)).toBeInTheDocument();
});
