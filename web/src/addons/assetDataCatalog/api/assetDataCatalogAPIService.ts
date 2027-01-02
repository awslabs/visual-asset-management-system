/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient, ApiError, isRequestBlocked } from "../../../services/apiClient";
import { NETWORK_FAILURE_MESSAGE, isNetworkFailure } from "../../../services/networkFailure";
import { ROS2_KIND_ID_PREFIX, ros2KindId } from "../constants";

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
    /** Why a DATA_CATALOG_QUERY_INVALID answer refused, when the API says (for example `tableNotJoinable`). */
    reason?: string;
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
    /** The start warnings (the core job's progress carries them after its first read). */
    warnings?: string[];
    /** A logical-table query only (the job's progress): assets read, left out by reason, and readable. */
    assetsIncluded?: number;
    assetsExcluded?: Record<string, number>;
    assetsReadable?: number;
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
        // A query job's refusal carries the summary limit in its `details` (core Jobs contract item 37).
        const details =
            body?.details && typeof body.details === "object" ? (body.details as any) : {};
        const maxAssets = details.maxAssetsPerSummary ?? body?.maxAssetsPerSummary;
        const inScope = details.assetsInScope ?? body?.assetsInScope;
        if (typeof maxAssets === "number") failure.maxAssetsPerSummary = maxAssets;
        if (typeof inScope === "number") failure.assetsInScope = inScope;
        const reason = details.reason ?? body?.reason;
        if (typeof reason === "string") failure.reason = reason;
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

/** The kind of a catalog query job: a query starts, is read and is cancelled through the core job routes. */
export const DATA_CATALOG_QUERY_JOB_KIND = "addon.assetDataCatalog.query";

const QUERY_TERMINAL = new Set(["SUCCEEDED", "FAILED", "CANCELLED"]);
const RUNTIME_CAP_MESSAGE = "The query ran past the runtime cap and was stopped.";

/** A catalog query job (the core job view) as the query status the panels show; the query id is the job id. */
export function queryFromJob(job: CoreJob): DataCatalogQueryStatus {
    const progress = job.progress ?? {};
    const params = job.params ?? {};
    const query = (params.query ?? {}) as Record<string, unknown>;
    const terminal = QUERY_TERMINAL.has(job.state);
    const warnings = Array.isArray(progress.warnings)
        ? (progress.warnings as unknown[]).filter((w): w is string => typeof w === "string")
        : [];
    return {
        queryId: job.jobId,
        status: job.state as DataCatalogQueryStatus["status"],
        scope: {
            databaseId: job.databaseId ?? "",
            assetId: job.assetId ?? null,
            assetCount: typeof progress.assetCount === "number" ? progress.assetCount : 0,
        },
        mode:
            typeof progress.mode === "string"
                ? progress.mode
                : typeof query.mode === "string"
                ? query.mode
                : "rows",
        dataScannedInBytes:
            terminal && typeof progress.dataScannedInBytes === "number"
                ? progress.dataScannedInBytes
                : null,
        code: job.state === "FAILED" ? job.stateReason ?? null : null,
        message:
            job.state === "CANCELLED" && job.stateReason === "runtimeCap"
                ? RUNTIME_CAP_MESSAGE
                : null,
        createdAt: job.createdAt ?? "",
        completedAt: terminal ? job.endedAt ?? null : null,
        warnings,
        ...unionCounts(progress),
    };
}

/** A logical-table query's asset counts from the job's progress (counts, never asset ids). */
function unionCounts(
    progress: Record<string, unknown>
): Pick<DataCatalogQueryStatus, "assetsIncluded" | "assetsExcluded" | "assetsReadable"> {
    const counts: Pick<
        DataCatalogQueryStatus,
        "assetsIncluded" | "assetsExcluded" | "assetsReadable"
    > = {};
    if (typeof progress.assetsIncluded === "number")
        counts.assetsIncluded = progress.assetsIncluded;
    if (typeof progress.assetsReadable === "number")
        counts.assetsReadable = progress.assetsReadable;
    const excluded = progress.assetsExcluded;
    if (excluded && typeof excluded === "object" && !Array.isArray(excluded)) {
        const byReason: Record<string, number> = {};
        for (const [reason, count] of Object.entries(excluded as Record<string, unknown>)) {
            if (typeof count === "number") byReason[reason] = count;
        }
        counts.assetsExcluded = byReason;
    }
    return counts;
}

/**
 * Starts a query job on one of the add-on's two query routes (the core jobs service serves them as the kind's create
 * routes; the body is the query), so the query literals stay under the add-on path the web ACL exemption covers.
 */
const startQueryJob = async (
    path: string,
    body: DataCatalogQueryBody
): Promise<DataCatalogResult<{ queryId: string; status: string; warnings: string[] }>> =>
    mapResult(
        await call<CoreJob>(() => apiClient.post(path, { body, retryOnThrottle: false })),
        (job) => ({ queryId: job.jobId, status: job.state, warnings: [] as string[] })
    );

/** Start a query on one asset (a core job with asset scope): no retry on a 429, the user decides. */
export const startAssetDataCatalogQuery = (
    databaseId: string,
    assetId: string,
    body: DataCatalogQueryBody
): Promise<DataCatalogResult<{ queryId: string; status: string; warnings: string[] }>> =>
    startQueryJob(assetPath(databaseId, assetId, "queries"), body);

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

/** Start a query across a database (a database-level core job): no retry on a 429. */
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
         * read that hold the table. A query job's start answers none of them; they come with the job's
         * reads (see `queryFromJob`).
         */
        assetsIncluded?: number | null;
        assetsExcluded?: Record<string, number> | null;
        assetsReadable?: number | null;
    }>
> => startQueryJob(databasePath(databaseId, "queries"), body);

/** A query's status: its job (`GET /jobs/{jobId}`), which the API brings up to date. */
export const getDataCatalogQuery = async (
    queryId: string,
    options?: DataCatalogCallOptions
): Promise<DataCatalogResult<DataCatalogQueryStatus>> =>
    mapResult(
        await call<CoreJob>(() =>
            apiClient.get(`jobs/${encodeURIComponent(queryId)}`, { signal: options?.signal })
        ),
        queryFromJob
    );

/** Cancel a query: cancel its job (`POST /jobs/{jobId}/cancel`, the owner only). */
export const cancelDataCatalogQuery = async (
    queryId: string,
    options?: DataCatalogCallOptions
): Promise<DataCatalogResult<{ queryId: string; status: string }>> =>
    mapResult(
        await call<CoreJob>(() =>
            apiClient.post(`jobs/${encodeURIComponent(queryId)}/cancel`, {
                signal: options?.signal,
            })
        ),
        (job) => ({ queryId: job.jobId, status: job.state })
    );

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

// ROS 2 jobs ---------------------------------------------------------------------------------------

export type Ros2JobState =
    | "submitted"
    | "running"
    | "succeeded"
    | "capped"
    | "failed"
    | "cancelled";
export interface Ros2JobOutput {
    /** The output id a download link takes (core `POST /jobs/{jobId}/outputs/{outputId}/url`). */
    id?: string;
    key: string;
    bytes: number;
}
export interface Ros2Job {
    jobId: string;
    databaseId: string;
    assetId: string;
    kind: string;
    state: Ros2JobState | string;
    relativeFileKey: string;
    versionId: string;
    createdBy: string;
    createdAt: string;
    updatedAt: string;
    reason?: string;
    detail?: unknown;
    stats?: Record<string, unknown>;
    outputs?: Ros2JobOutput[];
    outputsNextStart?: number;
    outputCount?: number;
    outputBytes?: number;
    outputsTruncated?: boolean;
    params?: Record<string, unknown>;
    caps?: Record<string, number>;
    promotions?: Record<string, unknown>[];
}
export interface Ros2JobStartBody {
    kind: string;
    relativeFileKey: string;
    versionId?: string;
    params?: Record<string, unknown>;
    caps?: Record<string, number>;
}
export interface Ros2PromoteSkip {
    key: string;
    reason: string;
}
/**
 * One batch of the promote route, as `dataCatalogRos2Jobs._promote` answers it: `copied` is the list of output keys
 * (relative to the job's folder) this call copied, `skipped` the outputs it left with their reason, and `total` the
 * number of outputs the promotion covers (all calls together). `nextStart` is present while outputs remain.
 */
export interface Ros2PromoteBatch {
    jobId: string;
    destinationFolder: string;
    copied: string[];
    skipped: Ros2PromoteSkip[];
    total: number;
    nextStart?: number;
}

/**
 * A job of the core Jobs framework as `/jobs` answers it (only the fields this panel reads). The panel shows
 * ROS 2 jobs in the add-on's own words, so `fromCoreJob` maps the framework's state and fields onto `Ros2Job`.
 */
interface CoreJob {
    jobId: string;
    kind: string;
    state: string;
    stateReason?: string | null;
    createdAt?: string | null;
    updatedAt?: string | null;
    endedAt?: string | null;
    databaseId?: string | null;
    assetId?: string | null;
    ownerUserId?: string;
    params?: Record<string, unknown>;
    progress?: Record<string, unknown>;
    capabilities?: { canCancel?: boolean };
}

const CORE_STATE: Record<string, Ros2JobState> = {
    QUEUED: "submitted",
    RUNNING: "running",
    SUCCEEDED: "succeeded",
    FAILED: "failed",
    CANCELLED: "cancelled",
    EXPIRED: "failed",
};

/** A core job of a ROS 2 kind as the panel shows it; `canCancel` is the API's advisory decision. */
export function fromCoreJob(job: CoreJob): Ros2Job & { canCancel: boolean } {
    const params = job.params ?? {};
    const state =
        job.state === "SUCCEEDED" && job.stateReason === "capped"
            ? "capped"
            : CORE_STATE[job.state] ?? job.state;
    const progress = job.progress ?? {};
    return {
        jobId: job.jobId,
        databaseId: job.databaseId ?? "",
        assetId: job.assetId ?? "",
        kind: job.kind.startsWith(ROS2_KIND_ID_PREFIX)
            ? job.kind.slice(ROS2_KIND_ID_PREFIX.length)
            : job.kind,
        state,
        relativeFileKey: typeof params.relativeFileKey === "string" ? params.relativeFileKey : "",
        versionId: typeof params.versionId === "string" ? params.versionId : "",
        createdBy: job.ownerUserId ?? "",
        createdAt: job.createdAt ?? "",
        updatedAt: job.updatedAt ?? "",
        reason: job.stateReason && job.stateReason !== "capped" ? job.stateReason : undefined,
        outputCount: typeof progress.outputCount === "number" ? progress.outputCount : undefined,
        outputBytes: typeof progress.outputBytes === "number" ? progress.outputBytes : undefined,
        params: params.params as Record<string, unknown> | undefined,
        caps: params.caps as Record<string, number> | undefined,
        canCancel: job.capabilities?.canCancel === true,
    };
}

const mapResult = <T, U>(result: DataCatalogResult<T>, map: (body: T) => U): DataCatalogResult<U> =>
    (result[0] ? [true, map(result[1] as T)] : result) as unknown as DataCatalogResult<U>;

const addonJobPath = (databaseId: string, assetId: string, jobId: string, tail: string) =>
    assetPath(databaseId, assetId, `jobs/${jobId}/${tail}`);

/** The caller's ROS 2 jobs on the asset, newest first (core `GET /jobs`, one page of 100). */
export const listRos2Jobs = async (
    databaseId: string,
    assetId: string,
    options?: DataCatalogCallOptions
): Promise<DataCatalogResult<{ jobs: Ros2Job[]; truncated?: boolean }>> =>
    mapResult(
        await call<{ Items?: CoreJob[]; NextToken?: string }>(() =>
            apiClient.get("jobs", {
                queryStringParameters: { databaseId, assetId, pageSize: "100" },
                signal: options?.signal,
            })
        ),
        (body) => ({
            jobs: (body.Items ?? [])
                .filter((job) => job.kind.startsWith(ROS2_KIND_ID_PREFIX))
                .map(fromCoreJob),
            truncated: !!body.NextToken,
        })
    );

/** A ROS 2 job's report with one page of outputs (the add-on's outputs route). */
export const getRos2Job = (
    databaseId: string,
    assetId: string,
    jobId: string,
    page?: { outputsStart?: number; outputsPageSize?: number },
    options?: DataCatalogCallOptions
): Promise<DataCatalogResult<Ros2Job>> => {
    const parameters: Record<string, string> = {};
    if (page?.outputsStart !== undefined) parameters.outputsStart = String(page.outputsStart);
    if (page?.outputsPageSize !== undefined) {
        parameters.outputsPageSize = String(page.outputsPageSize);
    }
    return call(() =>
        apiClient.get(addonJobPath(databaseId, assetId, jobId, "outputs"), {
            queryStringParameters: parameters,
            signal: options?.signal,
        })
    );
};

/** Start a ROS 2 job (core `POST /jobs`): no retry on a 429 (the active-job limit), the user decides. */
export const startRos2Job = async (
    databaseId: string,
    assetId: string,
    body: Ros2JobStartBody
): Promise<DataCatalogResult<Ros2Job>> => {
    const { kind, ...rest } = body;
    return mapResult(
        await call<CoreJob>(() =>
            apiClient.post("jobs", {
                body: { kind: ros2KindId(kind), params: { databaseId, assetId, ...rest } },
                retryOnThrottle: false,
            })
        ),
        fromCoreJob
    );
};

/** Cancel a ROS 2 job (core `POST /jobs/{jobId}/cancel`; the owner only). */
export const cancelRos2Job = async (
    _databaseId: string,
    _assetId: string,
    jobId: string
): Promise<DataCatalogResult<Ros2Job>> =>
    mapResult(
        await call<CoreJob>(() => apiClient.post(`jobs/${encodeURIComponent(jobId)}/cancel`, {})),
        fromCoreJob
    );

/** One batch of the add-on's promote route; `start` continues a promotion into the same folder. */
export const promoteRos2Job = (
    databaseId: string,
    assetId: string,
    jobId: string,
    body: { destinationFolder?: string; keys?: string[] },
    start?: number
): Promise<DataCatalogResult<Ros2PromoteBatch>> =>
    call(() =>
        apiClient.post(addonJobPath(databaseId, assetId, jobId, "promote"), {
            body,
            queryStringParameters: start !== undefined ? { start: String(start) } : {},
            retryOnThrottle: false,
        })
    );

/** The most `listFiles` pages one bag listing reads before it stops and says the list is cut. */
export const BAG_LISTING_PAGE_LIMIT = 10;
const BAG_SUFFIXES = [".mcap", ".db3", ".db3.zstd"];

/**
 * The asset's bag files (`.mcap`, `.db3`, `.db3.zstd`), as the core file list route returns them (`relativePath`,
 * starting with `/`), outside `.vams-catalog/`. It reads at most `BAG_LISTING_PAGE_LIMIT` pages; `truncated` says it
 * stopped early. A choice list for the start form only: the start route resolves and checks the path itself.
 */
export const listAssetBagFiles = (
    databaseId: string,
    assetId: string
): Promise<DataCatalogResult<{ paths: string[]; truncated: boolean }>> =>
    call(async () => {
        const paths: string[] = [];
        let token: string | undefined;
        for (let page = 0; page < BAG_LISTING_PAGE_LIMIT; page += 1) {
            const parameters: Record<string, string> = { basic: "true" };
            if (token) parameters.startingToken = token;
            const response: any = await apiClient.get(
                `database/${databaseId}/assets/${assetId}/listFiles`,
                { queryStringParameters: parameters }
            );
            const items: any[] = response?.items ?? response?.message?.Items ?? [];
            for (const item of items) {
                const path = item?.relativePath;
                if (
                    typeof path === "string" &&
                    !item?.isFolder &&
                    path.startsWith("/") &&
                    !path.toLowerCase().startsWith("/.vams-catalog/") &&
                    BAG_SUFFIXES.some((suffix) => path.toLowerCase().endsWith(suffix))
                ) {
                    paths.push(path);
                }
            }
            token = response?.NextToken ?? response?.message?.NextToken ?? undefined;
            if (!token) return { paths: paths.sort(), truncated: false };
        }
        return { paths: paths.sort(), truncated: true };
    });
