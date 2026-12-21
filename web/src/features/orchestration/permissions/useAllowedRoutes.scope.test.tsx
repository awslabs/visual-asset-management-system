/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The scoped listing: `useAllowedRoutes(scope)` reads `GET /auth/routes/api/allowed` for the page's
 * database (and asset), each scope cached on its own, and `useAllowedRoutesByDatabase` reads one per
 * distinct row database.
 */

import React from "react";
import { renderHook, waitFor } from "@testing-library/react";
import * as APIService from "../../../services/APIService";
import {
    MAX_CACHED_SCOPES,
    MAX_SCOPED_DATABASES_PER_VIEW,
    __resetCache,
    useAllowedRoutes,
    useAllowedRoutesByDatabase,
} from "./useAllowedRoutes";

jest.mock("../../../services/APIService");

const fetchMock = () => APIService.fetchAllowedApiRoutes as jest.Mock;

const EDIT_ASSET = "/database/{databaseId}/assets/{assetId}";

const listing = (methods: string[]) => [
    true,
    { routes: [{ path: EDIT_ASSET, methods, category: "asset" }], userId: "u" },
];

// The unscoped listing allows GET only; a scoped one for db1 also allows PUT, and for any other
// database nothing.
function answerByScope() {
    fetchMock().mockImplementation(async (scope?: { databaseId?: string; assetId?: string }) => {
        if (!scope) return listing(["GET"]);
        if (scope.databaseId === "db1") return listing(["GET", "PUT"]);
        return [true, { routes: [], userId: "u" }];
    });
}

const scopesRequested = () => fetchMock().mock.calls.map(([scope]) => scope);

describe("useAllowedRoutes with a scope", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        fetchMock().mockReset();
        __resetCache();
    });

    it("reads the listing for the page's database, and the unscoped one without a scope", async () => {
        answerByScope();
        const scoped = renderHook(() => useAllowedRoutes({ databaseId: "db1" }));
        const unscoped = renderHook(() => useAllowedRoutes());
        await waitFor(() => expect(scoped.result.current.loading).toBe(false));
        await waitFor(() => expect(unscoped.result.current.loading).toBe(false));

        expect(scoped.result.current.can("PUT", EDIT_ASSET)).toBe(true);
        expect(unscoped.result.current.can("PUT", EDIT_ASSET)).toBe(false);
        expect(scopesRequested()).toEqual([{ databaseId: "db1" }, undefined]);
    });

    it("sends the asset id with the database id", async () => {
        answerByScope();
        const { result } = renderHook(() =>
            useAllowedRoutes({ databaseId: "db1", assetId: "asset 1" })
        );
        await waitFor(() => expect(result.current.loading).toBe(false));
        expect(scopesRequested()).toEqual([{ databaseId: "db1", assetId: "asset 1" }]);
    });

    it("reads the unscoped listing for an asset id with no database id", async () => {
        answerByScope();
        const { result } = renderHook(() => useAllowedRoutes({ assetId: "a1" }));
        await waitFor(() => expect(result.current.loading).toBe(false));
        expect(scopesRequested()).toEqual([undefined]);
    });

    it("caches each scope on its own", async () => {
        answerByScope();
        for (const scope of [{ databaseId: "db1" }, { databaseId: "db2" }, { databaseId: "db1" }]) {
            const { result, unmount } = renderHook(() => useAllowedRoutes(scope));
            await waitFor(() => expect(result.current.loading).toBe(false));
            unmount();
        }
        expect(scopesRequested()).toEqual([{ databaseId: "db1" }, { databaseId: "db2" }]);
    });

    it("scopes an archived record to its live database id", async () => {
        answerByScope();
        const { result } = renderHook(() =>
            useAllowedRoutes({ databaseId: "db1#deleted", assetId: "a1" })
        );
        await waitFor(() => expect(result.current.loading).toBe(false));
        expect(scopesRequested()).toEqual([{ databaseId: "db1", assetId: "a1" }]);
        expect(result.current.can("PUT", EDIT_ASSET)).toBe(true);
    });

    it("does not cache a failed scoped listing", async () => {
        fetchMock()
            .mockResolvedValueOnce([false, "Internal Server Error"])
            .mockResolvedValue(listing(["GET", "PUT"]));
        const first = renderHook(() => useAllowedRoutes({ databaseId: "db1" }));
        await waitFor(() => expect(first.result.current.failed).toBe(true));
        expect(first.result.current.can("PUT", EDIT_ASSET)).toBe(false);
        first.unmount();

        const second = renderHook(() => useAllowedRoutes({ databaseId: "db1" }));
        await waitFor(() => expect(second.result.current.can("PUT", EDIT_ASSET)).toBe(true));
        expect(fetchMock()).toHaveBeenCalledTimes(2);
    });

    it("answers nothing from the previous scope's listing while a new scope loads", async () => {
        answerByScope();
        const { result, rerender } = renderHook(({ scope }) => useAllowedRoutes(scope), {
            initialProps: { scope: { databaseId: "db1" } as { databaseId: string } },
        });
        await waitFor(() => expect(result.current.can("PUT", EDIT_ASSET)).toBe(true));

        let resolveDb2: (value: unknown) => void = () => undefined;
        fetchMock().mockImplementationOnce(() => new Promise((resolve) => (resolveDb2 = resolve)));
        rerender({ scope: { databaseId: "db2" } });
        expect(result.current.can("PUT", EDIT_ASSET)).toBe(false);
        expect(result.current.loading).toBe(true);
        resolveDb2([true, { routes: [], userId: "u" }]);
        await waitFor(() => expect(result.current.loading).toBe(false));
        expect(result.current.can("PUT", EDIT_ASSET)).toBe(false);
    });

    it("reads as loading in the first render after the scope changes, so a latch waits for the new scope", async () => {
        // The Miris viewer latches the first settled answer per opened file; this mirrors that latch.
        answerByScope();
        const latched: Array<{ databaseId: string; put: boolean }> = [];
        const { rerender } = renderHook(
            ({ databaseId }) => {
                const { loading, can } = useAllowedRoutes({ databaseId });
                const [decided, setDecided] = React.useState<string | null>(null);
                React.useEffect(() => {
                    if (loading || decided === databaseId) return;
                    latched.push({ databaseId, put: can("PUT", EDIT_ASSET) });
                    setDecided(databaseId);
                }, [loading, can, databaseId, decided]);
            },
            { initialProps: { databaseId: "db1" } }
        );
        await waitFor(() => expect(latched).toHaveLength(1));

        rerender({ databaseId: "db2" });
        await waitFor(() => expect(latched).toHaveLength(2));
        expect(latched).toEqual([
            { databaseId: "db1", put: true },
            { databaseId: "db2", put: false },
        ]);
    });

    it(`keeps at most ${MAX_CACHED_SCOPES} scoped listings, and always the unscoped one`, async () => {
        answerByScope();
        const unscoped = renderHook(() => useAllowedRoutes());
        await waitFor(() => expect(unscoped.result.current.loading).toBe(false));
        unscoped.unmount();
        for (let i = 0; i <= MAX_CACHED_SCOPES; i++) {
            const { result, unmount } = renderHook(() =>
                useAllowedRoutes({ databaseId: `db-${i}` })
            );
            await waitFor(() => expect(result.current.loading).toBe(false));
            unmount();
        }
        const callsBefore = fetchMock().mock.calls.length;

        // The unscoped listing is still cached; the oldest scoped one was dropped.
        const again = renderHook(() => useAllowedRoutes());
        await waitFor(() => expect(again.result.current.loading).toBe(false));
        expect(fetchMock().mock.calls.length).toBe(callsBefore);
        const oldest = renderHook(() => useAllowedRoutes({ databaseId: "db-0" }));
        await waitFor(() => expect(oldest.result.current.loading).toBe(false));
        expect(fetchMock().mock.calls.length).toBe(callsBefore + 1);
        expect(fetchMock().mock.calls[callsBefore][0]).toEqual({ databaseId: "db-0" });
    });
});

describe("useAllowedRoutesByDatabase", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        fetchMock().mockReset();
        __resetCache();
    });

    it("decides each row for its own database, reading each database's listing once", async () => {
        answerByScope();
        const { result } = renderHook(() =>
            useAllowedRoutesByDatabase(["db1", "db2", "db1", undefined, null])
        );
        await waitFor(() => expect(result.current.loadingFor("db1")).toBe(false));
        await waitFor(() => expect(result.current.loadingFor("db2")).toBe(false));

        expect(result.current.canFor("db1", "PUT", EDIT_ASSET)).toBe(true);
        expect(result.current.canFor("db2", "PUT", EDIT_ASSET)).toBe(false);
        expect(result.current.canFor("db2", "GET", EDIT_ASSET)).toBe(false);
        // The page-level answer is the unscoped listing.
        await waitFor(() => expect(result.current.loading).toBe(false));
        expect(result.current.can("GET", EDIT_ASSET)).toBe(true);
        expect(result.current.can("PUT", EDIT_ASSET)).toBe(false);

        const scoped = scopesRequested().filter(Boolean);
        expect(scoped).toEqual([{ databaseId: "db1" }, { databaseId: "db2" }]);
    });

    it("fails a row closed while its listing loads", async () => {
        fetchMock().mockImplementation((scope?: { databaseId?: string }) =>
            scope ? new Promise(() => undefined) : Promise.resolve(listing(["GET", "PUT"]))
        );
        const { result } = renderHook(() => useAllowedRoutesByDatabase(["db1"]));
        await waitFor(() => expect(result.current.loading).toBe(false));
        expect(result.current.loadingFor("db1")).toBe(true);
        expect(result.current.canFor("db1", "PUT", EDIT_ASSET)).toBe(false);
    });

    it("reports a failed row listing for that row only", async () => {
        fetchMock().mockImplementation(async (scope?: { databaseId?: string }) =>
            scope?.databaseId === "db2" ? [false, "Internal Server Error"] : listing(["GET", "PUT"])
        );
        const { result } = renderHook(() => useAllowedRoutesByDatabase(["db1", "db2"]));
        await waitFor(() => expect(result.current.failedFor("db2")).toBe(true));
        await waitFor(() => expect(result.current.loadingFor("db1")).toBe(false));
        expect(result.current.failedFor("db1")).toBe(false);
        expect(result.current.canFor("db1", "PUT", EDIT_ASSET)).toBe(true);
        expect(result.current.canFor("db2", "GET", EDIT_ASSET)).toBe(false);
    });

    it(`reads at most ${MAX_SCOPED_DATABASES_PER_VIEW} databases; rows past that keep the unscoped answer`, async () => {
        answerByScope();
        const ids = Array.from({ length: MAX_SCOPED_DATABASES_PER_VIEW + 5 }, (_, i) => `db-${i}`);
        const { result } = renderHook(() => useAllowedRoutesByDatabase(ids));
        await waitFor(() => expect(result.current.loading).toBe(false));
        await waitFor(() => expect(result.current.loadingFor("db-0")).toBe(false));

        const scoped = scopesRequested().filter(Boolean);
        expect(scoped).toHaveLength(MAX_SCOPED_DATABASES_PER_VIEW);
        expect(scoped).not.toContainEqual({ databaseId: `db-${MAX_SCOPED_DATABASES_PER_VIEW}` });

        // db-0 is scoped: its listing allows nothing. A row past the cap reads the unscoped listing.
        expect(result.current.canFor("db-0", "GET", EDIT_ASSET)).toBe(false);
        const pastCap = `db-${MAX_SCOPED_DATABASES_PER_VIEW}`;
        expect(result.current.canFor(pastCap, "GET", EDIT_ASSET)).toBe(true);
        expect(result.current.canFor(pastCap, "PUT", EDIT_ASSET)).toBe(false);
    });
});
