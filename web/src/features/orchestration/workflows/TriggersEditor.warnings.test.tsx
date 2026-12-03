/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** A trigger save the API accepts with `warnings` (a stale default template) must surface them. */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import TriggersEditor from "./TriggersEditor";
import type { WorkflowTrigger } from "../types";

const mockToast = {
    success: jest.fn(),
    warning: jest.fn(),
    error: jest.fn(),
    info: jest.fn(),
};

jest.mock("../components/ToastProvider", () => ({
    useToast: () => mockToast,
    toastErrorMessage: (_e: unknown, fallback: string) => fallback,
}));

jest.mock("../api/queries", () => ({
    useTriggers: jest.fn(),
    useTemplates: jest.fn(() => ({ data: [], isLoading: false })),
}));

jest.mock("../api/workflows", () => ({
    setTrigger: jest.fn(),
    deleteTrigger: jest.fn(),
}));

jest.mock("../permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, can: () => true }),
}));

const stored = {
    triggerType: "fileUpload",
    triggerBaseType: "fileUpload",
    triggerId: "",
    enabled: true,
    defaultTemplateIds: { "db1:p1": "gone-1" },
} as unknown as WorkflowTrigger;

const renderEditor = () => {
    const { useTriggers } = require("../api/queries");
    useTriggers.mockReturnValue({ data: [stored], isLoading: false });
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    render(
        <QueryClientProvider client={queryClient}>
            <TriggersEditor
                databaseId="db1"
                workflowId="wf-1"
                pipelineRefs={[{ pipelineId: "p1", pipelineDatabaseId: "db1" }]}
            />
        </QueryClientProvider>
    );
};

const editAndSave = async () => {
    await userEvent.click(await screen.findByRole("button", { name: /edit trigger/i }));
    await userEvent.click(await screen.findByRole("button", { name: /^save$/i }));
};

describe("TriggersEditor save warnings", () => {
    beforeEach(() => jest.clearAllMocks());

    it("shows the API warnings and keeps the stale template id on an unchanged save", async () => {
        const { setTrigger } = require("../api/workflows");
        setTrigger.mockResolvedValue([
            true,
            { warnings: ["The trigger's default template 'gone-1' no longer exists."] },
        ]);
        renderEditor();

        await editAndSave();

        await waitFor(() => expect(mockToast.warning).toHaveBeenCalled());
        expect(mockToast.warning.mock.calls[0][1].description).toContain("gone-1");
        expect(mockToast.success).not.toHaveBeenCalled();
        expect(setTrigger.mock.calls[0][3].defaultTemplateIds).toEqual({ "db1:p1": "gone-1" });
    });

    it("confirms with a success toast when the API returns no warnings", async () => {
        const { setTrigger } = require("../api/workflows");
        setTrigger.mockResolvedValue([true, {}]);
        renderEditor();

        await editAndSave();

        await waitFor(() => expect(mockToast.success).toHaveBeenCalled());
        expect(mockToast.warning).not.toHaveBeenCalled();
    });
});
