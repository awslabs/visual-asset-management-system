/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { toRequestBody } from "./dslTypes";
import {
    ASSET_FILTER_MAX,
    buildFormatsRequest,
    buildIncludedAssets,
    buildTotalsRequest,
    countSentence,
    withAssetFilter,
} from "./includedAssets";

describe("the aggregate requests", () => {
    it("serialise to a valid DSL body (no SQL, file_index only)", () => {
        for (const request of [buildTotalsRequest(), buildFormatsRequest()]) {
            const body = toRequestBody(request) as Record<string, unknown>;
            expect(body.table).toBe("file_index");
            expect(body.mode).toBe("aggregate");
            expect(JSON.stringify(body).toLowerCase()).not.toContain("select ");
        }
    });

    it("group the totals by asset and count the files read as tables from record_count", () => {
        const request = buildTotalsRequest();
        expect(request.groupBy).toEqual([{ column: "asset_id" }]);
        const aliases = (request.select ?? []).map((s) => (s.kind === "aggregate" ? s.as : s.kind));
        expect(aliases).toEqual(["column", "file_count", "table_file_count", "last_cataloged"]);
        const tableFiles = (request.select ?? []).find(
            (s) => s.kind === "aggregate" && s.as === "table_file_count"
        );
        expect(tableFiles).toMatchObject({ fn: "count", ref: { column: "record_count" } });
    });

    it("read formats only over files with a record count", () => {
        expect(buildFormatsRequest().where).toEqual({
            kind: "null",
            ref: { column: "record_count" },
            negate: true,
        });
    });
});

describe("buildIncludedAssets", () => {
    const totals = {
        columns: [
            { name: "asset_id" },
            { name: "file_count" },
            { name: "table_file_count" },
            { name: "last_cataloged" },
        ],
        rows: [
            ["a1", "12", "3", "2026-12-01T10:00:00Z"],
            ["a2", 4, 0, null],
            [null, 1, 0, null],
        ],
    };

    it("merges the formats, sorts them and tolerates strings, nulls and a row without an asset", () => {
        const formats = {
            columns: [{ name: "asset_id" }, { name: "format" }, { name: "file_count" }],
            rows: [
                ["a1", "parquet", 2],
                ["a1", "csv", 1],
            ],
        };
        expect(buildIncludedAssets(totals, formats)).toEqual([
            {
                assetId: "a1",
                fileCount: 12,
                tableFileCount: 3,
                tableFormats: ["csv", "parquet"],
                lastCataloged: "2026-12-01T10:00:00Z",
            },
            {
                assetId: "a2",
                fileCount: 4,
                tableFileCount: 0,
                tableFormats: [],
                lastCataloged: undefined,
            },
        ]);
    });

    it("gives the list without formats when that query failed", () => {
        expect(buildIncludedAssets(totals)[0].tableFormats).toEqual([]);
    });
});

describe("withAssetFilter", () => {
    it("leaves the request as it is for no ids or another table", () => {
        const request = { table: "file_index" };
        expect(withAssetFilter(request, [])).toBe(request);
        const other = { table: "imu" };
        expect(withAssetFilter(other, ["a1"])).toBe(other);
    });

    it("adds an asset_id IN condition, joined to an existing one with all-of", () => {
        const filter = { kind: "in", ref: { column: "asset_id" }, literals: ["a1", "a2"] };
        expect(withAssetFilter({ table: "file_index" }, ["a1", "a2"]).where).toEqual(filter);
        const where = {
            kind: "cmp" as const,
            ref: { column: "format" },
            op: "eq" as const,
            literal: "csv",
        };
        expect(withAssetFilter({ table: "file_index", where }, ["a1", "a2"]).where).toEqual({
            kind: "and",
            args: [where, filter],
        });
    });

    it("keeps the limit at the DSL's IN bound", () => {
        expect(ASSET_FILTER_MAX).toBe(100);
    });
});

describe("countSentence", () => {
    it("says at least when the count was cut", () => {
        expect(countSentence(5000, true, "asset", "assets", "database")).toBe(
            "At least 5000 assets in this database have a Data Catalog that you may read."
        );
    });
    it("uses the singular for one", () => {
        expect(countSentence(1, false, "asset", "assets", "database")).toBe(
            "1 asset in this database has a Data Catalog that you may read."
        );
    });
});
