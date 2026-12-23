/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { toRequestBody } from "./dslTypes";
import {
    ASSET_FILTER_MAX,
    buildIncludedAssets,
    buildTableFilesRequest,
    buildTotalsRequest,
    countSentence,
    listedSentence,
    namesATable,
    splitAssetFilter,
    withAssetFilter,
} from "./includedAssets";

describe("the list requests", () => {
    it("serialise to a valid DSL body on file_index", () => {
        for (const request of [buildTotalsRequest(), buildTableFilesRequest()]) {
            const body = toRequestBody(request) as Record<string, unknown>;
            expect(body.table).toBe("file_index");
            expect(JSON.stringify(body).toLowerCase()).not.toContain("select ");
        }
    });

    it("group the totals by asset", () => {
        const request = buildTotalsRequest();
        expect(request.mode).toBe("aggregate");
        expect(request.groupBy).toEqual([{ column: "asset_id" }]);
        const aliases = (request.select ?? []).map((s) => (s.kind === "aggregate" ? s.as : s.kind));
        expect(aliases).toEqual(["column", "file_count", "last_cataloged"]);
    });

    it("read table_names per file, and never use record_count", () => {
        const request = buildTableFilesRequest();
        expect(request.mode).toBe("rows");
        const columns = (request.select ?? []).map((s) =>
            s.kind === "column" ? s.ref.column : ""
        );
        expect(columns).toEqual(["asset_id", "format", "table_names"]);
        const all = JSON.stringify([buildTotalsRequest(), request]);
        expect(all).not.toContain("record_count");
    });
});

describe("namesATable (the table_names rule)", () => {
    it.each([
        ['["data"]', true],
        ['["a","b"]', true],
        ["[]", false],
        [null, false],
        [undefined, false],
        ["not json", false],
        ['"data"', false],
        [["data"], true],
        [[], false],
    ])("%p -> %p", (value, expected) => {
        expect(namesATable(value)).toBe(expected);
    });
});

describe("buildIncludedAssets", () => {
    const totals = {
        columns: [{ name: "asset_id" }, { name: "file_count" }, { name: "last_cataloged" }],
        rows: [
            ["a1", "12", "2026-12-01T10:00:00Z"],
            ["a2", 4, null],
            [null, 1, null],
        ],
    };

    it("counts a file as a table file when table_names is not empty, whatever record_count says", () => {
        // A CSV with table_names ["data"] and no record count is a table file (the live finding).
        const files = {
            columns: [{ name: "asset_id" }, { name: "format" }, { name: "table_names" }],
            rows: [
                ["a1", "csv", '["data"]'],
                ["a1", "parquet", '["sales"]'],
                ["a1", "other", "[]"],
                ["a1", "csv", null],
                ["a2", "other", "[]"],
            ],
        };
        expect(buildIncludedAssets(totals, files)).toEqual([
            {
                assetId: "a1",
                fileCount: 12,
                tableFileCount: 2,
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

    it("gives the list without table files when that query failed", () => {
        expect(buildIncludedAssets(totals)[0].tableFileCount).toBe(0);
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

describe("listedSentence (N counted, M listed)", () => {
    it("names the counted assets with no indexed files", () => {
        expect(listedSentence(228, false, 196, "asset", "assets")).toBe(
            "228 assets have a Data Catalog that you may read; 196 of them have indexed files (listed below); the other 32 have no indexed files yet (still building, or no data files the catalog can read)."
        );
    });
    it("says nothing more when every counted asset is listed", () => {
        expect(listedSentence(2, false, 2, "asset", "assets")).toBe(
            "2 assets have a Data Catalog that you may read; 2 of them have indexed files (listed below)."
        );
    });
    it("uses the singular, and says at least for a cut count", () => {
        expect(listedSentence(1, false, 0, "asset", "assets")).toBe(
            "1 asset has a Data Catalog that you may read; 0 of them have indexed files (listed below); the other 1 has no indexed files yet (still building, or no data files the catalog can read)."
        );
        expect(listedSentence(5000, true, 4990, "asset", "assets")).toContain(
            "At least 5000 assets have"
        );
        expect(listedSentence(5000, true, 4990, "asset", "assets")).toContain(
            "; the others have no indexed files yet"
        );
    });
});

describe("splitAssetFilter (a recent query back into the form)", () => {
    const where = {
        kind: "cmp" as const,
        ref: { column: "format" },
        op: "eq" as const,
        literal: "csv",
    };

    it("is the reverse of withAssetFilter, alone and joined to a condition", () => {
        for (const request of [{ table: "file_index" }, { table: "file_index", where }]) {
            const split = splitAssetFilter(withAssetFilter(request, ["a1", "a2"]));
            expect(split.assetIds).toEqual(["a1", "a2"]);
            expect(split.request).toEqual(request);
        }
    });

    it("leaves a request the filter did not shape alone", () => {
        const user = {
            table: "file_index",
            where: {
                kind: "in" as const,
                ref: { column: "asset_id" },
                literals: ["a1"],
                negate: true,
            },
        };
        expect(splitAssetFilter(user)).toEqual({ request: user, assetIds: [] });
        expect(splitAssetFilter({ table: "file_index", where })).toEqual({
            request: { table: "file_index", where },
            assetIds: [],
        });
        expect(splitAssetFilter({ table: "imu" })).toEqual({
            request: { table: "imu" },
            assetIds: [],
        });
    });
});
