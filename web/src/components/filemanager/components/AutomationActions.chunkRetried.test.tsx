/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AutomationActions from "./AutomationActions";

// The execute modal's chunk fails to download once, as after a deployment replaced the hashed file
// or the connection dropped (#2207). It is loaded the way a route page is, so the import is retried
// in place and the modal opens on the second attempt, with no reload and no error.
//
// One test to a file: Jest caches a module once its factory returns, and `lazy` keeps the first
// result it resolves, so the failing chunk can be set up for a single test only.

// The Execute Workflow item follows the role's execute route (#1037); these tests are about the
// modal's chunk, so the route check answers that the role may run workflows.
jest.mock("../../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, failed: false, can: () => true }),
}));

jest.mock("../../../utils/chunkLoadRecovery", () => ({
    ...jest.requireActual("../../../utils/chunkLoadRecovery"),
    reloadPage: jest.fn(),
}));

// A module whose factory throws is not cached by Jest, so each import() of it runs the factory
// again; a count of failures stands in for a chunk that fails a set number of times.
let mockChunkFailures = 1;
jest.mock("../../../features/orchestration/executions/ExecuteWorkflowModal", () => {
    if (mockChunkFailures > 0) {
        mockChunkFailures -= 1;
        throw new TypeError(
            "Failed to fetch dynamically imported module: http://localhost/assets/ExecuteWorkflowModal-abc123.js"
        );
    }
    return {
        __esModule: true,
        default: () => <div data-testid="execute-modal" />,
    };
});

const FILE = [{ databaseId: "db1", assetId: "a1", relativeFileKey: "/pump.glb" }];

describe("AutomationActions when the execute modal's chunk fails to download once", () => {
    let consoleWarn: jest.SpyInstance;
    let consoleError: jest.SpyInstance;

    beforeEach(() => {
        consoleWarn = jest.spyOn(console, "warn").mockImplementation(() => {});
        consoleError = jest.spyOn(console, "error").mockImplementation(() => {});
    });

    afterEach(() => {
        consoleWarn.mockRestore();
        consoleError.mockRestore();
    });

    it("retries the download and opens the modal", async () => {
        render(<AutomationActions databaseId="db1" assetId="a1" inputFiles={FILE} />);
        await userEvent.click(screen.getByRole("button", { name: /automation/i }));
        await userEvent.click(await screen.findByText("Execute Workflow"));

        // The retry waits CHUNK_RETRY_DELAY_MS on real timers before the second import.
        expect(
            await screen.findByTestId("execute-modal", undefined, { timeout: 4000 })
        ).toBeInTheDocument();
        expect(screen.queryByText(/could not be downloaded/i)).not.toBeInTheDocument();
    });
});
