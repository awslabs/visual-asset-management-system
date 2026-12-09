/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import WorkflowsPage from "./WorkflowsPage";

// Mock the queries module
jest.mock("../api/queries", () => ({
    useWorkflows: jest.fn(),
    useWorkflowMutations: jest.fn(),
    // DatabasePickerDialog (create-in-database picker) calls useDatabases; default to an empty,
    // idle result so the page renders without opening the picker.
    useDatabases: jest.fn(() => ({ data: [], isLoading: false, error: null })),
}));

// Mock useAllowedRoutes
jest.mock("../permissions/useAllowedRoutes", () =>
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    require("../permissions/allowedRoutesMock.testdata").allowedRoutesModuleMock(jest.fn())
);

// Mock useNavigate
const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({
    ...jest.requireActual("react-router-dom"),
    useNavigate: () => mockNavigate,
}));

// Mock the execute dialog
jest.mock("../executions/ExecuteWorkflowModal", () => ({
    __esModule: true,
    default: () => null,
}));

// useWorkflows is now a useInfiniteQuery — the component reads data.pages[].Items plus the
// fetchNextPage/hasNextPage fields. Build that shape from a flat array of workflows.
const infinite = (items: any[]) => ({
    data: { pages: [{ Items: items }], pageParams: [undefined] },
    isLoading: false,
    error: null,
    fetchNextPage: jest.fn(),
    hasNextPage: false,
    isFetchingNextPage: false,
});

describe("WorkflowsPage", () => {
    const mockWorkflows = [
        {
            workflowId: "wf-1",
            workflowName: "Workflow Alpha",
            databaseId: "db1",
            category: "Processing",
            enabled: true,
            archived: false,
            subDashboardUrl: "https://example.com/dashboard",
            specifiedPipelines: [{ pipelineId: "p1" }, { pipelineId: "p2" }],
            executionCount: 42,
        },
        {
            workflowId: "wf-2",
            workflowName: "Workflow Beta",
            databaseId: "db1",
            category: "Analysis",
            enabled: false,
            archived: false,
            specifiedPipelines: [{ pipelineId: "p3" }],
        },
        {
            workflowId: "wf-3",
            workflowName: "Workflow Gamma",
            databaseId: "db1",
            category: null,
            enabled: true,
            archived: false,
            specifiedPipelines: [],
        },
    ];

    let queryClient: QueryClient;

    beforeEach(() => {
        queryClient = new QueryClient({
            defaultOptions: { queries: { retry: false } },
        });
        jest.clearAllMocks();
    });

    it("renders workflows grouped by category", async () => {
        const { useWorkflows, useWorkflowMutations } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");

        useWorkflows.mockReturnValue(infinite(mockWorkflows));

        useWorkflowMutations.mockReturnValue({
            archiveWorkflow: { mutateAsync: jest.fn() },
        });

        useAllowedRoutes.mockReturnValue({
            loading: false,
            can: () => true,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <WorkflowsPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        // Check category headers
        expect(screen.getByText("Processing")).toBeInTheDocument();
        expect(screen.getByText("Analysis")).toBeInTheDocument();
        expect(screen.getByText("Uncategorized")).toBeInTheDocument();

        // Check workflow names
        expect(screen.getByText("Workflow Alpha")).toBeInTheDocument();
        expect(screen.getByText("Workflow Beta")).toBeInTheDocument();
        expect(screen.getByText("Workflow Gamma")).toBeInTheDocument();

        // Execution count from the list response is shown when present (Alpha has 42).
        expect(screen.getByText("Executions: 42")).toBeInTheDocument();
    });

    it("shows Dashboard link with target=_blank when subDashboardUrl is set", async () => {
        const { useWorkflows, useWorkflowMutations } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");

        useWorkflows.mockReturnValue(infinite(mockWorkflows));

        useWorkflowMutations.mockReturnValue({
            archiveWorkflow: { mutateAsync: jest.fn() },
        });

        useAllowedRoutes.mockReturnValue({
            loading: false,
            can: () => true,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <WorkflowsPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        // Workflow Alpha has subDashboardUrl, should show Dashboard link
        const dashboardLinks = screen.getAllByRole("link", { name: /dashboard/i });
        expect(dashboardLinks.length).toBeGreaterThan(0);

        const firstDashboardLink = dashboardLinks[0];
        expect(firstDashboardLink).toHaveAttribute("target", "_blank");
        expect(firstDashboardLink).toHaveAttribute("rel", "noopener noreferrer");
        expect(firstDashboardLink).toHaveAttribute("href", "https://example.com/dashboard");
    });

    it("hides Create button when POST permission is denied", async () => {
        const { useWorkflows, useWorkflowMutations } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");

        useWorkflows.mockReturnValue(infinite(mockWorkflows));

        useWorkflowMutations.mockReturnValue({
            archiveWorkflow: { mutateAsync: jest.fn() },
        });

        useAllowedRoutes.mockReturnValue({
            loading: false,
            can: () => false,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <WorkflowsPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        // Create button should not be present
        expect(screen.queryByRole("button", { name: /create/i })).not.toBeInTheDocument();
    });

    it("navigates to executions page with aligned params on 'View Executions'", async () => {
        const { useWorkflows, useWorkflowMutations } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");

        useWorkflows.mockReturnValue(infinite(mockWorkflows));

        useWorkflowMutations.mockReturnValue({
            archiveWorkflow: { mutateAsync: jest.fn() },
        });

        useAllowedRoutes.mockReturnValue({
            loading: false,
            can: () => true,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <WorkflowsPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        // Open the first workflow card's actions menu via its three-dot button.
        const actionsButton = screen.getByRole("button", { name: "Actions for Workflow Alpha" });
        await userEvent.click(actionsButton);

        // Click "View Executions" in the actions menu
        await waitFor(() => {
            const viewExecutionsButton = screen.getByText("View Executions");
            expect(viewExecutionsButton).toBeInTheDocument();
        });

        const viewExecutionsButton = screen.getByText("View Executions");
        await userEvent.click(viewExecutionsButton);

        // Check navigate was called with the correct params
        await waitFor(() => {
            expect(mockNavigate).toHaveBeenCalledWith(
                "/executions?workflowId=wf-1&workflowDatabaseId=db1"
            );
        });
    });

    it("hides 'View Executions' when the execution-list route is not allowed", async () => {
        const { useWorkflows, useWorkflowMutations } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");

        useWorkflows.mockReturnValue(infinite(mockWorkflows));
        useWorkflowMutations.mockReturnValue({ archiveWorkflow: { mutateAsync: jest.fn() } });
        useAllowedRoutes.mockReturnValue({
            loading: false,
            can: (_method: string, path: string) => path !== "/workflows/executions",
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <WorkflowsPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        await userEvent.click(screen.getByRole("button", { name: "Actions for Workflow Alpha" }));

        await waitFor(() => {
            expect(screen.getByText("Edit")).toBeInTheDocument();
        });
        expect(screen.queryByText("View Executions")).not.toBeInTheDocument();
    });

    const WORKFLOW_ARCHIVE_REASON =
        "System workflows are managed by the deployment and cannot be archived.";

    const renderSystemWorkflow = (can: (method: string, route: string) => boolean) => {
        const { useWorkflows, useWorkflowMutations } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useWorkflows.mockReturnValue(
            infinite([
                {
                    workflowId: "system-sample",
                    workflowName: "System Sample",
                    databaseId: "GLOBAL",
                    category: "SYSTEM - Sample",
                    enabled: true,
                    archived: false,
                    isSystem: true,
                    specifiedPipelines: [{ pipelineId: "system-sample" }],
                },
            ])
        );
        const mutateAsync = jest.fn();
        useWorkflowMutations.mockReturnValue({ archiveWorkflow: { mutateAsync } });
        useAllowedRoutes.mockReturnValue({ loading: false, can });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <WorkflowsPage />
                </MemoryRouter>
            </QueryClientProvider>
        );
        return { mutateAsync };
    };

    it("marks a system workflow, offers View instead of Edit, and lists Archive disabled with its reason", async () => {
        renderSystemWorkflow(() => true);

        expect(screen.getByText("System")).toBeInTheDocument();
        await userEvent.click(screen.getByRole("button", { name: "Actions for System Sample" }));
        await screen.findByRole("menu");
        expect(screen.queryByRole("menuitem", { name: "Edit" })).not.toBeInTheDocument();
        expect(screen.getByRole("menuitem", { name: "View" })).toBeInTheDocument();
        expect(screen.getByRole("menuitem", { name: "Execute" })).toBeInTheDocument();
        const archive = screen.getByRole("menuitem", { name: "Archive" });
        expect(archive).toHaveAttribute("aria-disabled", "true");
        expect(archive).toHaveAttribute("aria-description", WORKFLOW_ARCHIVE_REASON);
    });

    it("does nothing when a system workflow's disabled Archive is chosen", async () => {
        const user = userEvent.setup();
        const { mutateAsync } = renderSystemWorkflow(() => true);

        await user.click(screen.getByRole("button", { name: "Actions for System Sample" }));
        await screen.findByRole("menu");
        await user.click(screen.getByRole("menuitem", { name: "Archive" }));
        expect(screen.queryByText("Archive System Sample")).not.toBeInTheDocument();
        expect(mutateAsync).not.toHaveBeenCalled();
    });

    it("hides a system workflow's Archive from a role that may not archive", async () => {
        // The route check comes first: a role refused the route is not told about the system rule.
        renderSystemWorkflow(
            (method, route) =>
                !(method === "DELETE" && route === "/database/{databaseId}/workflows/{workflowId}")
        );

        await userEvent.click(screen.getByRole("button", { name: "Actions for System Sample" }));
        await screen.findByRole("menu");
        expect(screen.queryByRole("menuitem", { name: "Archive" })).not.toBeInTheDocument();
        expect(screen.getByRole("menuitem", { name: "View" })).toBeInTheDocument();
    });

    const renderOrdinaryWorkflow = (can: (method: string, route: string) => boolean) => {
        const { useWorkflows, useWorkflowMutations } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useWorkflows.mockReturnValue(
            infinite([
                {
                    workflowId: "mine",
                    workflowName: "Mine",
                    databaseId: "db1",
                    category: "Processing",
                    enabled: true,
                    archived: false,
                    specifiedPipelines: [],
                },
            ])
        );
        useWorkflowMutations.mockReturnValue({ archiveWorkflow: { mutateAsync: jest.fn() } });
        useAllowedRoutes.mockReturnValue({ loading: false, can });
        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <WorkflowsPage />
                </MemoryRouter>
            </QueryClientProvider>
        );
    };
    const WORKFLOW_ROUTE = "/database/{databaseId}/workflows/{workflowId}";

    it("offers View on an ordinary workflow to a role that may read but not update it (#1176)", async () => {
        renderOrdinaryWorkflow((method, route) => !(method === "PUT" && route === WORKFLOW_ROUTE));
        await userEvent.click(screen.getByRole("button", { name: "Actions for Mine" }));
        await screen.findByRole("menu");
        expect(screen.queryByRole("menuitem", { name: "Edit" })).not.toBeInTheDocument();
        expect(screen.getByRole("menuitem", { name: "View" })).toBeInTheDocument();
    });

    it("offers Edit, not View, to a role that may update the workflow", async () => {
        renderOrdinaryWorkflow(() => true);
        await userEvent.click(screen.getByRole("button", { name: "Actions for Mine" }));
        await screen.findByRole("menu");
        expect(screen.getByRole("menuitem", { name: "Edit" })).toBeInTheDocument();
        expect(screen.queryByRole("menuitem", { name: "View" })).not.toBeInTheDocument();
    });

    it("offers neither to a role that may not read the workflow", async () => {
        renderOrdinaryWorkflow((_method, route) => route !== WORKFLOW_ROUTE);
        await userEvent.click(screen.getByRole("button", { name: "Actions for Mine" }));
        await screen.findByRole("menu");
        expect(screen.queryByRole("menuitem", { name: "Edit" })).not.toBeInTheDocument();
        expect(screen.queryByRole("menuitem", { name: "View" })).not.toBeInTheDocument();
    });

    it("explains why a disabled workflow's Execute action is unavailable", async () => {
        const { useWorkflows, useWorkflowMutations } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useWorkflows.mockReturnValue(infinite(mockWorkflows));
        useWorkflowMutations.mockReturnValue({ archiveWorkflow: { mutateAsync: jest.fn() } });
        useAllowedRoutes.mockReturnValue({ loading: false, can: () => true });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <WorkflowsPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        // Workflow Beta is disabled.
        await userEvent.click(screen.getByRole("button", { name: "Actions for Workflow Beta" }));
        await screen.findByRole("menu");
        const execute = screen.getByRole("menuitem", { name: "Execute" });
        expect(execute).toHaveAttribute("aria-disabled", "true");
        expect(execute).toHaveAttribute(
            "aria-description",
            "Disabled workflows cannot be executed"
        );
        expect(screen.queryByText("System")).not.toBeInTheDocument();
        expect(screen.queryByRole("menuitem", { name: "View" })).not.toBeInTheDocument();
        // Control: an ordinary workflow's Archive is offered as before.
        const archive = screen.getByRole("menuitem", { name: "Archive" });
        expect(archive).not.toHaveAttribute("aria-disabled");
        expect(archive).not.toHaveAttribute("aria-description");
    });

    const renderPage = () => {
        const { useWorkflows, useWorkflowMutations } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useWorkflows.mockReturnValue(infinite(mockWorkflows));
        useWorkflowMutations.mockReturnValue({ archiveWorkflow: { mutateAsync: jest.fn() } });
        useAllowedRoutes.mockReturnValue({ loading: false, can: () => true });
        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <WorkflowsPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );
    };

    it("draws the row actions button as an icon and opens its menu by click and by keyboard", async () => {
        renderPage();
        const button = screen.getByRole("button", { name: "Actions for Workflow Alpha" });
        // An SVG icon, not a text glyph that renders blank without a font carrying it.
        expect(button.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
        expect(button.textContent).toBe("");

        const user = userEvent.setup();
        await user.click(button);
        expect(await screen.findByRole("menu")).toBeInTheDocument();
        await user.keyboard("{Escape}");
        await waitFor(() => expect(screen.queryByRole("menu")).not.toBeInTheDocument());
        expect(button).toHaveFocus();

        await user.keyboard("{Enter}");
        expect(await screen.findByRole("menu")).toBeInTheDocument();
        expect(screen.getByRole("menuitem", { name: "Edit" })).toBeInTheDocument();
    });

    it("shows a placeholder in the search box", () => {
        renderPage();
        expect(screen.getByRole("textbox", { name: "Search" })).toHaveAttribute(
            "placeholder",
            "Search workflows"
        );
    });
});

/**
 * Trigger counts and the trigger facet.
 *
 * The list has to answer "will this workflow fire on its own?" at a glance. A raw count cannot: a
 * workflow with two triggers that are both switched off looks identical to one with two live
 * triggers, and that is exactly the state behind "why did nothing run?".
 */
describe("WorkflowsPage trigger counts", () => {
    let queryClient: QueryClient;

    const wf = (over: any) => ({
        workflowId: "wf-x",
        workflowName: "WF X",
        databaseId: "db1",
        category: "Processing",
        enabled: true,
        archived: false,
        specifiedPipelines: [],
        ...over,
    });

    const renderWith = (items: any[]) => {
        const { useWorkflows, useWorkflowMutations } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useWorkflows.mockReturnValue(infinite(items));
        useWorkflowMutations.mockReturnValue({ archiveWorkflow: { mutateAsync: jest.fn() } });
        useAllowedRoutes.mockReturnValue({ loading: false, can: () => true });
        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <WorkflowsPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );
    };

    beforeEach(() => {
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        jest.clearAllMocks();
    });

    it("shows the trigger count", () => {
        renderWith([wf({ triggerCount: 3, triggersEnabledCount: 3 })]);
        expect(screen.getByText(/Triggers: 3/)).toBeInTheDocument();
        // Nothing is off, so no qualifier is added.
        expect(screen.queryByText(/on\)/)).not.toBeInTheDocument();
    });

    it("flags a partly-disabled trigger set", () => {
        renderWith([wf({ triggerCount: 3, triggersEnabledCount: 1 })]);
        expect(screen.getByText(/Triggers: 3/)).toBeInTheDocument();
        expect(screen.getByText(/\(1 on\)/)).toBeInTheDocument();
    });

    it("shows zero rather than omitting the label", () => {
        // Absent would be ambiguous with "the backend did not report counts".
        renderWith([wf({ triggerCount: 0, triggersEnabledCount: 0 })]);
        expect(screen.getByText(/Triggers: 0/)).toBeInTheDocument();
    });

    it("omits the row label entirely when the backend reported no counts", () => {
        // Scoped to the row's "Triggers: <n>" text — the facet select also renders the word
        // "Triggers" (as its aria-label and its "Triggers: All" option), which is always present.
        renderWith([wf({})]);
        expect(screen.queryByText(/Triggers: \d/)).not.toBeInTheDocument();
    });

    it("treats a response with only a total as fully enabled", () => {
        // Defensive: a count without the enabled split must not render as "all off".
        renderWith([wf({ triggerCount: 2 })]);
        expect(screen.getByText(/Triggers: 2/)).toBeInTheDocument();
        expect(screen.queryByText(/on\)/)).not.toBeInTheDocument();
    });

    it("offers a Triggers filter facet", () => {
        renderWith([wf({ triggerCount: 1, triggersEnabledCount: 1 })]);
        const facet = screen.getByLabelText("Triggers");
        const values = Array.from(facet.querySelectorAll("option")).map((o) =>
            o.getAttribute("value")
        );
        expect(values).toEqual(expect.arrayContaining(["", "enabled", "disabled", "none"]));
    });

    it("filters to workflows with an enabled trigger", async () => {
        renderWith([
            wf({
                workflowId: "wf-live",
                workflowName: "Live",
                triggerCount: 1,
                triggersEnabledCount: 1,
            }),
            wf({
                workflowId: "wf-off",
                workflowName: "AllOff",
                triggerCount: 2,
                triggersEnabledCount: 0,
            }),
            wf({
                workflowId: "wf-none",
                workflowName: "NoTriggers",
                triggerCount: 0,
                triggersEnabledCount: 0,
            }),
        ]);
        await userEvent.selectOptions(screen.getByLabelText("Triggers"), "enabled");
        expect(screen.getByText("Live")).toBeInTheDocument();
        expect(screen.queryByText("AllOff")).not.toBeInTheDocument();
        expect(screen.queryByText("NoTriggers")).not.toBeInTheDocument();
    });

    it("filters to workflows whose triggers are all off", async () => {
        renderWith([
            wf({
                workflowId: "wf-live",
                workflowName: "Live",
                triggerCount: 1,
                triggersEnabledCount: 1,
            }),
            wf({
                workflowId: "wf-off",
                workflowName: "AllOff",
                triggerCount: 2,
                triggersEnabledCount: 0,
            }),
            wf({
                workflowId: "wf-none",
                workflowName: "NoTriggers",
                triggerCount: 0,
                triggersEnabledCount: 0,
            }),
        ]);
        await userEvent.selectOptions(screen.getByLabelText("Triggers"), "disabled");
        // "All off" means triggers EXIST but none fire — a workflow with no triggers is a different
        // state and must not be swept in.
        expect(screen.getByText("AllOff")).toBeInTheDocument();
        expect(screen.queryByText("Live")).not.toBeInTheDocument();
        expect(screen.queryByText("NoTriggers")).not.toBeInTheDocument();
    });

    it("filters to workflows with no triggers", async () => {
        renderWith([
            wf({
                workflowId: "wf-live",
                workflowName: "Live",
                triggerCount: 1,
                triggersEnabledCount: 1,
            }),
            wf({
                workflowId: "wf-none",
                workflowName: "NoTriggers",
                triggerCount: 0,
                triggersEnabledCount: 0,
            }),
        ]);
        await userEvent.selectOptions(screen.getByLabelText("Triggers"), "none");
        expect(screen.getByText("NoTriggers")).toBeInTheDocument();
        expect(screen.queryByText("Live")).not.toBeInTheDocument();
    });

    it("keeps a workflow whose counts are unknown rather than hiding it", async () => {
        // The counts are best-effort server-side; a read failure must not make a workflow vanish
        // from a filtered list.
        renderWith([
            wf({ workflowId: "wf-unknown", workflowName: "Unknown" }),
            wf({
                workflowId: "wf-none",
                workflowName: "NoTriggers",
                triggerCount: 0,
                triggersEnabledCount: 0,
            }),
        ]);
        await userEvent.selectOptions(screen.getByLabelText("Triggers"), "enabled");
        expect(screen.getByText("Unknown")).toBeInTheDocument();
        expect(screen.queryByText("NoTriggers")).not.toBeInTheDocument();
    });
});
