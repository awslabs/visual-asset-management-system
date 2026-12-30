/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    SEARCH_USAGE_ASSET_COLUMNS,
    hitCount,
    isSearchUsageColumn,
    isSearchUsageCounter,
    searchUsageAvailable,
    withoutUnavailableUsageColumns,
} from "./searchUsage";
import { buildKeywordFilters, buildKeywordSearchRequest } from "../hooks/searchRequestBuilders";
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
    it("needs the switch, OpenSearch and the keyword engine", () => {
        const on = { usageOn: true, useNoOpenSearch: false, searchMode: "keyword" as const };
        expect(searchUsageAvailable(on)).toBe(true);
        expect(searchUsageAvailable({ ...on, usageOn: false })).toBe(false);
        expect(searchUsageAvailable({ ...on, useNoOpenSearch: true })).toBe(false);
        expect(searchUsageAvailable({ ...on, searchMode: "nlp" })).toBe(false);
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
        ]);
        expect(DEFAULT_PREFERENCES.fileTableColumns).not.toContain("um_star");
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
