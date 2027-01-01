/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { NETWORK_FAILURE_MESSAGE } from "../../../services/networkFailure";
import {
    cancelDataCatalogQuery,
    getAssetDataCatalogStatus,
    getDataCatalogQuery,
    getDataCatalogQueryResults,
    getDatabaseDataCatalogSchema,
    getAssetDataCatalogSchema,
    reprocessAssetDataCatalog,
    resolveDataCatalogQueryFiles,
    startAssetDataCatalogQuery,
    startDatabaseDataCatalogQuery,
    toDataCatalogFailure,
} from "./assetDataCatalogAPIService";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockDel = jest.fn();

// The real module pulls in Amplify through authTokenUtils.
jest.mock("../../../services/apiClient", () => {
    class ApiError extends Error {
        status: number;
        body: any;
        constructor(message: string, status: number, body?: any) {
            super(message);
            this.name = "ApiError";
            this.status = status;
            this.body = body;
        }
    }
    return {
        ApiError,
        isRequestBlocked: (e: unknown) =>
            e instanceof ApiError && e.status === 403 && (e as any).body?.blockedBy === "waf",
        apiClient: {
            get: (...a: any[]) => mockGet(...a),
            post: (...a: any[]) => mockPost(...a),
            del: (...a: any[]) => mockDel(...a),
        },
    };
});

// eslint-disable-next-line @typescript-eslint/no-var-requires
const { ApiError } = require("../../../services/apiClient");

beforeEach(() => {
    jest.clearAllMocks();
    jest.spyOn(console, "log").mockImplementation(() => undefined);
    mockGet.mockResolvedValue({});
    mockPost.mockResolvedValue({});
    mockDel.mockResolvedValue({});
});

describe("scope too large refusal", () => {
    test("a query job's refusal carries the limit and the reason in its details", async () => {
        const { ApiError } = jest.requireMock("../../../services/apiClient");
        const failure = toDataCatalogFailure(
            new ApiError("A summary across assets reads at most 2 assets", 400, {
                message: "A summary across assets reads at most 2 assets",
                code: "DATA_CATALOG_SCOPE_TOO_LARGE",
                details: { maxAssetsPerSummary: 2, assetsInScope: 3 },
            })
        );
        expect(failure.maxAssetsPerSummary).toBe(2);
        expect(failure.assetsInScope).toBe(3);
        const joinable = toDataCatalogFailure(
            new ApiError("This table reads files in place", 400, {
                message: "This table reads files in place",
                code: "DATA_CATALOG_QUERY_INVALID",
                details: { reason: "tableNotJoinable" },
            })
        );
        expect(joinable.reason).toBe("tableNotJoinable");
    });

    test("the limit and the assets in scope are kept", () => {
        const error = new ApiError("refused", 400, {
            code: "DATA_CATALOG_SCOPE_TOO_LARGE",
            maxAssetsPerSummary: 250,
            assetsInScope: 900,
        });
        expect(toDataCatalogFailure(error)).toMatchObject({
            code: "DATA_CATALOG_SCOPE_TOO_LARGE",
            maxAssetsPerSummary: 250,
            assetsInScope: 900,
        });
    });
});

describe("paths", () => {
    test("each function calls the route path with the ids raw", async () => {
        await getAssetDataCatalogStatus("db1", "a1");
        expect(mockGet.mock.calls[0][0]).toBe("addon/data-catalog/database/db1/assets/a1/status");
        await getAssetDataCatalogSchema("db1", "a1");
        expect(mockGet.mock.calls[1][0]).toBe("addon/data-catalog/database/db1/assets/a1/schema");
        await getDatabaseDataCatalogSchema("db1");
        expect(mockGet.mock.calls[2][0]).toBe("addon/data-catalog/database/db1/schema");
        await reprocessAssetDataCatalog("db1", "a1");
        expect(mockPost.mock.calls[0][0]).toBe(
            "addon/data-catalog/database/db1/assets/a1/reprocess"
        );
    });

    test("a query starts, is read and is cancelled as a core job", async () => {
        const jobView = {
            jobId: "01KDA1B2C3D4E5F6G7H8J9K0MN",
            kind: "addon.assetDataCatalog.query",
            state: "SUCCEEDED",
            stateReason: null,
            databaseId: "db1",
            assetId: "a1",
            createdAt: "2027-01-01T00:00:00Z",
            endedAt: "2027-01-01T00:00:05Z",
            params: { databaseId: "db1", assetId: "a1", query: { table: "file_index" } },
            progress: { mode: "rows", assetCount: 1, dataScannedInBytes: 42, warnings: ["w"] },
        };
        mockPost.mockResolvedValue({ ...jobView, state: "QUEUED" });
        mockGet.mockResolvedValue(jobView);
        const body = { table: "file_index" };
        const [started, start] = await startAssetDataCatalogQuery("db1", "a1", body);
        expect(started).toBe(true);
        expect(start).toEqual({ queryId: jobView.jobId, status: "QUEUED", warnings: [] });
        expect(mockPost.mock.calls[0][0]).toBe("addon/data-catalog/database/db1/assets/a1/queries");
        expect(mockPost.mock.calls[0][1].body).toEqual(body);
        await startDatabaseDataCatalogQuery("db1", body);
        expect(mockPost.mock.calls[1][0]).toBe("addon/data-catalog/database/db1/queries");
        expect(mockPost.mock.calls[1][1].body).toEqual(body);
        const [, status] = await getDataCatalogQuery(jobView.jobId);
        expect(mockGet.mock.calls[0][0]).toBe(`jobs/${jobView.jobId}`);
        expect(status).toEqual({
            queryId: jobView.jobId,
            status: "SUCCEEDED",
            scope: { databaseId: "db1", assetId: "a1", assetCount: 1 },
            mode: "rows",
            dataScannedInBytes: 42,
            code: null,
            message: null,
            createdAt: "2027-01-01T00:00:00Z",
            completedAt: "2027-01-01T00:00:05Z",
            warnings: ["w"],
        });
        mockPost.mockResolvedValue({ ...jobView, state: "CANCELLED" });
        const [, cancelled] = await cancelDataCatalogQuery(jobView.jobId);
        expect(mockPost.mock.calls[2][0]).toBe(`jobs/${jobView.jobId}/cancel`);
        expect(cancelled).toEqual({ queryId: jobView.jobId, status: "CANCELLED" });
    });

    test("a logical-table query's asset counts come with the job's reads", async () => {
        mockGet.mockResolvedValue({
            jobId: "01KDA1B2C3D4E5F6G7H8J9K0MP",
            kind: "addon.assetDataCatalog.query",
            state: "RUNNING",
            databaseId: "db1",
            assetId: null,
            params: { databaseId: "db1", query: { table: "imu" } },
            progress: {
                mode: "rows",
                assetCount: 2,
                assetsIncluded: 2,
                assetsReadable: 3,
                assetsExcluded: { outOfTimeRange: 1, bad: "x" },
            },
        });
        const [, status] = await getDataCatalogQuery("01KDA1B2C3D4E5F6G7H8J9K0MP");
        expect(status).toMatchObject({
            assetsIncluded: 2,
            assetsReadable: 3,
            assetsExcluded: { outOfTimeRange: 1 },
        });
    });

    test("an id with # or ? is passed unchanged", async () => {
        await getAssetDataCatalogStatus("db#1", "a?1");
        expect(mockGet.mock.calls[0][0]).toBe("addon/data-catalog/database/db#1/assets/a?1/status");
    });

    test("results page values go in the query string", async () => {
        await getDataCatalogQueryResults("q1", { startingToken: "t", pageSize: 200 });
        expect(mockGet.mock.calls[0][0]).toBe("addon/data-catalog/queries/q1/results");
        expect(mockGet.mock.calls[0][1].queryStringParameters).toEqual({
            startingToken: "t",
            pageSize: "200",
        });
    });

    test("resolve sends its page in the POST body", async () => {
        await resolveDataCatalogQueryFiles("q1", { startingToken: "t", pageSize: 5 });
        expect(mockPost.mock.calls[0][0]).toBe("addon/data-catalog/queries/q1/resolve");
        expect(mockPost.mock.calls[0][1].body).toEqual({ startingToken: "t", pageSize: "5" });
    });
});

describe("options", () => {
    test("the two query starts do not retry on a throttle; the others pass no such option", async () => {
        await startAssetDataCatalogQuery("db1", "a1", {});
        await startDatabaseDataCatalogQuery("db1", {});
        expect(mockPost.mock.calls[0][1].retryOnThrottle).toBe(false);
        expect(mockPost.mock.calls[1][1].retryOnThrottle).toBe(false);
        await reprocessAssetDataCatalog("db1", "a1");
        await getDatabaseDataCatalogSchema("db1");
        expect(mockPost.mock.calls[2][1]).not.toHaveProperty("retryOnThrottle");
        expect(mockGet.mock.calls[0][1] ?? {}).not.toHaveProperty("retryOnThrottle");
    });

    test("A1, A7, A8 and A9 hand the caller's signal on", async () => {
        const { signal } = new AbortController();
        await getAssetDataCatalogStatus("d", "a", { signal });
        await getDataCatalogQuery("q", { signal });
        await getDataCatalogQueryResults("q", undefined, { signal });
        await cancelDataCatalogQuery("q", { signal });
        await resolveDataCatalogQueryFiles("q", undefined, { signal });
        expect(mockGet.mock.calls.map((c) => c[1].signal)).toEqual([signal, signal, signal]);
        expect(mockPost.mock.calls.map((c) => c[1].signal)).toEqual([signal, signal]);
    });
});

describe("toDataCatalogFailure", () => {
    test("a concurrency refusal keeps its code and Retry-After", () => {
        expect(
            toDataCatalogFailure(
                new ApiError("Too many concurrent queries. Retry later.", 429, {
                    code: "DATA_CATALOG_CONCURRENCY_LIMIT",
                    retryAfterSeconds: 5,
                })
            )
        ).toEqual({
            status: 429,
            code: "DATA_CATALOG_CONCURRENCY_LIMIT",
            retryAfterSeconds: 5,
            message: "Too many concurrent queries. Retry later.",
            blocked: false,
        });
    });

    test("a WAF block carries its request id", () => {
        const failure = toDataCatalogFailure(
            new ApiError("blocked (request ID r-1)", 403, { blockedBy: "waf", requestId: "r-1" })
        );
        expect(failure).toMatchObject({ status: 403, blocked: true, requestId: "r-1" });
    });

    test("the quarantine and disconnected-bucket refusals keep the API's sentence and no code", () => {
        const q = "Asset is quarantined and cannot be queried";
        expect(toDataCatalogFailure(new ApiError(q, 400, { message: q }))).toEqual({
            status: 400,
            message: q,
            blocked: false,
        });
        const m = "The storage bucket is not connected.";
        expect(toDataCatalogFailure(new ApiError(m, 409, { message: m }))).toEqual({
            status: 409,
            message: m,
            blocked: false,
        });
    });

    test("a request that got no reply is unanswered", () => {
        expect(toDataCatalogFailure(new TypeError("Failed to fetch"))).toEqual({
            message: NETWORK_FAILURE_MESSAGE,
            blocked: false,
            unanswered: true,
        });
    });

    test("a failed call resolves to [false, failure]", async () => {
        mockGet.mockRejectedValueOnce(new ApiError("nope", 500, {}));
        const [ok, failure] = await getAssetDataCatalogStatus("d", "a");
        expect(ok).toBe(false);
        expect((failure as any).status).toBe(500);
    });
});
