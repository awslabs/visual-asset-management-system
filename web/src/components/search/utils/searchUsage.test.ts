/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    SEARCH_USAGE_ASSET_COLUMNS,
    SEARCH_USAGE_FILE_COLUMNS,
    SEARCH_USAGE_HIDDEN_BY_DEFAULT,
    downloadsBounds,
    lastUploadBounds,
    usageFilterClauses,
    usageNlpFields,
    hitCount,
    isSearchUsageColumn,
    isSearchUsageCounter,
    searchUsageAvailable,
    withoutUnavailableUsageColumns,
} from "./searchUsage";
import {
    buildKeywordFilters,
    buildKeywordSearchRequest,
    buildNlpSearchRequest,
} from "../hooks/searchRequestBuilders";
import { DEFAULT_PREFERENCES } from "../types";
import type { SearchQuery } from "../types";

const query = (filters: any = {}): SearchQuery => ({
    query: "",
    filters: { _rectype: { label: "Assets", value: "asset" }, ...filters },
    metadataFilters: [],
    sort: [],
    pagination: { from: 0, size: 50 },
});

describe("searchUsageAvailable", () => {
    it("needs the switch; keyword search needs OpenSearch, natural-language search does not", () => {
        const on = { usageOn: true, useNoOpenSearch: false, searchMode: "keyword" as const };
        expect(searchUsageAvailable(on)).toBe(true);
        expect(searchUsageAvailable({ ...on, usageOn: false })).toBe(false);
        expect(searchUsageAvailable({ ...on, useNoOpenSearch: true })).toBe(false);
        expect(searchUsageAvailable({ ...on, searchMode: "nlp" })).toBe(true);
        expect(searchUsageAvailable({ ...on, searchMode: "nlp", useNoOpenSearch: true })).toBe(
            true
        );
        expect(searchUsageAvailable({ ...on, searchMode: "nlp", usageOn: false })).toBe(false);
    });
});

describe("usage columns", () => {
    it("are removed from the table when usage is not available", () => {
        const columns = ["str_assetname", "um_star", "num_um_dl_count", "metadata"];
        expect(withoutUnavailableUsageColumns(columns, false)).toEqual([
            "str_assetname",
            "metadata",
        ]);
        expect(withoutUnavailableUsageColumns(columns, true)).toEqual(columns);
    });

    it("tell the star from the counters, and show the star and downloads by default", () => {
        expect(isSearchUsageColumn("um_star")).toBe(true);
        expect(isSearchUsageCounter("um_star")).toBe(false);
        expect(isSearchUsageCounter("num_um_dl_count")).toBe(true);
        expect(isSearchUsageColumn("str_assetname")).toBe(false);
        expect(DEFAULT_PREFERENCES.assetTableColumns).toEqual(
            expect.arrayContaining(["um_star", "num_um_dl_count"])
        );
        // Everything else starts in the column preferences.
        const hiddenByDefault = SEARCH_USAGE_ASSET_COLUMNS.filter(
            (c) => !DEFAULT_PREFERENCES.assetTableColumns.includes(c)
        );
        expect(hiddenByDefault).toEqual([
            "num_um_ul_count",
            "num_um_fav_count",
            "num_um_wf_count",
            "num_um_dlviewer_count",
            "date_um_dl_last",
            "date_um_ul_last",
        ]);
        // Last Upload is an asset column that is hidden until chosen; files show the asset's star.
        expect(SEARCH_USAGE_HIDDEN_BY_DEFAULT).toEqual(["date_um_ul_last"]);
        expect(DEFAULT_PREFERENCES.assetTableColumns).not.toContain("date_um_ul_last");
        expect(SEARCH_USAGE_FILE_COLUMNS).not.toContain("date_um_ul_last");
        expect(SEARCH_USAGE_FILE_COLUMNS).toContain("um_star");
        expect(DEFAULT_PREFERENCES.fileTableColumns).toContain("um_star");
    });

    it("read a missing counter as no value, never zero", () => {
        expect(hitCount({ num_um_dl_count: 4 }, "num_um_dl_count")).toBe(4);
        expect(hitCount({}, "num_um_dl_count")).toBeNull();
        expect(hitCount({ num_um_dl_count: "x" }, "num_um_dl_count")).toBeNull();
    });
});

describe("keyword request with usage", () => {
    it("sends includeMetrics and favoritesOnly only when usage is available", () => {
        const q = query({ favoritesOnly: true });
        const on: any = buildKeywordSearchRequest(q, undefined, "both", "AND", { usage: true });
        expect(on.includeMetrics).toBe(true);
        expect(on.favoritesOnly).toBe(true);
        const off: any = buildKeywordSearchRequest(q);
        expect(off.includeMetrics).toBeUndefined();
        expect(off.favoritesOnly).toBeUndefined();
    });

    it("sends no favoritesOnly when the filter is not set, and never makes it a query clause", () => {
        const on: any = buildKeywordSearchRequest(query(), undefined, "both", "AND", {
            usage: true,
        });
        expect(on.includeMetrics).toBe(true);
        expect(on.favoritesOnly).toBeUndefined();
        expect(buildKeywordFilters(query({ favoritesOnly: true }))).toEqual([]);
    });

    it("passes a sort on a counter as it is", () => {
        const q = { ...query(), sort: [{ field: "num_um_dl_count", order: "desc" }] };
        const body: any = buildKeywordSearchRequest(q, undefined, "both", "AND", { usage: true });
        expect(body.sort).toEqual([{ field: "num_um_dl_count", order: "desc" }]);
    });
});

describe("usage filters", () => {
    const downloads = (operator: any, value: any) => ({
        usage_downloads_filter: { operator, value },
    });
    const upload = (operator: any, value: any) => ({
        usage_lastupload_filter: { operator, value },
    });

    it("read at least, at most, equal and between as bounds", () => {
        expect(downloadsBounds({ operator: ">", value: 5 })).toEqual({ min: 5, max: undefined });
        expect(downloadsBounds({ operator: "<", value: 5 })).toEqual({ min: undefined, max: 5 });
        expect(downloadsBounds({ operator: "=", value: 5 })).toEqual({ min: 5, max: 5 });
        expect(downloadsBounds({ operator: "between", value: [2, 9] })).toEqual({ min: 2, max: 9 });
        expect(downloadsBounds({ operator: "between", value: ["", 9] })).toEqual({
            min: undefined,
            max: 9,
        });
        expect(downloadsBounds({ operator: ">", value: "" })).toEqual({
            min: undefined,
            max: undefined,
        });
        expect(lastUploadBounds({ operator: "between", value: ["2026-12-01", ""] })).toEqual({
            from: "2026-12-01",
            to: undefined,
        });
    });

    it("become keyword clauses; a range that includes zero keeps records without a counter", () => {
        expect(usageFilterClauses(downloads(">", 3), "asset")).toEqual([
            { query_string: { query: "num_um_dl_count:[3 TO *]" } },
        ]);
        expect(usageFilterClauses(downloads("<", 5), "file")).toEqual([
            {
                query_string: {
                    query: "(num_um_dl_count:[* TO 5] OR (*:* AND NOT _exists_:num_um_dl_count))",
                },
            },
        ]);
        expect(usageFilterClauses({}, "asset")).toEqual([]);
        expect(usageFilterClauses(downloads(">", ""), "asset")).toEqual([]);
    });

    it("send Last Upload Date for assets only", () => {
        const filters = upload("between", ["2026-12-01", "2026-12-30"]);
        expect(usageFilterClauses(filters, "asset")).toEqual([
            { query_string: { query: 'date_um_ul_last:["2026-12-01" TO "2026-12-30"]' } },
        ]);
        expect(usageFilterClauses(filters, "file")).toEqual([]);
        expect(usageFilterClauses(filters, undefined)).toEqual([]);
    });

    it("go into the keyword request only where usage is available, never as a generic clause", () => {
        const q = query({ ...downloads(">", 3), ...upload(">", "2026-12-01") });
        expect(buildKeywordFilters(q)).toHaveLength(2);
        const on: any = buildKeywordSearchRequest(q, undefined, "both", "AND", { usage: true });
        expect(on.filters).toHaveLength(2);
        const off: any = buildKeywordSearchRequest(q);
        expect(off.filters).toBeUndefined();
    });
});

describe("natural-language request with usage", () => {
    const nlpQuery = (filters: any = {}): SearchQuery => ({
        ...query(filters),
        query: "pump",
    });

    it("sends includeMetrics, favoritesOnly and the usage ranges as request fields", () => {
        const q = nlpQuery({
            favoritesOnly: true,
            usage_downloads_filter: { operator: "between", value: [2, 8] },
            usage_lastupload_filter: { operator: ">", value: "2026-12-01" },
        });
        const body: any = buildNlpSearchRequest(q, {
            includeOpenSearchConstraints: true,
            usage: true,
        });
        expect(body.includeMetrics).toBe(true);
        expect(body.favoritesOnly).toBe(true);
        expect(body.totalDownloadsMin).toBe(2);
        expect(body.totalDownloadsMax).toBe(8);
        expect(body.lastUploadFrom).toBe("2026-12-01");
        expect(body.lastUploadTo).toBeUndefined();
        // Not also sent as index clauses (the API answers them from the usage tables).
        expect(body.filters).toBeUndefined();
    });

    it("sends nothing new without usage, and no Last Upload Date for files", () => {
        const q = nlpQuery({
            favoritesOnly: true,
            usage_downloads_filter: { operator: ">", value: 2 },
        });
        const off: any = buildNlpSearchRequest(q, { includeOpenSearchConstraints: true });
        expect(off.includeMetrics).toBeUndefined();
        expect(off.favoritesOnly).toBeUndefined();
        expect(off.totalDownloadsMin).toBeUndefined();
        const files = {
            ...query({ usage_lastupload_filter: { operator: ">", value: "2026-12-01" } }),
            filters: {
                _rectype: { label: "Files", value: "file" },
                usage_lastupload_filter: { operator: ">", value: "2026-12-01" },
            },
            query: "pump",
        } as SearchQuery;
        expect(usageNlpFields(files.filters, "file")).toEqual({});
    });
});
