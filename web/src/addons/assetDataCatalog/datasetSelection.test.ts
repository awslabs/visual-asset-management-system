/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as api from "./api/assetDataCatalogAPIService";
import { deriveTimeRange, lookupFileStartNs, toDatasetFiles } from "./datasetSelection";
import type { DataCatalogQueryRequest, Predicate } from "./dslTypes";

jest.mock("./api/assetDataCatalogAPIService", () => ({
    startAssetDataCatalogQuery: jest.fn(),
    startDatabaseDataCatalogQuery: jest.fn(),
    getDataCatalogQuery: jest.fn(),
    getDataCatalogQueryResults: jest.fn(),
}));

const resolved = (relativeFileKey: string, versionId: string | null = null) => ({
    databaseId: "db1",
    assetId: "a1",
    relativeFileKey,
    versionId,
});

describe("toDatasetFiles", () => {
    it("maps relativeFileKey to key, the last segment to filename, and drops a null version", () => {
        expect(toDatasetFiles([resolved("/a/clip.mp4")])[0]).toEqual({
            filename: "clip.mp4",
            key: "/a/clip.mp4",
            isDirectory: false,
            assetId: "a1",
            databaseId: "db1",
        });
        expect(toDatasetFiles([resolved("/x.mp4", "v1")])[0].versionId).toBe("v1");
    });
    it.each([
        ["/a/clip.mp4", "clip.mp4"],
        ["//x.mp4", "x.mp4"],
        ["/a//b.mp4", "b.mp4"],
        ["/ a .mp4", " a .mp4"],
    ])("keeps the key as A9 gave it: %j", (key, filename) => {
        const [file] = toDatasetFiles([resolved(key)]);
        expect(file.key).toBe(key);
        expect(file.filename).toBe(filename);
    });
});

const withWhere = (where: Predicate): DataCatalogQueryRequest => ({ table: "t", where });
const range = (from: any, to: any): Predicate => ({
    kind: "timeRange",
    ref: { column: "ts" },
    from,
    to,
});

describe("deriveTimeRange", () => {
    it("reads a top-level timeRange with bigint literals as digits", () =>
        expect(
            deriveTimeRange(withWhere(range(1730000000123456789n, 1730000009999999999n)))
        ).toEqual({
            startNs: "1730000000123456789",
            endNs: "1730000009999999999",
        }));
    it("reads a timeRange inside a top-level and", () =>
        expect(
            deriveTimeRange(
                withWhere({
                    kind: "and",
                    args: [
                        { kind: "null", ref: { column: "x" } },
                        range(
                            { kind: "timestamp", value: "2024-10-27T03:33:20.123Z" },
                            { kind: "timestamp", value: "2024-10-27T03:33:21.000Z" }
                        ),
                    ],
                })
            )
        ).toEqual({ startNs: "1730000000123000000", endNs: "1730000001000000000" }));
    it("reads a date as midnight UTC", () =>
        expect(
            deriveTimeRange(
                withWhere(
                    range(
                        { kind: "date", value: "1970-01-02" },
                        { kind: "date", value: "1970-01-03" }
                    )
                )
            )
        ).toEqual({ startNs: "86400000000000", endNs: "172800000000000" }));
    it("returns nothing without a timeRange or with an unreadable bound", () => {
        expect(deriveTimeRange({ table: "t" })).toBeUndefined();
        expect(deriveTimeRange(withWhere({ kind: "null", ref: { column: "x" } }))).toBeUndefined();
        expect(deriveTimeRange(withWhere(range("a", "b")))).toBeUndefined();
        expect(
            deriveTimeRange(withWhere({ kind: "or", args: [range(1n, 2n), range(3n, 4n)] }))
        ).toBeUndefined();
    });
});

describe("lookupFileStartNs", () => {
    const files = toDatasetFiles([resolved("/a.mp4"), resolved("/b.mp4"), resolved("/c.mp4")]);
    beforeEach(() => {
        jest.useFakeTimers();
        (api.startAssetDataCatalogQuery as jest.Mock).mockResolvedValue([
            true,
            { queryId: "q1", status: "QUEUED" },
        ]);
        (api.startDatabaseDataCatalogQuery as jest.Mock).mockResolvedValue([
            true,
            { queryId: "q1", status: "QUEUED" },
        ]);
        (api.getDataCatalogQuery as jest.Mock).mockResolvedValue([true, { status: "SUCCEEDED" }]);
    });
    afterEach(() => jest.useRealTimers());

    const run = async (scope: { databaseId: string; assetId?: string }) => {
        const promise = lookupFileStartNs(scope, files);
        await jest.advanceTimersByTimeAsync(20000);
        return promise;
    };

    it("issues one rows query on file_index with an in on relative_key", async () => {
        (api.getDataCatalogQueryResults as jest.Mock).mockResolvedValue([
            true,
            {
                columns: [
                    { name: "asset_id" },
                    { name: "relative_key" },
                    { name: "start_time_ns" },
                ],
                rows: [
                    ["a1", "/a.mp4", "1730000000123456789"],
                    ["a1", "/b.mp4", 5],
                ],
            },
        ]);
        expect(await run({ databaseId: "db1", assetId: "a1" })).toEqual({
            "/a.mp4": "1730000000123456789",
            "/b.mp4": "5",
        });
        expect(api.startAssetDataCatalogQuery).toHaveBeenCalledTimes(1);
        const body = (api.startAssetDataCatalogQuery as jest.Mock).mock.calls[0][2];
        expect(body).toMatchObject({
            table: "file_index",
            mode: "rows",
            where: {
                kind: "in",
                ref: { column: "relative_key" },
                literals: ["/a.mp4", "/b.mp4", "/c.mp4"],
            },
        });
    });

    it("omits a key two assets share with different start times and a file with no start", async () => {
        (api.getDataCatalogQueryResults as jest.Mock).mockResolvedValue([
            true,
            {
                columns: [
                    { name: "asset_id" },
                    { name: "relative_key" },
                    { name: "start_time_ns" },
                ],
                rows: [
                    ["a1", "/a.mp4", "10"],
                    ["a2", "/a.mp4", "20"],
                    ["a1", "/b.mp4", "7"],
                    ["a2", "/b.mp4", "7"],
                    ["a1", "/c.mp4", null],
                ],
            },
        ]);
        expect(await run({ databaseId: "db1" })).toEqual({ "/b.mp4": "7" });
        expect(api.startDatabaseDataCatalogQuery).toHaveBeenCalledTimes(1);
    });

    it("returns nothing when the query cannot start or fails", async () => {
        (api.startAssetDataCatalogQuery as jest.Mock).mockResolvedValue([
            false,
            { message: "x", blocked: false },
        ]);
        expect(await run({ databaseId: "db1", assetId: "a1" })).toEqual({});
        (api.startAssetDataCatalogQuery as jest.Mock).mockResolvedValue([
            true,
            { queryId: "q1", status: "QUEUED" },
        ]);
        (api.getDataCatalogQuery as jest.Mock).mockResolvedValue([true, { status: "FAILED" }]);
        expect(await run({ databaseId: "db1", assetId: "a1" })).toEqual({});
    });
});
