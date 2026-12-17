/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import PipelinesPage from "./PipelinesPage";
import * as queries from "../api/queries";
import * as useAllowedRoutesModule from "../permissions/useAllowedRoutes";

// Mock the queries module
jest.mock("../api/queries", () => ({
    usePipelines: jest.fn(),
    useArchivePipeline: jest.fn(),
    // DatabasePickerDialog (create-in-database picker) calls useDatabases; default to an empty,
    // idle result so the page renders without opening the picker.
    useDatabases: jest.fn(() => ({ data: [], isLoading: false, error: null })),
}));

// Mock the useAllowedRoutes hook
jest.mock("../permissions/useAllowedRoutes", () =>
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    require("../permissions/allowedRoutesMock.testdata").allowedRoutesModuleMock(jest.fn())
);

// Mock appCache
jest.mock("../../../services/appCache", () => ({
    appCache: {
        getItem: jest.fn(() => ({
            featuresEnabled: [],
        })),
    },
}));

const queryClient = new QueryClient({
    defaultOptions: {
        queries: {
            retry: false,
        },
    },
});

// usePipelines is now a useInfiniteQuery — the component reads data.pages[].Items and the
// fetchNextPage/hasNextPage fields. Build that shape from a flat array of pipelines.
const infinite = (items: any[]) => ({
    data: { pages: [{ Items: items }], pageParams: [undefined] },
    isLoading: false,
    error: null,
    fetchNextPage: jest.fn(),
    hasNextPage: false,
    isFetchingNextPage: false,
});

const dcPipeline = {
    databaseId: "db1",
    pipelineId: "dc1",
    pipelineName: "DC Pipeline",
    category: "conversion",
    enabled: true,
    archived: false,
    executionConfig: {
        executionType: "DeadlineCloud" as const,
    },
};

// The kebab menu is a Radix dropdown — it opens on keyboard activation in jsdom.
const openActionsFor = async (user: ReturnType<typeof userEvent.setup>, name: string) => {
    screen.getByLabelText(`Actions for ${name}`).focus();
    await user.keyboard("{Enter}");
    await screen.findByRole("menu");
};

const mockPipelines = [
    {
        databaseId: "db1",
        pipelineId: "p1",
        pipelineName: "Pipeline One",
        category: "conversion",
        enabled: true,
        archived: false,
        executionConfig: {
            executionType: "Lambda" as const,
        },
    },
    {
        databaseId: "db1",
        pipelineId: "p2",
        pipelineName: "Pipeline Two",
        category: "genai",
        enabled: true,
        archived: false,
        executionConfig: {
            executionType: "SQS" as const,
        },
    },
    {
        databaseId: "db1",
        pipelineId: "p3",
        pipelineName: "Pipeline Three",
        category: "conversion",
        enabled: false,
        archived: false,
        executionConfig: {
            executionType: "EventBridge" as const,
        },
    },
];

describe("PipelinesPage", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        (queries.useArchivePipeline as jest.Mock).mockReturnValue({
            mutateAsync: jest.fn(),
        });
    });

    it("renders pipelines grouped by category", () => {
        (queries.usePipelines as jest.Mock).mockReturnValue(infinite(mockPipelines));

        (useAllowedRoutesModule.useAllowedRoutes as jest.Mock).mockReturnValue({
            loading: false,
            can: () => true,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <PipelinesPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        // Assert 2 category headers appear
        expect(screen.getByText("conversion")).toBeInTheDocument();
        expect(screen.getByText("genai")).toBeInTheDocument();

        // Assert all 3 pipeline names render
        expect(screen.getByText("Pipeline One")).toBeInTheDocument();
        expect(screen.getByText("Pipeline Two")).toBeInTheDocument();
        expect(screen.getByText("Pipeline Three")).toBeInTheDocument();
    });

    it("groups by database when Group by = Database", () => {
        (queries.usePipelines as jest.Mock).mockReturnValue(infinite(mockPipelines));
        (useAllowedRoutesModule.useAllowedRoutes as jest.Mock).mockReturnValue({
            loading: false,
            can: () => true,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <PipelinesPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        fireEvent.change(screen.getByLabelText("Group by"), { target: { value: "database" } });

        // All mock pipelines are in db1 → a single "db1" group header replaces the category headers.
        expect(screen.getByText("db1")).toBeInTheDocument();
        expect(screen.queryByText("conversion")).not.toBeInTheDocument();
        expect(screen.getByText("Pipeline One")).toBeInTheDocument();
    });

    it("hides Create button when user lacks POST permission", () => {
        (queries.usePipelines as jest.Mock).mockReturnValue(infinite(mockPipelines));

        (useAllowedRoutesModule.useAllowedRoutes as jest.Mock).mockReturnValue({
            loading: false,
            can: () => false,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <PipelinesPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        // Assert the Create button is absent
        expect(screen.queryByText(/create/i)).not.toBeInTheDocument();
    });

    it("hides Edit action for DeadlineCloud pipeline when flag is off, but shows Archive", async () => {
        const { appCache } = require("../../../services/appCache");
        appCache.getItem.mockReturnValue({
            featuresEnabled: [],
        });

        (queries.usePipelines as jest.Mock).mockReturnValue(infinite([dcPipeline]));

        (useAllowedRoutesModule.useAllowedRoutes as jest.Mock).mockReturnValue({
            loading: false,
            can: () => true,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <PipelinesPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        expect(screen.getByText("DC Pipeline")).toBeInTheDocument();

        await openActionsFor(userEvent.setup(), "DC Pipeline");
        // Edit is gated by the feature flag; Archive is gated only by the DELETE permission.
        expect(screen.queryByRole("menuitem", { name: "Edit" })).not.toBeInTheDocument();
        expect(screen.getByRole("menuitem", { name: "Archive" })).toBeInTheDocument();
    });

    it("requests archived pipelines from the server when the Archived status facet is selected", () => {
        (queries.usePipelines as jest.Mock).mockReturnValue(infinite(mockPipelines));
        (useAllowedRoutesModule.useAllowedRoutes as jest.Mock).mockReturnValue({
            loading: false,
            can: () => true,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <PipelinesPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        // The server omits archived rows unless asked, so a client-side archived filter over a
        // non-archived page can only ever be empty.
        expect(queries.usePipelines).toHaveBeenLastCalledWith("db1", false);
        fireEvent.change(screen.getByLabelText("Status"), { target: { value: "archived" } });
        expect(queries.usePipelines).toHaveBeenLastCalledWith("db1", true);
    });

    it("reports an archive failure instead of leaving the confirm dialog open", async () => {
        (queries.usePipelines as jest.Mock).mockReturnValue(infinite(mockPipelines));
        (queries.useArchivePipeline as jest.Mock).mockReturnValue({
            mutateAsync: jest.fn().mockRejectedValue(new Error("Forbidden")),
            isPending: false,
        });
        (useAllowedRoutesModule.useAllowedRoutes as jest.Mock).mockReturnValue({
            loading: false,
            can: () => true,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <PipelinesPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        const user = userEvent.setup();
        // The kebab menu is a Radix dropdown — it opens on keyboard activation in jsdom.
        screen.getByLabelText("Actions for Pipeline One").focus();
        await user.keyboard("{Enter}");
        await user.click(await screen.findByRole("menuitem", { name: "Archive" }));
        await user.click(await screen.findByRole("button", { name: "Archive" }));

        await waitFor(() => {
            expect(screen.getByText(/Failed to archive Pipeline One/)).toBeInTheDocument();
        });
        expect(screen.queryByText(/Are you sure you want to archive/)).not.toBeInTheDocument();
    });

    it("shows Edit action for DeadlineCloud pipeline when flag is on", async () => {
        const { appCache } = require("../../../services/appCache");
        appCache.getItem.mockReturnValue({
            featuresEnabled: ["DEADLINECLOUD_PIPELINES"],
        });

        (queries.usePipelines as jest.Mock).mockReturnValue(infinite([dcPipeline]));

        (useAllowedRoutesModule.useAllowedRoutes as jest.Mock).mockReturnValue({
            loading: false,
            can: () => true,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <PipelinesPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        expect(screen.getByText("DC Pipeline")).toBeInTheDocument();

        await openActionsFor(userEvent.setup(), "DC Pipeline");
        expect(screen.getByRole("menuitem", { name: "Edit" })).toBeInTheDocument();
        expect(screen.getByRole("menuitem", { name: "Archive" })).toBeInTheDocument();
    });

    it("hides the Templates action when the caller may not read pipeline templates", async () => {
        (queries.usePipelines as jest.Mock).mockReturnValue(infinite(mockPipelines));
        const templatesRoute = "/database/{databaseId}/pipelines/{pipelineId}/templates";
        (useAllowedRoutesModule.useAllowedRoutes as jest.Mock).mockReturnValue({
            loading: false,
            can: (method: string, route: string) => !(method === "GET" && route === templatesRoute),
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <PipelinesPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        await openActionsFor(userEvent.setup(), "Pipeline One");
        expect(screen.queryByRole("menuitem", { name: "Templates" })).not.toBeInTheDocument();
        // Control: the neighbouring actions the caller may use are still offered.
        expect(screen.getByRole("menuitem", { name: "Archive" })).toBeInTheDocument();
    });

    it("offers the Templates action when the caller may read pipeline templates", async () => {
        (queries.usePipelines as jest.Mock).mockReturnValue(infinite(mockPipelines));
        (useAllowedRoutesModule.useAllowedRoutes as jest.Mock).mockReturnValue({
            loading: false,
            can: () => true,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <PipelinesPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        await openActionsFor(userEvent.setup(), "Pipeline One");
        expect(screen.getByRole("menuitem", { name: "Templates" })).toBeInTheDocument();
    });

    const systemPipeline = {
        databaseId: "GLOBAL",
        pipelineId: "system-sample",
        pipelineName: "System Sample",
        category: "SYSTEM - Sample",
        enabled: true,
        archived: false,
        isSystem: true,
        executionConfig: { executionType: "Lambda" as const },
    };
    const ARCHIVE_REASON = "System pipelines are managed by the deployment and cannot be archived.";

    const renderSystemPipeline = (can: (method: string, route: string) => boolean) => {
        (queries.usePipelines as jest.Mock).mockReturnValue(infinite([systemPipeline]));
        (useAllowedRoutesModule.useAllowedRoutes as jest.Mock).mockReturnValue({
            loading: false,
            can,
        });
        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <PipelinesPage />
                </MemoryRouter>
            </QueryClientProvider>
        );
    };

    it("marks a system pipeline, offers View instead of Edit, and lists Archive disabled with its reason", async () => {
        renderSystemPipeline(() => true);

        expect(screen.getByText("System")).toBeInTheDocument();
        await openActionsFor(userEvent.setup(), "System Sample");
        expect(screen.queryByRole("menuitem", { name: "Edit" })).not.toBeInTheDocument();
        expect(screen.getByRole("menuitem", { name: "View" })).toBeInTheDocument();
        expect(screen.getByRole("menuitem", { name: "Templates" })).toBeInTheDocument();
        const archive = screen.getByRole("menuitem", { name: "Archive" });
        expect(archive).toHaveAttribute("aria-disabled", "true");
        expect(archive).toHaveAttribute("aria-description", ARCHIVE_REASON);
    });

    it("reaches a system pipeline's disabled Archive by keyboard, shows the reason and opens no confirmation", async () => {
        const user = userEvent.setup();
        renderSystemPipeline(() => true);

        await openActionsFor(user, "System Sample");
        // View, Templates, Archive: two steps down from the first item.
        await user.keyboard("{ArrowDown}{ArrowDown}");
        const archive = screen.getByRole("menuitem", { name: "Archive" });
        expect(archive).toHaveFocus();
        expect(await screen.findByRole("tooltip")).toHaveTextContent(ARCHIVE_REASON);

        await user.keyboard("{Enter}");
        expect(screen.queryByText("Archive System Sample")).not.toBeInTheDocument();
        expect(screen.getByRole("menu")).toBeInTheDocument();
    });

    it("hides a system pipeline's Archive from a role that may not archive", async () => {
        // The route check comes first: a role refused the route is not told about the system rule.
        renderSystemPipeline(
            (method, route) =>
                !(method === "DELETE" && route === "/database/{databaseId}/pipelines/{pipelineId}")
        );

        await openActionsFor(userEvent.setup(), "System Sample");
        expect(screen.queryByRole("menuitem", { name: "Archive" })).not.toBeInTheDocument();
        expect(screen.getByRole("menuitem", { name: "View" })).toBeInTheDocument();
    });

    it("shows no System badge and no View item for an ordinary pipeline", async () => {
        (queries.usePipelines as jest.Mock).mockReturnValue(infinite([mockPipelines[0]]));
        (useAllowedRoutesModule.useAllowedRoutes as jest.Mock).mockReturnValue({
            loading: false,
            can: () => true,
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <PipelinesPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        expect(screen.queryByText("System")).not.toBeInTheDocument();
        await openActionsFor(userEvent.setup(), "Pipeline One");
        expect(screen.getByRole("menuitem", { name: "Edit" })).toBeInTheDocument();
        const archive = screen.getByRole("menuitem", { name: "Archive" });
        expect(archive).not.toHaveAttribute("aria-disabled");
        expect(archive).not.toHaveAttribute("aria-description");
        expect(screen.queryByRole("menuitem", { name: "View" })).not.toBeInTheDocument();
    });

    const renderPage = () => {
        (queries.usePipelines as jest.Mock).mockReturnValue(infinite(mockPipelines));
        (useAllowedRoutesModule.useAllowedRoutes as jest.Mock).mockReturnValue({
            loading: false,
            can: () => true,
        });
        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <PipelinesPage databaseId="db1" />
                </MemoryRouter>
            </QueryClientProvider>
        );
    };

    it("draws the row actions button as an icon and opens its menu by click and by keyboard", async () => {
        renderPage();
        const button = screen.getByRole("button", { name: "Actions for Pipeline One" });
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
            "Search pipelines"
        );
    });
});
