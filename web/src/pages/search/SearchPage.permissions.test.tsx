/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The search page gives its provider views the reasons Create Asset, Delete Selected, permanent delete
 * and Unarchive Selected are unavailable to the signed-in role. Roles come from the shipped database-readonly and database-user templates
 * (their allowed-routes listings are in templateRoleRoutes.testdata.ts) and the administrator.
 * A database's page reads the listing scoped to that database, which decides POST /assets for it
 * (#943); the all-databases page reads the unscoped listing, whose form chooses the database.
 */

import React from "react";
import { render, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import * as APIService from "../../services/APIService";
import SearchPage from "./SearchPage";
import { __resetCache } from "../../features/orchestration/permissions/useAllowedRoutes";
import {
    PERMISSIONS_FAILED_REASON,
    PERMISSIONS_LOADING_REASON,
} from "../../features/orchestration/permissions/routeDisabledReason";
import {
    ADMIN_ROUTES,
    DATABASE_READONLY_ROUTES,
    DATABASE_USER_ROUTES,
    allowedRoutesResponse,
} from "../../features/orchestration/permissions/templateRoleRoutes.testdata";
import Synonyms from "../../synonyms";

jest.mock("../../services/APIService", () => ({ fetchAllowedApiRoutes: jest.fn() }));

// The provider host passes the reasons to every provider body (SearchTabsHost.test.tsx); here it
// only reports what the page hands it.
const mockContainerProps: any[] = [];
jest.mock("../../searchPlugin", () => ({
    SearchTabsHost: (props: any) => {
        mockContainerProps.push(props);
        return null;
    },
    searchPageTitle: () => "Assets and Files",
}));

const mockFetchAllowedApiRoutes = APIService.fetchAllowedApiRoutes as jest.Mock;
const PERMANENT_DELETE_REASON = `Your role does not allow permanently deleting ${Synonyms.assets}.`;

async function reasonsFor(routes: any[]) {
    mockFetchAllowedApiRoutes.mockResolvedValue(allowedRoutesResponse(routes));
    render(
        <MemoryRouter>
            <SearchPage />
        </MemoryRouter>
    );
    await waitFor(() =>
        expect(
            mockContainerProps[mockContainerProps.length - 1].assetActionDisabledReasons.create
        ).not.toBe(PERMISSIONS_LOADING_REASON)
    );
    return mockContainerProps[mockContainerProps.length - 1].assetActionDisabledReasons;
}

describe("search page asset actions by role", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        mockContainerProps.length = 0;
    });

    it("a database-readonly role may neither create, delete nor unarchive", async () => {
        expect(await reasonsFor(DATABASE_READONLY_ROUTES)).toEqual({
            create: `Your role does not allow creating ${Synonyms.assets}.`,
            delete: `Your role does not allow archiving or deleting ${Synonyms.assets}.`,
            permanentDelete: PERMANENT_DELETE_REASON,
            unarchive: `Your role does not allow unarchiving ${Synonyms.assets}.`,
        });
    });

    it("a database-user role may create and archive but neither permanently delete nor unarchive", async () => {
        expect(await reasonsFor(DATABASE_USER_ROUTES)).toEqual({
            create: undefined,
            delete: undefined,
            permanentDelete: PERMANENT_DELETE_REASON,
            unarchive: `Your role does not allow unarchiving ${Synonyms.assets}.`,
        });
    });

    it("a role whose listing holds the unarchive route may create, delete and unarchive", async () => {
        // ADMIN_ROUTES leaves the unarchive route out on purpose (ViewAsset.permissions.test.tsx); a
        // database-admin role's listing reports it, as its template grants every method on /database.
        expect(
            await reasonsFor([
                ...ADMIN_ROUTES,
                {
                    path: "/database/{databaseId}/assets/{assetId}/unarchiveAsset",
                    methods: ["PUT"],
                    category: "test",
                },
            ])
        ).toEqual({
            create: undefined,
            delete: undefined,
            permanentDelete: PERMANENT_DELETE_REASON,
            unarchive: undefined,
        });
    });

    it("the administrator listing without the unarchive route may create and delete only", async () => {
        expect(await reasonsFor(ADMIN_ROUTES)).toEqual({
            create: undefined,
            delete: undefined,
            permanentDelete: PERMANENT_DELETE_REASON,
            unarchive: `Your role does not allow unarchiving ${Synonyms.assets}.`,
        });
    });

    it("says the permissions check failed, not that the role is refused, when it failed", async () => {
        mockFetchAllowedApiRoutes.mockResolvedValue([false, "Internal Server Error"]);
        render(
            <MemoryRouter>
                <SearchPage />
            </MemoryRouter>
        );
        await waitFor(() =>
            expect(
                mockContainerProps[mockContainerProps.length - 1].assetActionDisabledReasons
            ).toEqual({
                create: PERMISSIONS_FAILED_REASON,
                delete: PERMISSIONS_FAILED_REASON,
                permanentDelete: PERMISSIONS_FAILED_REASON,
                unarchive: PERMISSIONS_FAILED_REASON,
            })
        );
    });

    it("a role with the deleteAsset route may create, archive and permanently delete", async () => {
        const routes = [
            ...ADMIN_ROUTES,
            {
                path: "/database/{databaseId}/assets/{assetId}/deleteAsset",
                methods: ["DELETE"],
                category: "test",
            },
        ];
        expect(await reasonsFor(routes)).toEqual({
            create: undefined,
            delete: undefined,
            permanentDelete: undefined,
            unarchive: `Your role does not allow unarchiving ${Synonyms.assets}.`,
        });
    });
});

// The database-user role's listings scoped to a database: its own keeps POST /assets, and another
// database's leaves it out, as the asset check refuses the create there (the backend's scoped listing
// tests pin both). The unscoped listing keeps it, as DATABASE_USER_ROUTES does.
const withoutCreate = (routes: any[]) =>
    routes.map((route) =>
        route.path === "/assets"
            ? { ...route, methods: route.methods.filter((m: string) => m !== "POST") }
            : route
    );
const DATABASE_USER_SCOPED_ROUTES: Record<string, any[]> = {
    "own-db": DATABASE_USER_ROUTES,
    "other-db": withoutCreate(DATABASE_USER_ROUTES),
};
// A database's page names the database it decided for; the all-databases page keeps the role-wide
// wording.
const CREATE_REASON = `Your role does not allow creating ${Synonyms.assets}.`;
const DATABASE_CREATE_REASON = `Your role does not allow creating ${Synonyms.assets} in this ${Synonyms.database}.`;

async function createReasonOn(entry: string, path: string) {
    mockFetchAllowedApiRoutes.mockImplementation(async (scope?: { databaseId?: string }) =>
        allowedRoutesResponse(
            scope?.databaseId
                ? DATABASE_USER_SCOPED_ROUTES[scope.databaseId] ?? []
                : DATABASE_USER_ROUTES
        )
    );
    render(
        <MemoryRouter initialEntries={[entry]}>
            <Routes>
                <Route path={path} element={<SearchPage />} />
            </Routes>
        </MemoryRouter>
    );
    await waitFor(() =>
        expect(
            mockContainerProps[mockContainerProps.length - 1].assetActionDisabledReasons.create
        ).not.toBe(PERMISSIONS_LOADING_REASON)
    );
    return mockContainerProps[mockContainerProps.length - 1].assetActionDisabledReasons.create;
}

describe("search page Create Asset by database (#943)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        mockContainerProps.length = 0;
    });

    it("offers Create Asset on a database page whose listing allows the create there", async () => {
        expect(
            await createReasonOn("/databases/own-db/assets", "/databases/:databaseId/assets")
        ).toBe(undefined);
        expect(mockFetchAllowedApiRoutes).toHaveBeenCalledWith({ databaseId: "own-db" });
    });

    it("disables Create Asset, with the reason, on a database page whose listing refuses it", async () => {
        expect(
            await createReasonOn("/databases/other-db/assets", "/databases/:databaseId/assets")
        ).toBe(DATABASE_CREATE_REASON);
        expect(mockFetchAllowedApiRoutes).toHaveBeenCalledWith({ databaseId: "other-db" });
    });

    it("keeps the unscoped answer on the all-databases page, whose form chooses the database", async () => {
        expect(await createReasonOn("/assets", "/assets")).toBe(undefined);
        expect(mockFetchAllowedApiRoutes).toHaveBeenCalledTimes(1);
        expect(mockFetchAllowedApiRoutes).toHaveBeenCalledWith();
    });

    it("disables Create Asset on a database page for a role with no create anywhere", async () => {
        mockFetchAllowedApiRoutes.mockResolvedValue(
            allowedRoutesResponse(DATABASE_READONLY_ROUTES)
        );
        render(
            <MemoryRouter initialEntries={["/databases/own-db/assets"]}>
                <Routes>
                    <Route path="/databases/:databaseId/assets" element={<SearchPage />} />
                </Routes>
            </MemoryRouter>
        );
        await waitFor(() =>
            expect(
                mockContainerProps[mockContainerProps.length - 1].assetActionDisabledReasons.create
            ).toBe(DATABASE_CREATE_REASON)
        );
    });

    it("keeps the role-wide reason on the all-databases page for a role with no create", async () => {
        mockFetchAllowedApiRoutes.mockResolvedValue(
            allowedRoutesResponse(DATABASE_READONLY_ROUTES)
        );
        render(
            <MemoryRouter initialEntries={["/assets"]}>
                <Routes>
                    <Route path="/assets" element={<SearchPage />} />
                </Routes>
            </MemoryRouter>
        );
        await waitFor(() =>
            expect(
                mockContainerProps[mockContainerProps.length - 1].assetActionDisabledReasons.create
            ).toBe(CREATE_REASON)
        );
    });
});
