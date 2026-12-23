/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #3000: the queue panel shows the per-lane figures only when the API's route decision allows the queue status
 * route and the deployment runs the queue. Without the route it never calls the API.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import ExecutionQueuePanel, { EXECUTION_QUEUE_ROUTE } from "./ExecutionQueuePanel";
import { getExecutionQueueStatus } from "../api/executions";
import { useAllowedRoutes } from "../permissions/useAllowedRoutes";

jest.mock("../permissions/useAllowedRoutes", () => ({ useAllowedRoutes: jest.fn() }));
jest.mock("../api/executions", () => ({ getExecutionQueueStatus: jest.fn() }));

const ON = {
    enabled: true,
    lanes: [
        {
            lane: "user",
            inFlight: 5,
            queued: 7,
            oldestQueuedAgeSeconds: 42,
            maxInFlight: 5,
            maxQueued: 5000,
        },
        {
            lane: "system",
            inFlight: 0,
            queued: 0,
            oldestQueuedAgeSeconds: 0,
            maxInFlight: 0,
            maxQueued: 5000,
        },
    ],
};

const renderPanel = () =>
    render(
        <QueryClientProvider
            client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
        >
            <ExecutionQueuePanel />
        </QueryClientProvider>
    );

describe("ExecutionQueuePanel", () => {
    beforeEach(() => jest.clearAllMocks());

    it("shows each lane when the API allows the route", async () => {
        (useAllowedRoutes as jest.Mock).mockReturnValue({
            can: (method: string, path: string) =>
                method === "GET" && path === EXECUTION_QUEUE_ROUTE,
        });
        (getExecutionQueueStatus as jest.Mock).mockResolvedValue([true, ON]);
        renderPanel();
        await waitFor(() =>
            expect(screen.getByTestId("queue-lane-user")).toHaveTextContent(
                "User runs: 5 running of 5, 7 queued, oldest waiting 42 s"
            )
        );
        expect(screen.getByTestId("queue-lane-system")).toHaveTextContent(
            "System runs: 0 running, 0 queued"
        );
    });

    it("renders nothing and reads nothing without the route", () => {
        (useAllowedRoutes as jest.Mock).mockReturnValue({ can: () => false });
        const { container } = renderPanel();
        expect(container).toBeEmptyDOMElement();
        expect(getExecutionQueueStatus).not.toHaveBeenCalled();
    });

    it("renders nothing when the queue is off or the read fails", async () => {
        (useAllowedRoutes as jest.Mock).mockReturnValue({ can: () => true });
        (getExecutionQueueStatus as jest.Mock).mockResolvedValue([
            true,
            { enabled: false, lanes: [] },
        ]);
        const { container } = renderPanel();
        await waitFor(() => expect(getExecutionQueueStatus).toHaveBeenCalled());
        expect(container).toBeEmptyDOMElement();
    });
});
