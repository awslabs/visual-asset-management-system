/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The workflows list decides each row's Edit, View and Archive for the row's own database, read
 * from the scoped route listing (`GET /auth/routes/api/allowed?databaseId=`), for a custom role
 * whose policies name one database. The page opened for one database decides Create for it.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import WorkflowsPage from "./WorkflowsPage";
import * as queries from "../api/queries";
import * as APIService from "../../../services/APIService";
import { __resetCache } from "../permissions/useAllowedRoutes";
import { allowedRoutesResponse } from "../permissions/templateRoleRoutes.testdata";

jest.mock("../api/queries", () => ({
    useWorkflows: jest.fn(),
    useWorkflowMutations: jest.fn(() => ({
        archiveWorkflow: { mutateAsync: jest.fn(), isPending: false },
    })),
    useDatabases: jest.fn(() => ({ data: [], isLoading: false, error: null })),
}));
jest.mock("../../../services/APIService", () => ({ fetchAllowedApiRoutes: jest.fn() }));
jest.mock("../executions/ExecuteWorkflowModal", () => ({ __esModule: true, default: () => null }));

const WORKFLOW_ROUTE = "/database/{databaseId}/workflows/{workflowId}";
const READ_ONLY = [
    { path: "/database/{databaseId}/workflows", methods: ["GET"], category: "test" },
    { path: WORKFLOW_ROUTE, methods: ["GET"], category: "test" },
];
const MANAGE = [
    { path: "/database/{databaseId}/workflows", methods: ["GET", "POST"], category: "test" },
    { path: WORKFLOW_ROUTE, methods: ["GET", "PUT", "DELETE"], category: "test" },
];

const workflow = (databaseId: string, workflowId: string, workflowName: string) => ({
    workflowId,
    workflowName,
    databaseId,
    category: "Processing",
    enabled: true,
    archived: false,
    pipelines: [],
});

const renderPage = (databaseId?: string) =>
    render(
        <QueryClientProvider client={new QueryClient()}>
            <MemoryRouter>
                <WorkflowsPage databaseId={databaseId} />
            </MemoryRouter>
        </QueryClientProvider>
    );

const menuFor = async (user: ReturnType<typeof userEvent.setup>, name: string) => {
    screen.getByLabelText(`Actions for ${name}`).focus();
    await user.keyboard("{Enter}");
    const menu = await screen.findByRole("menu");
    const labels = Array.from(menu.querySelectorAll('[role="menuitem"]')).map(
        (item) => item.textContent
    );
    await user.keyboard("{Escape}");
    return labels;
};

describe("WorkflowsPage row actions for a role scoped to one database", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        (APIService.fetchAllowedApiRoutes as jest.Mock).mockImplementation(
            async (scope?: { databaseId?: string }) =>
                allowedRoutesResponse(scope?.databaseId === "db1" ? MANAGE : READ_ONLY)
        );
        (queries.useWorkflows as jest.Mock).mockReturnValue({
            data: {
                pages: [
                    {
                        Items: [
                            workflow("db1", "w1", "Workflow One"),
                            workflow("db2", "w2", "Workflow Two"),
                        ],
                    },
                ],
                pageParams: [undefined],
            },
            isLoading: false,
            error: null,
            fetchNextPage: jest.fn(),
            hasNextPage: false,
            isFetchingNextPage: false,
        });
    });

    it("offers Edit and Archive on the db1 row, and View only on the db2 row", async () => {
        const user = userEvent.setup();
        renderPage();
        await waitFor(() =>
            expect(APIService.fetchAllowedApiRoutes).toHaveBeenCalledWith({ databaseId: "db2" })
        );

        await waitFor(async () => expect(await menuFor(user, "Workflow One")).toContain("Edit"));
        expect(await menuFor(user, "Workflow One")).toContain("Archive");
        await waitFor(async () => expect(await menuFor(user, "Workflow Two")).toContain("View"));
        const other = await menuFor(user, "Workflow Two");
        expect(other).not.toContain("Edit");
        expect(other).not.toContain("Archive");
        expect(screen.queryByText("Create Workflow")).not.toBeInTheDocument();
    });

    it("decides Create for the database the page is opened for", async () => {
        renderPage("db1");
        expect(await screen.findByText("Create Workflow")).toBeInTheDocument();
    });

    it("[control] hides Create on another database's page", async () => {
        renderPage("db2");
        await waitFor(() =>
            expect(APIService.fetchAllowedApiRoutes).toHaveBeenCalledWith({ databaseId: "db2" })
        );
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(screen.queryByText("Create Workflow")).not.toBeInTheDocument();
    });
});
