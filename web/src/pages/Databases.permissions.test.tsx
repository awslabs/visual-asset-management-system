/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The database list offers Create, Edit and Delete Selected only to a role whose API route
 * permissions allow them. Roles come from the shipped database-readonly and database-user templates
 * (their allowed-routes listings are in templateRoleRoutes.testdata.ts) and the administrator.
 */

import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import * as APIService from "../services/APIService";
import Databases from "./Databases";
import { __resetCache } from "../features/orchestration/permissions/useAllowedRoutes";
import { PERMISSIONS_FAILED_REASON } from "../features/orchestration/permissions/routeDisabledReason";
import {
    ADMIN_ROUTES,
    DATABASE_READONLY_ROUTES,
    DATABASE_USER_ROUTES,
    allowedRoutesResponse,
} from "../features/orchestration/permissions/templateRoleRoutes.testdata";
import Synonyms from "../synonyms";

jest.mock("../services/APIService", () => ({
    fetchAllDatabases: jest.fn(),
    fetchAllowedApiRoutes: jest.fn(),
}));
jest.mock("../services/appCache", () => ({
    appCache: { getItem: () => ({ featuresEnabled: [] }) },
}));
jest.mock("../components/createupdate/CreateDatabase", () => ({
    __esModule: true,
    default: () => null,
}));
jest.mock("../components/metadataV2/MetadataContainer", () => ({ MetadataContainer: () => null }));
jest.mock("../components/search/SearchResults/DatabaseMapThumbnail", () => ({
    __esModule: true,
    default: () => null,
}));

const mockFetchAllDatabases = APIService.fetchAllDatabases as jest.Mock;
const mockFetchAllowedApiRoutes = APIService.fetchAllowedApiRoutes as jest.Mock;

async function renderAs(routes: any[]) {
    mockFetchAllowedApiRoutes.mockResolvedValue(allowedRoutesResponse(routes));
    render(
        <MemoryRouter>
            <Databases />
        </MemoryRouter>
    );
    await waitFor(() => expect(screen.getByText("db1")).toBeInTheDocument());
    // The permission check resolves after the list; the loading reason disappears once it has.
    const create = screen.getByRole("button", { name: `Create ${Synonyms.Database}` });
    await waitFor(() =>
        expect(create).not.toHaveAccessibleDescription("Checking your permissions.")
    );
    return create;
}

describe("Databases page actions by role", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        mockFetchAllDatabases.mockResolvedValue([{ databaseId: "db1", description: "first" }]);
    });

    it.each([
        ["database-readonly", DATABASE_READONLY_ROUTES],
        ["database-user", DATABASE_USER_ROUTES],
    ])(
        "a %s role sees Create disabled with the reason and no Edit or Delete",
        async (_, routes) => {
            const create = await renderAs(routes);
            expect(create).toHaveAttribute("aria-disabled", "true");
            expect(create).toHaveAccessibleDescription(
                `Your role does not allow creating ${Synonyms.databases}.`
            );
            expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
            expect(
                screen.queryByRole("button", { name: "Delete Selected" })
            ).not.toBeInTheDocument();
        }
    );

    it("says the permissions check failed, and retries it when Create is pressed", async () => {
        // Create reads the unscoped listing: the first one fails, the retry succeeds. Each row's
        // scoped listing succeeds throughout.
        let unscopedCalls = 0;
        mockFetchAllowedApiRoutes.mockImplementation(async (scope?: { databaseId?: string }) => {
            if (scope?.databaseId) return allowedRoutesResponse(ADMIN_ROUTES);
            unscopedCalls += 1;
            return unscopedCalls === 1
                ? [false, "Internal Server Error"]
                : allowedRoutesResponse(ADMIN_ROUTES);
        });
        render(
            <MemoryRouter>
                <Databases />
            </MemoryRouter>
        );
        await waitFor(() => expect(screen.getByText("db1")).toBeInTheDocument());
        const create = screen.getByRole("button", { name: `Create ${Synonyms.Database}` });
        await waitFor(() => expect(create).toHaveAccessibleDescription(PERMISSIONS_FAILED_REASON));
        expect(create).toHaveAttribute("aria-disabled", "true");

        fireEvent.click(create);

        await waitFor(() => expect(create).not.toHaveAttribute("aria-disabled"));
        expect(unscopedCalls).toBe(2);
    });

    it("the administrator sees Create enabled and the Edit and Delete Selected actions", async () => {
        const create = await renderAs(ADMIN_ROUTES);
        expect(create).not.toHaveAttribute("aria-disabled");
        expect(create).not.toBeDisabled();
        await waitFor(() =>
            expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument()
        );
        expect(screen.getByRole("button", { name: "Delete Selected" })).toBeInTheDocument();
    });
});

// A custom role whose policies name one database: the unscoped listing holds no database edit or
// delete, and each row's own scoped listing decides that row.
describe("Databases page row actions for a role scoped to one database", () => {
    const LIST_ONLY = [
        { path: "/database", methods: ["GET"], category: "test" },
        { path: "/database/{databaseId}", methods: ["GET"], category: "test" },
    ];
    const EDIT_AND_DELETE = [
        { path: "/database", methods: ["GET"], category: "test" },
        { path: "/database/{databaseId}", methods: ["GET", "PUT", "DELETE"], category: "test" },
    ];

    const selectOnly = (databaseId: string) => {
        for (const checkbox of screen.getAllByRole("checkbox")) {
            const row = checkbox.closest("tr");
            const want = !!row && within(row).queryByText(databaseId) !== null;
            if ((checkbox as HTMLInputElement).checked !== want) fireEvent.click(checkbox);
        }
    };

    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        mockFetchAllDatabases.mockResolvedValue([
            { databaseId: "db1", description: "first" },
            { databaseId: "db2", description: "second" },
        ]);
        mockFetchAllowedApiRoutes.mockImplementation(async (scope?: { databaseId?: string }) =>
            allowedRoutesResponse(scope?.databaseId === "db1" ? EDIT_AND_DELETE : LIST_ONLY)
        );
    });

    it("reads one scoped listing per row database, and offers Edit and Delete for db1 only", async () => {
        render(
            <MemoryRouter>
                <Databases />
            </MemoryRouter>
        );
        await waitFor(() => expect(screen.getByText("db2")).toBeInTheDocument());
        const edit = await screen.findByRole("button", { name: "Edit" });
        const remove = screen.getByRole("button", { name: "Delete Selected" });

        selectOnly("db1");
        await waitFor(() => expect(edit).not.toBeDisabled());
        expect(remove).not.toBeDisabled();

        selectOnly("db2");
        await waitFor(() => expect(edit).toBeDisabled());
        expect(remove).toBeDisabled();

        // Create is decided on the unscoped listing.
        expect(screen.getByRole("button", { name: `Create ${Synonyms.Database}` })).toHaveAttribute(
            "aria-disabled",
            "true"
        );
        const scopes = mockFetchAllowedApiRoutes.mock.calls.map(([scope]) => scope);
        expect(scopes.filter(Boolean)).toEqual([{ databaseId: "db1" }, { databaseId: "db2" }]);
    });

    it("reads the scoped listings of the databases on the shown page only", async () => {
        const ids = Array.from({ length: 20 }, (_, i) => `db${String(i).padStart(2, "0")}`);
        mockFetchAllDatabases.mockResolvedValue(
            ids.map((databaseId) => ({ databaseId, description: databaseId }))
        );
        render(
            <MemoryRouter>
                <Databases />
            </MemoryRouter>
        );
        await waitFor(() => expect(screen.getAllByText("db00").length).toBeGreaterThan(0));
        await waitFor(() =>
            expect(mockFetchAllowedApiRoutes).toHaveBeenCalledWith({ databaseId: "db00" })
        );
        await new Promise((resolve) => setTimeout(resolve, 0));
        const scoped = mockFetchAllowedApiRoutes.mock.calls
            .map(([scope]) => scope?.databaseId)
            .filter(Boolean);
        const shown = ids.filter((id) => screen.queryAllByText(id).length > 0);
        expect(shown.length).toBeLessThan(ids.length);
        expect(new Set(scoped)).toEqual(new Set(shown));
    });
});
