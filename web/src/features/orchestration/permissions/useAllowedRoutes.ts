/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useState, useEffect, useRef } from "react";
import { fetchAllowedApiRoutes } from "../../../services/APIService";

interface AllowedRoute {
    path: string;
    methods: string[];
    category: string;
}

interface AllowedRoutesData {
    routes: AllowedRoute[];
    userId: string;
}

type FetchResult = [boolean, AllowedRoutesData | string];

/**
 * The database, and optionally the asset, a page's actions act on. The API then decides each route
 * with a `{databaseId}` segment for these ids (`GET /auth/routes/api/allowed?databaseId=&assetId=`);
 * without a database id the listing is the unscoped one.
 */
export interface AllowedRoutesScope {
    databaseId?: string | null;
    assetId?: string | null;
}

/**
 * The most listings kept for the SPA session, the unscoped one included; past it the oldest scoped
 * listing is dropped (the unscoped one never is).
 */
export const MAX_CACHED_SCOPES = 64;

/** The most databases one page view fetches a scoped listing for (one per distinct row database). */
export const MAX_SCOPED_DATABASES_PER_VIEW = 25;

// Module-level cache for SPA session-wide persistence: one listing per scope, "" being the unscoped
// one. Only a successful fetch stays cached.
const cachedPromises = new Map<string, Promise<FetchResult>>();

/**
 * Test helper to reset the module-level cache between tests.
 * @internal
 */
export function __resetCache() {
    cachedPromises.clear();
}

// The suffix an archived asset's stored record carries on its database id; the scope is the live id.
const ARCHIVED_DATABASE_ID_SUFFIX = "#deleted";

function scopeKey(scope?: AllowedRoutesScope | null): string {
    let databaseId = scope?.databaseId || "";
    while (databaseId.endsWith(ARCHIVED_DATABASE_ID_SUFFIX)) {
        databaseId = databaseId.slice(0, -ARCHIVED_DATABASE_ID_SUFFIX.length);
    }
    if (!databaseId) return "";
    // Neither id can contain a NUL, so the key is unambiguous.
    return scope?.assetId ? `${databaseId}\u0000${scope.assetId}` : databaseId;
}

/** The listing for a scope key: the cached request, or a new one. */
function listingFor(key: string): Promise<FetchResult> {
    const cached = cachedPromises.get(key);
    if (cached) {
        cachedPromises.delete(key);
        cachedPromises.set(key, cached);
        return cached;
    }
    let promise: Promise<FetchResult>;
    if (!key) {
        promise = fetchAllowedApiRoutes() as Promise<FetchResult>;
    } else {
        const [databaseId, assetId] = key.split("\u0000");
        promise = fetchAllowedApiRoutes(
            assetId ? { databaseId, assetId } : { databaseId }
        ) as Promise<FetchResult>;
    }
    cachedPromises.set(key, promise);
    for (const oldest of cachedPromises.keys()) {
        if (cachedPromises.size <= MAX_CACHED_SCOPES) break;
        if (oldest !== "" && oldest !== key) cachedPromises.delete(oldest);
    }
    // Only a successful fetch is cached; a failure is dropped so the next caller retries instead of
    // pinning every action closed for the SPA session.
    const drop = () => {
        if (cachedPromises.get(key) === promise) cachedPromises.delete(key);
    };
    promise.then((result) => {
        const [success, data] = result || ([] as any);
        if (!(success && typeof data === "object" && data && "routes" in data)) drop();
    }, drop);
    return promise;
}

function listedRoutes(result: FetchResult | undefined): AllowedRoutesData | null {
    if (!result) return null;
    const [success, data] = result;
    if (success && typeof data === "object" && data && "routes" in data) {
        return data as AllowedRoutesData;
    }
    return null;
}

/**
 * Segment matcher for route templates.
 * Returns true if two paths match segment-by-segment. A {param} in the GRANTED route matches any
 * segment; a {param} in the queried path is a placeholder for a value and only matches a granted
 * {param}, so a concrete segment in a grant is never satisfied by an unrelated query param.
 */
function pathsMatch(templatePath: string, queryPath: string): boolean {
    const templateSegments = templatePath.split("/");
    const querySegments = queryPath.split("/");

    if (templateSegments.length !== querySegments.length) {
        return false;
    }

    for (let i = 0; i < templateSegments.length; i++) {
        const templateSeg = templateSegments[i];
        const querySeg = querySegments[i];

        if (templateSeg.startsWith("{") && templateSeg.endsWith("}")) {
            continue;
        }

        if (templateSeg !== querySeg) {
            return false;
        }
    }

    return true;
}

function routesAllow(routes: AllowedRoute[], method: string, pathTemplate: string): boolean {
    const upperMethod = method.toUpperCase();
    return routes.some((route) => {
        const routeMethodsUpper = route.methods.map((m) => m.toUpperCase());
        return routeMethodsUpper.includes(upperMethod) && pathsMatch(route.path, pathTemplate);
    });
}

/**
 * Whether the API lists `method` on `pathTemplate` for the caller, for code that is not a hook (a
 * predicate called once per asset). It reads the same unscoped, once-per-session listing that
 * `useAllowedRoutes()` without a scope reads. Undefined when the listing could not be read.
 */
export async function isApiRouteListed(
    method: string,
    pathTemplate: string
): Promise<boolean | undefined> {
    const data = listedRoutes(await listingFor(scopeKey(undefined)));
    return data ? routesAllow(data.routes, method, pathTemplate) : undefined;
}

/** Retries a failed check when the page regains focus or becomes visible, or a disabled control is pressed. */
function useRetryOnReturn(failed: boolean, loading: boolean, again: () => void) {
    useEffect(() => {
        if (!failed || loading) return;
        const onFocus = () => again();
        const onVisibility = () => {
            if (document.visibilityState === "visible") again();
        };
        const onClick = (event: MouseEvent) => {
            const target = event.target as Element | null;
            if (target?.closest?.('[aria-disabled="true"]')) again();
        };
        window.addEventListener("focus", onFocus);
        document.addEventListener("visibilitychange", onVisibility);
        document.addEventListener("click", onClick, true);
        return () => {
            window.removeEventListener("focus", onFocus);
            document.removeEventListener("visibilitychange", onVisibility);
            document.removeEventListener("click", onClick, true);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [failed, loading]);
}

/**
 * Hook to check if the current user is allowed to call a given API route.
 * Fetches the allowed routes once per SPA session and scope (module-level cached promises).
 * With a `scope` naming a database (and optionally an asset), the API decides each route with a
 * `{databaseId}` segment for those ids; pages that act on one database or asset pass it. Without
 * one, or before the page knows its database id, the listing is the unscoped one.
 * Returns { loading, failed, retry, can(method, pathTemplate), userId }.
 * `userId` is the signed-in user ID the API read the listing for, or undefined while loading and
 * after a failed fetch.
 * Fail-closed: while loading or on error, can() returns false. `failed` is true when the last fetch
 * failed, and `retry()` fetches again (a failed fetch is never cached). A failed check is also
 * retried on window focus, when the page becomes visible, and when a disabled control is pressed.
 */
export function useAllowedRoutes(scope?: AllowedRoutesScope | null) {
    const key = scopeKey(scope);
    const [loading, setLoading] = useState(true);
    const [routes, setRoutes] = useState<AllowedRoute[]>([]);
    const [userId, setUserId] = useState<string | undefined>(undefined);
    const [failed, setFailed] = useState(false);
    const [attempt, setAttempt] = useState(0);
    const loadedKey = useRef<string | null>(null);
    // The scope the held listing was read for. A render whose scope differs (the first render after
    // the scope changed, before the effect below clears the old listing) reads as loading.
    const [loadedFor, setLoadedFor] = useState<string | null>(null);

    useEffect(() => {
        let current = true;
        if (loadedKey.current !== key) {
            // A new scope: answer nothing from the previous scope's listing while this one loads.
            setLoading(true);
            setRoutes([]);
        }
        listingFor(key)
            .then((result) => {
                if (!current) return;
                const listing = listedRoutes(result);
                if (listing) {
                    setRoutes(listing.routes);
                    setUserId(
                        typeof listing.userId === "string" && listing.userId
                            ? listing.userId
                            : undefined
                    );
                    setFailed(false);
                } else {
                    setRoutes([]);
                    setUserId(undefined);
                    setFailed(true);
                }
                loadedKey.current = key;
                setLoadedFor(key);
            })
            .catch(() => {
                if (!current) return;
                setRoutes([]);
                setUserId(undefined);
                setFailed(true);
                loadedKey.current = key;
                setLoadedFor(key);
            })
            .finally(() => {
                if (current) setLoading(false);
            });
        return () => {
            current = false;
        };
    }, [attempt, key]);

    const retry = () => {
        setLoading(true);
        setAttempt((n) => n + 1);
    };

    useRetryOnReturn(failed, loading, retry);

    const settled = !loading && loadedFor === key;
    const can = (method: string, pathTemplate: string): boolean => {
        if (!settled) {
            return false;
        }
        return routesAllow(routes, method, pathTemplate);
    };

    return { loading: !settled, failed: loadedFor === key && failed, retry, can, userId };
}

type RowListing =
    | { state: "loading" }
    | { state: "failed" }
    | { state: "ready"; routes: AllowedRoute[] };

/**
 * The per-row form of `useAllowedRoutes` for a list whose rows belong to different databases (the
 * Databases list, the all-databases Pipelines and Workflows lists, the quarantine list). It fetches
 * one scoped listing per distinct database id among `databaseIds`, through the same cache, for at
 * most `MAX_SCOPED_DATABASES_PER_VIEW` databases; a row whose database is past that cap is answered
 * from the unscoped listing. `canFor(databaseId, method, pathTemplate)` answers for one row (fail
 * closed while its listing loads or after it failed); `can` is the unscoped answer, for page-level
 * actions such as a Create button.
 */
export function useAllowedRoutesByDatabase(databaseIds: Array<string | null | undefined>) {
    const unscoped = useAllowedRoutes();
    const distinct = Array.from(new Set(databaseIds.filter((id): id is string => !!id))).slice(
        0,
        MAX_SCOPED_DATABASES_PER_VIEW
    );
    const idsKey = distinct.join("\u0000");
    const [listings, setListings] = useState<Record<string, RowListing>>({});
    const [attempt, setAttempt] = useState(0);

    useEffect(() => {
        let current = true;
        const ids = idsKey ? idsKey.split("\u0000") : [];
        setListings((previous) => {
            const next: Record<string, RowListing> = {};
            for (const id of ids)
                next[id] = previous[id]?.state === "ready" ? previous[id] : { state: "loading" };
            return next;
        });
        for (const id of ids) {
            listingFor(scopeKey({ databaseId: id }))
                .then((result) => {
                    if (!current) return;
                    const listing = listedRoutes(result);
                    setListings((previous) => ({
                        ...previous,
                        [id]: listing
                            ? { state: "ready", routes: listing.routes }
                            : { state: "failed" },
                    }));
                })
                .catch(() => {
                    if (current)
                        setListings((previous) => ({ ...previous, [id]: { state: "failed" } }));
                });
        }
        return () => {
            current = false;
        };
    }, [idsKey, attempt]);

    const rowStates = Object.values(listings);
    const rowsLoading = rowStates.some((listing) => listing.state === "loading");
    const rowsFailed = rowStates.some((listing) => listing.state === "failed");
    const retry = () => {
        unscoped.retry();
        setAttempt((n) => n + 1);
    };
    useRetryOnReturn(rowsFailed, rowsLoading, () => setAttempt((n) => n + 1));

    const scoped = (databaseId: string | null | undefined): RowListing | null =>
        databaseId && distinct.includes(databaseId)
            ? listings[databaseId] || { state: "loading" }
            : null;

    const canFor = (
        databaseId: string | null | undefined,
        method: string,
        pathTemplate: string
    ): boolean => {
        const listing = scoped(databaseId);
        if (!listing) return unscoped.can(method, pathTemplate);
        return listing.state === "ready" && routesAllow(listing.routes, method, pathTemplate);
    };
    const loadingFor = (databaseId: string | null | undefined): boolean => {
        const listing = scoped(databaseId);
        return listing ? listing.state === "loading" : unscoped.loading;
    };
    const failedFor = (databaseId: string | null | undefined): boolean => {
        const listing = scoped(databaseId);
        return listing ? listing.state === "failed" : unscoped.failed;
    };

    return {
        loading: unscoped.loading,
        failed: unscoped.failed,
        can: unscoped.can,
        userId: unscoped.userId,
        retry,
        canFor,
        loadingFor,
        failedFor,
    };
}
