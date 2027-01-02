/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #3000: a QUEUED execution (waiting for a slot of the workflow execution queue) is shown as queued, keeps the
 * lists and the details page polling, and offers Abort when the API allows the abort route. The API still
 * decides every abort; the menu only shows or hides the entry from the route decision it is handed.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import StatusBadge from "../components/StatusBadge";
import { computeRefetchInterval, computeListRefetchInterval } from "../api/queries";
import { executionDuration } from "./executionDuration";

describe("QUEUED executions", () => {
    it("renders the queued badge", () => {
        render(<StatusBadge status="QUEUED" />);
        expect(screen.getByText("Queued")).toBeInTheDocument();
    });

    it("keeps polling while a run is queued", () => {
        expect(computeRefetchInterval([{ executionStatus: "QUEUED" }])).toBe(5000);
        expect(computeListRefetchInterval([{ executionStatus: "QUEUED" }], 2)).toBe(10000);
        expect(computeRefetchInterval([{ executionStatus: "SKIPPED" }])).toBe(false);
    });

    // Lane L D4: the Duration column of a queued run shows its wait, not "In progress".
    it("shows how long a queued run has waited in the Duration column", () => {
        const now = new Date("2026-12-23T10:02:05Z").getTime();
        expect(
            executionDuration(
                {
                    executionStatus: "QUEUED",
                    executionStartDate: "2026-12-23T10:00:00Z",
                    queuedAt: "2026-12-23T10:00:00Z",
                },
                now
            )
        ).toBe("Queued 2m 5s");
        expect(executionDuration({ executionStatus: "QUEUED" }, now)).toBe("Queued");
        expect(
            executionDuration(
                { executionStatus: "RUNNING", executionStartDate: "2026-12-23T10:00:00Z" },
                now
            )
        ).toBe("In progress");
        expect(
            executionDuration({
                executionStatus: "SUCCEEDED",
                executionStartDate: "2026-12-23T10:00:00Z",
                executionStopDate: "2026-12-23T11:05:00Z",
            })
        ).toBe("1h 5m");
        expect(executionDuration({ executionStatus: "RUNNING" })).toBe("—");
    });
});
