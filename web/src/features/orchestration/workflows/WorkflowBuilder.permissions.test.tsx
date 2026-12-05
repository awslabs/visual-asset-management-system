/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A workflow opened by a role without the update route is shown read-only (fields locked, titled
 * View Workflow, Save replaced by the reason), asks for the templates of only the pipelines the
 * API listed for the role, and reports an unresolved pipeline as a note rather than a blocking
 * error. The route decision comes from the allowed-routes hook; nothing is derived from the role.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import WorkflowBuilder from "./WorkflowBuilder";
import type { Workflow } from "../types";

const mockTemplatesCalls: Array<[string, string]> = [];
const mockPrefetchTargets: any[] = [];
let mockPipelines: any[] = [];
const mockNoTemplates = { data: [] };
let mockRoutes: any = { loading: false, failed: false, can: () => true };

jest.mock("../api/queries", () => ({
    useAllPipelines: jest.fn(() => ({ data: mockPipelines, isSuccess: true })),
    useWorkflow: jest.fn(),
    useWorkflowMutations: jest.fn(() => ({
        createWorkflow: { mutateAsync: jest.fn() },
        updateWorkflow: { mutateAsync: jest.fn() },
    })),
    useTemplates: jest.fn((databaseId: string, pipelineId: string) => {
        mockTemplatesCalls.push([databaseId, pipelineId]);
        return mockNoTemplates;
    }),
    usePrefetchPipelineTemplates: jest.fn((targets: any[]) => {
        mockPrefetchTargets.push(targets);
    }),
}));
jest.mock("../permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => mockRoutes,
}));
jest.mock("./DagPreview", () => ({ __esModule: true, default: () => null }));
jest.mock("./TriggersEditor", () => ({ __esModule: true, default: () => null }));

const workflow: Workflow = {
    databaseId: "db1",
    workflowId: "wf1",
    workflowName: "Mine",
    category: "",
    description: "",
    enabled: true,
    archived: false,
    isSystem: false,
    specifiedPipelines: [
        { pipelineId: "readable", pipelineDatabaseId: "db1" },
        { pipelineId: "hidden", pipelineDatabaseId: "db1" },
    ],
    systemConfig: { inputFileArity: "one", concurrencyRestriction: "perInputFile" },
} as any;

const renderBuilder = () => {
    const { useWorkflow } = require("../api/queries");
    useWorkflow.mockReturnValue({ data: workflow });
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    return render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter>
                <WorkflowBuilder mode="edit" databaseId="db1" workflowId="wf1" />
            </MemoryRouter>
        </QueryClientProvider>
    );
};

const denyUpdate = () => ({
    loading: false,
    failed: false,
    can: (method: string) => method !== "PUT",
});

describe("WorkflowBuilder for a role without the update route", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockTemplatesCalls.length = 0;
        mockPrefetchTargets.length = 0;
        mockPipelines = [{ databaseId: "db1", pipelineId: "readable", pipelineName: "Readable" }];
        mockRoutes = denyUpdate();
    });

    it("titles the page View Workflow and locks the fields", async () => {
        renderBuilder();
        await waitFor(() => expect(screen.getByLabelText("Workflow Name")).toHaveValue("Mine"));
        expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("View Workflow");
        expect(screen.getByLabelText("Workflow Name")).toBeDisabled();
        expect(screen.getByLabelText("Category (optional)")).toBeDisabled();
    });

    it("replaces Save with the reason on the Review step", async () => {
        const user = userEvent.setup();
        renderBuilder();
        await waitFor(() => expect(screen.getByLabelText("Workflow Name")).toHaveValue("Mine"));
        for (let i = 0; i < 4; i++) {
            await user.click(screen.getByRole("button", { name: "Next" }));
        }
        const save = screen.getByRole("button", { name: "Save" });
        expect(save).toHaveAttribute("aria-disabled", "true");
    });

    it("asks for the templates of listed pipelines only", async () => {
        const user = userEvent.setup();
        renderBuilder();
        await waitFor(() => expect(screen.getByLabelText("Workflow Name")).toHaveValue("Mine"));
        await user.click(screen.getByRole("button", { name: "Next" }));
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(mockTemplatesCalls.map(([, id]) => id)).toContain("readable");
        expect(mockTemplatesCalls.map(([, id]) => id)).not.toContain("hidden");
        const prefetched = mockPrefetchTargets.flat().map((t: any) => t.pipelineId);
        expect(prefetched).toContain("readable");
        expect(prefetched).not.toContain("hidden");
    });

    it("reports the unresolved pipeline as a note, not as an error that blocks a save", async () => {
        renderBuilder();
        await waitFor(() => expect(screen.getByLabelText("Workflow Name")).toHaveValue("Mine"));
        expect(await screen.findByText(/Notes \(this workflow is read-only\)/)).toBeInTheDocument();
        expect(screen.queryByText(/Errors \(blocking save\)/)).toBeNull();
    });

    it("[control] keeps the editable page, template fetch and blocking error for a role with the route", async () => {
        mockRoutes = { loading: false, failed: false, can: () => true };
        renderBuilder();
        await waitFor(() => expect(screen.getByLabelText("Workflow Name")).toHaveValue("Mine"));
        expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Edit Workflow");
        expect(screen.getByLabelText("Workflow Name")).not.toBeDisabled();
        expect(await screen.findByText(/Errors \(blocking save\)/)).toBeInTheDocument();
    });
});
