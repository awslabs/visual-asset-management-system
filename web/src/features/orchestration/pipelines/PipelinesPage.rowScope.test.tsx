/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The pipelines list decides each row's Edit and Archive for the row's own database, read from the
 * scoped route listing (`GET /auth/routes/api/allowed?databaseId=`), for a custom role whose
 * policies name one database. The page opened for one database decides Create for that database.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import PipelinesPage from "./PipelinesPage";
import * as queries from "../api/queries";
import * as APIService from "../../../services/APIService";
import { __resetCache } from "../permissions/useAllowedRoutes";
import { allowedRoutesResponse } from "../permissions/templateRoleRoutes.testdata";

jest.mock("../api/queries", () => ({
    usePipelines: jest.fn(),
    useArchivePipeline: jest.fn(() => ({ mutateAsync: jest.fn(), isPending: false })),
    useDatabases: jest.fn(() => ({ data: [], isLoading: false, error: null })),
}));
jest.mock("../../../services/APIService", () => ({ fetchAllowedApiRoutes: jest.fn() }));
jest.mock("../../../services/appCache", () => ({
    appCache: { getItem: jest.fn(() => ({ featuresEnabled: [] })) },
}));

const PIPELINE_ROUTE = "/database/{databaseId}/pipelines/{pipelineId}";
const LIST_ONLY = [
    { path: "/database/{databaseId}/pipelines", methods: ["GET"], category: "test" },
    { path: PIPELINE_ROUTE, methods: ["GET"], category: "test" },
];
const MANAGE = [
    { path: "/database/{databaseId}/pipelines", methods: ["GET", "POST"], category: "test" },
    { path: PIPELINE_ROUTE, methods: ["GET", "PUT", "DELETE"], category: "test" },
];

const pipeline = (databaseId: string, pipelineId: string, pipelineName: string) => ({
    databaseId,
    pipelineId,
    pipelineName,
    category: "conversion",
    enabled: true,
    archived: false,
    executionConfig: { executionType: "Lambda" as const },
});

const renderPage = (databaseId?: string) =>
    render(
        <QueryClientProvider client={new QueryClient()}>
            <MemoryRouter>
                <PipelinesPage databaseId={databaseId} />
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

describe("PipelinesPage row actions for a role scoped to one database", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        (APIService.fetchAllowedApiRoutes as jest.Mock).mockImplementation(
            async (scope?: { databaseId?: string }) =>
                allowedRoutesResponse(scope?.databaseId === "db1" ? MANAGE : LIST_ONLY)
        );
        (queries.usePipelines as jest.Mock).mockReturnValue({
            data: {
                pages: [
                    {
                        Items: [
                            pipeline("db1", "p1", "Pipeline One"),
                            pipeline("db2", "p2", "Pipeline Two"),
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

    it("offers Edit and Archive on the db1 row only, reading one listing per row database", async () => {
        const user = userEvent.setup();
        renderPage();
        await waitFor(() =>
            expect(APIService.fetchAllowedApiRoutes).toHaveBeenCalledWith({ databaseId: "db2" })
        );

        await waitFor(async () => expect(await menuFor(user, "Pipeline One")).toContain("Edit"));
        expect(await menuFor(user, "Pipeline One")).toContain("Archive");
        const other = await menuFor(user, "Pipeline Two");
        expect(other).not.toContain("Edit");
        expect(other).not.toContain("Archive");

        // The all-databases page decides Create on the unscoped listing.
        expect(screen.queryByText("Create Pipeline")).not.toBeInTheDocument();
        const scopes = (APIService.fetchAllowedApiRoutes as jest.Mock).mock.calls.map(
            ([scope]) => scope
        );
        expect(scopes.filter(Boolean)).toEqual([{ databaseId: "db1" }, { databaseId: "db2" }]);
    });

    it("decides Create for the database the page is opened for", async () => {
        renderPage("db1");
        expect(await screen.findByText("Create Pipeline")).toBeInTheDocument();
    });

    it("[control] hides Create on another database's page", async () => {
        renderPage("db2");
        await waitFor(() =>
            expect(APIService.fetchAllowedApiRoutes).toHaveBeenCalledWith({ databaseId: "db2" })
        );
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(screen.queryByText("Create Pipeline")).not.toBeInTheDocument();
    });
});
