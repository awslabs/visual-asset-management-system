/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AutomationActions from "./AutomationActions";
import { CHUNK_RELOAD_GUARD_KEY } from "../../../utils/chunkLoadRecovery";

// The execute modal's chunk keeps failing to download (#2207), and an automatic reload has already
// happened moments ago, so the guard stops another one. The failure must then end inside this
// action, with a Reload to offer, leaving the rest of the file manager on screen. The modal used to
// be a bare `lazy` under `Suspense fallback={null}`: the rejected import was thrown during render
// with nothing to catch it below the file manager's own boundary, which replaced the whole file
// manager with its error.
//
// One test to a file: Jest caches a module once its factory returns, and `lazy` keeps the first
// result it resolves, so a chunk that never loads can be set up for a single test only.

jest.mock("../../../utils/chunkLoadRecovery", () => ({
    ...jest.requireActual("../../../utils/chunkLoadRecovery"),
    reloadPage: jest.fn(),
}));

// A module whose factory throws is not cached by Jest, so each import() of it runs the factory
// again. A count that outlasts the retries stands in for a chunk that never downloads.
let mockChunkFailures = 0;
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

describe("AutomationActions when the execute modal's chunk keeps failing to download", () => {
    let consoleWarn: jest.SpyInstance;
    let consoleError: jest.SpyInstance;

    beforeEach(() => {
        consoleWarn = jest.spyOn(console, "warn").mockImplementation(() => {});
        consoleError = jest.spyOn(console, "error").mockImplementation(() => {});
    });

    afterEach(() => {
        mockChunkFailures = 0;
        window.sessionStorage.removeItem(CHUNK_RELOAD_GUARD_KEY);
        consoleWarn.mockRestore();
        consoleError.mockRestore();
    });

    it("keeps the Automation group and says the modal could not be downloaded, with Reload", async () => {
        window.sessionStorage.setItem(CHUNK_RELOAD_GUARD_KEY, String(Date.now()));
        mockChunkFailures = 1000;

        render(<AutomationActions databaseId="db1" assetId="a1" inputFiles={FILE} />);
        await userEvent.click(screen.getByRole("button", { name: /automation/i }));
        await userEvent.click(await screen.findByText("Execute Workflow"));

        expect(
            await screen.findByText("Execute Workflow could not be downloaded", undefined, {
                timeout: 4000,
            })
        ).toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Reload" })).toBeInTheDocument();
        expect(screen.queryByTestId("execute-modal")).not.toBeInTheDocument();
        // The failure stayed inside this action: the group that launched it is still on the toolbar.
        expect(screen.getByRole("button", { name: /automation/i })).toBeInTheDocument();
        // No further automatic reload: the guard is what keeps a persistent failure from looping.
        expect(window.sessionStorage.getItem(CHUNK_RELOAD_GUARD_KEY)).not.toBeNull();
    });
});
