/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Test helper: a stand-in for the `useAllowedRoutes` module built from one `useAllowedRoutes`
 * stub. `useAllowedRoutesByDatabase` answers every row with the stub's own `can`, so a test that
 * decides by method and path alone keeps doing so on a per-row list.
 *
 *     jest.mock("../permissions/useAllowedRoutes", () =>
 *         require("../permissions/allowedRoutesMock.testdata").allowedRoutesModuleMock(jest.fn())
 *     );
 */

type Access = {
    loading?: boolean;
    failed?: boolean;
    can: (method: string, pathTemplate: string) => boolean;
    retry?: () => void;
    userId?: string;
};

export function byDatabaseFrom(access: Access) {
    return {
        loading: !!access.loading,
        failed: !!access.failed,
        can: access.can,
        userId: access.userId,
        retry: access.retry || (() => undefined),
        canFor: (_databaseId: string | null | undefined, method: string, pathTemplate: string) =>
            access.can(method, pathTemplate),
        loadingFor: () => !!access.loading,
        failedFor: () => !!access.failed,
    };
}

export function allowedRoutesModuleMock(useAllowedRoutes: (...args: any[]) => Access) {
    return {
        __esModule: true,
        MAX_CACHED_SCOPES: 64,
        MAX_SCOPED_DATABASES_PER_VIEW: 25,
        __resetCache: () => undefined,
        useAllowedRoutes,
        useAllowedRoutesByDatabase: () => byDatabaseFrom(useAllowedRoutes()),
    };
}
