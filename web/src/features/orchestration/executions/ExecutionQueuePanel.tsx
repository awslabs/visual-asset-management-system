/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { useQuery } from "@tanstack/react-query";
import { getExecutionQueueStatus } from "../api/executions";
import type { ExecutionQueueStatus } from "../types";
import { useAllowedRoutes } from "../permissions/useAllowedRoutes";

/** The queue status route the panel reads; the API decides whether this user may read it. */
export const EXECUTION_QUEUE_ROUTE = "/workflows/executions/queue";

/**
 * The workflow execution queue's figures per lane (#3000), on the global Executions board. Shown only when the
 * API's route decision allows the queue status route and the deployment runs the queue; the API still decides
 * the read itself. Refreshes every 15 s while visible. A failed read hides the panel; the board is unaffected.
 */
const ExecutionQueuePanel: React.FC = () => {
    const { can } = useAllowedRoutes();
    const allowed = can("GET", EXECUTION_QUEUE_ROUTE);
    const { data } = useQuery({
        queryKey: ["executionQueueStatus"],
        queryFn: async (): Promise<ExecutionQueueStatus | null> => {
            const [ok, body] = await getExecutionQueueStatus();
            return ok && typeof body === "object" ? body : null;
        },
        enabled: allowed,
        refetchInterval: 15000,
    });
    if (!allowed || !data || !data.enabled) return null;
    return (
        <section
            aria-label="Workflow execution queue"
            className="orch-outline flex flex-wrap gap-4 p-3 text-sm bg-surface-secondary rounded"
        >
            {(data.lanes || []).map((lane) => (
                <div key={lane.lane} data-testid={`queue-lane-${lane.lane}`}>
                    <span className="font-medium">
                        {lane.lane === "system" ? "System runs" : "User runs"}:
                    </span>{" "}
                    {lane.inFlight} running
                    {lane.maxInFlight ? ` of ${lane.maxInFlight}` : ""}, {lane.queued} queued
                    {lane.queued > 0 ? `, oldest waiting ${lane.oldestQueuedAgeSeconds} s` : ""}
                </div>
            ))}
        </section>
    );
};

export default ExecutionQueuePanel;
