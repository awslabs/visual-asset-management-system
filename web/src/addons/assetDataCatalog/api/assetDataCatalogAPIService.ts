/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient, ApiError, isRequestBlocked } from "../../../services/apiClient";
import { NETWORK_FAILURE_MESSAGE, isNetworkFailure } from "../../../services/networkFailure";

export interface DataCatalogApiFailure {
    status?: number;
    code?: string;
    retryAfterSeconds?: number;
    message: string;
    blocked: boolean;
    requestId?: string;
    /** Set only when no response came back (isNetworkFailure). */
    unanswered?: true;
    /** A summary across assets above one statement: the limit and the readable holders in range. */
    maxAssetsPerSummary?: number;
    assetsInScope?: number;
}
export type DataCatalogResult<T> = [true, T] | [false, DataCatalogApiFailure];
export type DataCatalogQueryBody = Record<string, unknown>;
export type DataCatalogStatus = "notEnabled" | "building" | "ready" | "deregistered" | "failed";

export interface DataCatalogAssetStatus {
    databaseId: string;
    assetId: string;
    capabilityEnabled: boolean;
    catalogStatus: DataCatalogStatus;
    generation?: number | null;
    schemaHash?: string | null;
    schemaSource?: string | null;
    lastCatalogExecutionId?: string | null;
    lastCatalogCompletedAt?: string | null;
    tables: { table: string; source: string }[];
    failureReason?: string | null;
    /** Plain text naming the cause (for a folder conflict: how many objects of .vams-catalog/ are not catalog files, never their names). */
    failureDetail?: string | null;
    noTableReason?: "dataFilesAtAssetRoot" | "dataFilesSkipped" | "noLiveFiles" | null;
    rootDataFileCount?: number | null;
    folderDataFileCount?: number | null;
}
export interface DataCatalogColumn {
    name: string;
    type: string;
    nullable?: boolean;
    description?: string | null;
}
export interface DataCatalogSchemaTable {
    table: string;
    source?: string;
    /**
     * Database schema route only: how many assets the caller may read hold this logical table.
     * Unset for `file_index` and on the asset schema route.
     */
    assetCount?: number;
    /** With `assetCount`: the count is a lower bound (the API's time budget stopped the read). */
    assetCountTruncated?: boolean;
    columns: DataCatalogColumn[];
}
export interface DataCatalogQueryStatus {
    queryId: string;
    status: "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";
    scope: { databaseId: string; assetId: string | null; assetCount: number };
    mode?: string;
    dataScannedInBytes?: number | null;
    code?: string | null;
    message?: string | null;
    createdAt: string;
    completedAt?: string | null;
}
export interface DataCatalogResultsPage {
    columns: { name: string; type: string }[];
    rows: unknown[][];
    NextToken?: string | null;
    truncated: boolean;
    warnings: string[];
}
export interface DataCatalogResolvedFile {
    databaseId: string;
    assetId: string;
    relativeFileKey: string;
    versionId: string | null;
}
export type DataCatalogCallOptions = { signal?: AbortSignal };

export const DATA_CATALOG_CONCURRENCY_LIMIT = "DATA_CATALOG_CONCURRENCY_LIMIT";
export const DATA_CATALOG_BYTES_BUDGET_EXCEEDED = "DATA_CATALOG_BYTES_BUDGET_EXCEEDED";

/** Maps a thrown error to the failure the pages show; the API's own sentence is kept. */
export function toDataCatalogFailure(error: unknown): DataCatalogApiFailure {
    if (isNetworkFailure(error)) {
        return { message: NETWORK_FAILURE_MESSAGE, blocked: false, unanswered: true };
    }
    const failure: DataCatalogApiFailure = {
        message: (error as any)?.message || "Request failed",
        blocked: isRequestBlocked(error),
    };
    if (error instanceof ApiError) {
        failure.status = error.status;
        const body = error.body;
        if (typeof body?.code === "string") failure.code = body.code;
        if (typeof body?.retryAfterSeconds === "number") {
            failure.retryAfterSeconds = body.retryAfterSeconds;
        }
        if (typeof body?.maxAssetsPerSummary === "number") {
            failure.maxAssetsPerSummary = body.maxAssetsPerSummary;
        }
        if (typeof body?.assetsInScope === "number") failure.assetsInScope = body.assetsInScope;
        if (failure.blocked && typeof body?.requestId === "string") {
            failure.requestId = body.requestId;
        }
    }
    return failure;
}

async function call<T>(fn: () => Promise<T>): Promise<DataCatalogResult<T>> {
    try {
        return [true, await fn()];
    } catch (error) {
        console.log(error);
        return [false, toDataCatalogFailure(error)];
    }
}

// Ids are interpolated raw: apiClient.buildUrl encodes a path (web/CLAUDE.md).
const assetPath = (databaseId: string, assetId: string, tail: string) =>
    `addon/data-catalog/database/${databaseId}/assets/${assetId}/${tail}`;
const databasePath = (databaseId: string, tail: string) =>
    `addon/data-catalog/database/${databaseId}/${tail}`;
const queryPath = (queryId: string, tail?: string) =>
    `addon/data-catalog/queries/${queryId}${tail ? `/${tail}` : ""}`;

const pageParameters = (page?: { startingToken?: string; pageSize?: number }) => {
    const parameters: Record<string, string> = {};
    if (page?.startingToken) parameters.startingToken = page.startingToken;
    if (page?.pageSize !== undefined) parameters.pageSize = String(page.pageSize);
    return parameters;
};

/** The status route */
export const getAssetDataCatalogStatus = (
    databaseId: string,
    assetId: string,
    options?: DataCatalogCallOptions
): Promise<DataCatalogResult<DataCatalogAssetStatus>> =>
    call(() =>
        apiClient.get(assetPath(databaseId, assetId, "status"), { signal: options?.signal })
    );

/** The asset schema route */
export const getAssetDataCatalogSchema = (
    databaseId: string,
    assetId: string
): Promise<
    DataCatalogResult<{
        databaseId: string;
        assetId: string;
        schemaHash: string | null;
        tables: DataCatalogSchemaTable[];
    }>
> => call(() => apiClient.get(assetPath(databaseId, assetId, "schema")));

/** The reprocess route */
export const reprocessAssetDataCatalog = (
    databaseId: string,
    assetId: string,
    relativeFileKey?: string
): Promise<
    DataCatalogResult<{
        runId: string;
        executionGroupId?: string;
        status: "queued" | "alreadyQueued";
    }>
> =>
    call(() =>
        apiClient.post(assetPath(databaseId, assetId, "reprocess"), {
            body: relativeFileKey ? { relativeFileKey } : {},
        })
    );

/** The asset query start route: no retry on a 429, the user decides. */
export const startAssetDataCatalogQuery = (
    databaseId: string,
    assetId: string,
    body: DataCatalogQueryBody
): Promise<
    DataCatalogResult<{
        queryId: string;
        status: string;
        catalogStatus?: DataCatalogStatus;
        warnings: string[];
    }>
> =>
    call(() =>
        apiClient.post(assetPath(databaseId, assetId, "queries"), { body, retryOnThrottle: false })
    );

/** The database schema route */
export const getDatabaseDataCatalogSchema = (
    databaseId: string
): Promise<
    DataCatalogResult<{
        databaseId: string;
        tables: DataCatalogSchemaTable[];
        catalogedAssetCount: number;
        /** True only when the per-query asset cap or the time budget stopped the count (a lower bound). */
        catalogedAssetCountTruncated?: boolean;
        /** True when the time budget stopped table discovery: the logical table list may be missing some. */
        logicalTablesTruncated?: boolean;
    }>
> => call(() => apiClient.get(databasePath(databaseId, "schema")));

/** The database query start route: no retry on a 429. */
export const startDatabaseDataCatalogQuery = (
    databaseId: string,
    body: DataCatalogQueryBody
): Promise<
    DataCatalogResult<{
        queryId: string;
        status: string;
        warnings: string[];
        /**
         * A logical-table query only: the assets the statement reads and the assets it leaves out by
         * reason (counts, never ids). `assetsReadable` is the optional total of assets the caller may
         * read that hold the table.
         */
        assetsIncluded?: number | null;
        assetsExcluded?: Record<string, number> | null;
        assetsReadable?: number | null;
    }>
> =>
    call(() =>
        apiClient.post(databasePath(databaseId, "queries"), { body, retryOnThrottle: false })
    );

/** The query status route (GET) */
export const getDataCatalogQuery = (
    queryId: string,
    options?: DataCatalogCallOptions
): Promise<DataCatalogResult<DataCatalogQueryStatus>> =>
    call(() => apiClient.get(queryPath(queryId), { signal: options?.signal }));

/** The query cancel route (DELETE) */
export const cancelDataCatalogQuery = (
    queryId: string,
    options?: DataCatalogCallOptions
): Promise<DataCatalogResult<{ queryId: string; status: string }>> =>
    call(() => apiClient.del(queryPath(queryId), { signal: options?.signal }));

/** The results route */
export const getDataCatalogQueryResults = (
    queryId: string,
    page?: { startingToken?: string; pageSize?: number },
    options?: DataCatalogCallOptions
): Promise<DataCatalogResult<DataCatalogResultsPage>> =>
    call(() =>
        apiClient.get(queryPath(queryId, "results"), {
            queryStringParameters: pageParameters(page),
            signal: options?.signal,
        })
    );

/** The resolve route */
export const resolveDataCatalogQueryFiles = (
    queryId: string,
    page?: { startingToken?: string; pageSize?: number },
    options?: DataCatalogCallOptions
): Promise<DataCatalogResult<{ files: DataCatalogResolvedFile[]; NextToken?: string | null }>> =>
    call(() =>
        apiClient.post(queryPath(queryId, "resolve"), {
            body: pageParameters(page),
            signal: options?.signal,
        })
    );
