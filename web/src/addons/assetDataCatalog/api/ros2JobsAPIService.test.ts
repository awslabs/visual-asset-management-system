/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    cancelRos2Job,
    fromCoreJob,
    getRos2Job,
    listAssetBagFiles,
    listRos2Jobs,
    promoteRos2Job,
    startRos2Job,
} from "./assetDataCatalogAPIService";
import { DATA_CATALOG_API_ROUTES } from "../constants";

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockDel = jest.fn();

jest.mock("../../../services/apiClient", () => {
    class ApiError extends Error {
        status: number;
        body: any;
        constructor(message: string, status: number, body?: any) {
            super(message);
            this.status = status;
            this.body = body;
        }
    }
    return {
        ApiError,
        isRequestBlocked: () => false,
        apiClient: {
            get: (...a: any[]) => mockGet(...a),
            post: (...a: any[]) => mockPost(...a),
            del: (...a: any[]) => mockDel(...a),
        },
    };
});

// eslint-disable-next-line @typescript-eslint/no-var-requires
const { ApiError } = require("../../../services/apiClient");

/** The route template a call's path fills, as the API lists it (leading slash, {param} names). */
const template = (path: string) =>
    `/${path}`
        .replace(/\/database\/[^/]+/, "/database/{databaseId}")
        .replace(/\/assets\/[^/]+/, "/assets/{assetId}")
        .replace(/\/jobs\/(?!kinds|all-users)[^/]+/, "/jobs/{jobId}");

const CORE_JOB = {
    jobId: "01KDA1B2C3D4E5F6G7H8J9K0MN",
    kind: "addon.assetDataCatalog.ros2.camera",
    state: "SUCCEEDED",
    stateReason: "capped",
    createdAt: "t0",
    updatedAt: "t1",
    databaseId: "d",
    assetId: "a",
    params: {
        databaseId: "d",
        assetId: "a",
        relativeFileKey: "/b.mcap",
        caps: { maxFramesPerRun: 5 },
    },
    progress: { outputCount: 3, outputBytes: 12 },
    capabilities: { canCancel: false },
};

beforeEach(() => {
    jest.clearAllMocks();
    jest.spyOn(console, "log").mockImplementation(() => undefined);
    mockGet.mockResolvedValue({ Items: [] });
    mockPost.mockResolvedValue(CORE_JOB);
    mockDel.mockResolvedValue({});
});

test("each call fills the route the allowed-routes gate names", async () => {
    await listRos2Jobs("d", "a");
    expect(template(mockGet.mock.calls[0][0])).toBe(DATA_CATALOG_API_ROUTES.jobs);
    await getRos2Job("d", "a", "j");
    expect(template(mockGet.mock.calls[1][0])).toBe(DATA_CATALOG_API_ROUTES.jobOutputs);
    await cancelRos2Job("d", "a", "j");
    expect(template(mockPost.mock.calls[0][0])).toBe(DATA_CATALOG_API_ROUTES.jobCancel);
    await startRos2Job("d", "a", { kind: "camera", relativeFileKey: "b.mcap" });
    expect(template(mockPost.mock.calls[1][0])).toBe(DATA_CATALOG_API_ROUTES.jobs);
    await promoteRos2Job("d", "a", "j", {});
    expect(template(mockPost.mock.calls[2][0])).toBe(DATA_CATALOG_API_ROUTES.jobPromote);
    expect(mockDel).not.toHaveBeenCalled();
});

test("the list asks the core jobs of the asset and keeps only ROS 2 kinds", async () => {
    mockGet.mockResolvedValueOnce({
        Items: [CORE_JOB, { ...CORE_JOB, jobId: "other", kind: "core.zipDownload" }],
        NextToken: "more",
    });
    const [ok, body] = await listRos2Jobs("d", "a");
    expect(ok).toBe(true);
    expect(mockGet.mock.calls[0][1].queryStringParameters).toEqual({
        databaseId: "d",
        assetId: "a",
        pageSize: "100",
    });
    expect((body as any).jobs.map((j: any) => j.jobId)).toEqual([CORE_JOB.jobId]);
    expect((body as any).truncated).toBe(true);
});

test("a core job reads in the add-on's words, with the API's cancel decision", () => {
    expect(fromCoreJob(CORE_JOB)).toMatchObject({
        kind: "camera",
        state: "capped",
        relativeFileKey: "/b.mcap",
        outputCount: 3,
        outputBytes: 12,
        caps: { maxFramesPerRun: 5 },
        canCancel: false,
    });
    expect(fromCoreJob({ ...CORE_JOB, state: "QUEUED", stateReason: null }).state).toBe(
        "submitted"
    );
    expect(fromCoreJob({ ...CORE_JOB, state: "FAILED", stateReason: "jobFailed" })).toMatchObject({
        state: "failed",
        reason: "jobFailed",
    });
    expect(
        fromCoreJob({ ...CORE_JOB, state: "RUNNING", capabilities: { canCancel: true } }).canCancel
    ).toBe(true);
});

test("ids are passed raw for apiClient to encode", async () => {
    await getRos2Job("db/1", "a 1", "../j");
    expect(mockGet.mock.calls[0][0]).toBe(
        "addon/data-catalog/database/db/1/assets/a 1/jobs/../j/outputs"
    );
});

test("the job read sends the outputs page as strings", async () => {
    await getRos2Job("d", "a", "j", { outputsStart: 100, outputsPageSize: 50 });
    expect(mockGet.mock.calls[0][1].queryStringParameters).toEqual({
        outputsStart: "100",
        outputsPageSize: "50",
    });
});

test("a start sends the core create with the kind id, and neither it nor a promote retries a 429", async () => {
    const body = { kind: "conversion", relativeFileKey: "b.db3", params: { operation: "convert" } };
    await startRos2Job("d", "a", body);
    expect(mockPost.mock.calls[0][1]).toEqual({
        body: {
            kind: "addon.assetDataCatalog.ros2.conversion",
            params: {
                databaseId: "d",
                assetId: "a",
                relativeFileKey: "b.db3",
                params: { operation: "convert" },
            },
        },
        retryOnThrottle: false,
    });
    await promoteRos2Job("d", "a", "j", { destinationFolder: "out" }, 200);
    expect(mockPost.mock.calls[1][1]).toEqual({
        body: { destinationFolder: "out" },
        queryStringParameters: { start: "200" },
        retryOnThrottle: false,
    });
});

test("a refusal keeps the API's sentence and code", async () => {
    mockPost.mockRejectedValueOnce(
        new ApiError("This asset has the most ROS 2 jobs", 429, {
            message: "This asset has the most ROS 2 jobs",
            code: "ROS2_ACTIVE_JOB_LIMIT",
        })
    );
    const [ok, failure] = await startRos2Job("d", "a", {
        kind: "camera",
        relativeFileKey: "b.mcap",
    });
    expect(ok).toBe(false);
    expect(failure).toMatchObject({ status: 429, code: "ROS2_ACTIVE_JOB_LIMIT" });
});

test("the bag listing keeps bag files outside .vams-catalog/ and pages the core file list", async () => {
    mockGet
        .mockResolvedValueOnce({
            items: [
                { relativePath: "/bags/b.mcap", isFolder: false },
                { relativePath: "/bags/", isFolder: true },
                { relativePath: "/notes.txt", isFolder: false },
                { relativePath: "/.vams-catalog/ros2/j/out.mcap", isFolder: false },
            ],
            NextToken: "t1",
        })
        .mockResolvedValueOnce({
            items: [{ relativePath: "/a.DB3.zstd", isFolder: false }, { relativePath: 7 }],
        });
    const [ok, body] = await listAssetBagFiles("d", "a");
    expect(ok).toBe(true);
    expect(body).toEqual({ paths: ["/a.DB3.zstd", "/bags/b.mcap"], truncated: false });
    expect(mockGet.mock.calls[0][0]).toBe("database/d/assets/a/listFiles");
    expect(mockGet.mock.calls[1][1].queryStringParameters).toEqual({
        basic: "true",
        startingToken: "t1",
    });
});

test("the bag listing stops after its page limit and says so", async () => {
    mockGet.mockResolvedValue({ items: [], NextToken: "again" });
    const [ok, body] = await listAssetBagFiles("d", "a");
    expect(ok).toBe(true);
    expect((body as any).truncated).toBe(true);
    expect(mockGet).toHaveBeenCalledTimes(10);
});
