/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Usage metrics and favorites in the search table (#3103). Pure helpers: which usage columns exist,
 * when they are offered, and how a hit's value is read. The API decides what a caller may see (the
 * counters ride in each hit, the star in `isFavorite`); nothing here derives a permission.
 */

import type { SearchMode } from "../types";

/** The star column: asset hits only, filled from `includeMetrics` (`isFavorite`). */
export const SEARCH_STAR_COLUMN = "um_star";

/** The counter and date fields the search indexes carry (asset documents; files carry the first three). */
export const SEARCH_USAGE_FIELDS = {
    downloads: "num_um_dl_count",
    viewerDownloads: "num_um_dlviewer_count",
    uploads: "num_um_ul_count",
    workflowRuns: "num_um_wf_count",
    favorites: "num_um_fav_count",
    lastDownload: "date_um_dl_last",
    lastUpload: "date_um_ul_last",
} as const;

/** Usage columns of an asset table, in display order; the star and Total Downloads show by default. */
export const SEARCH_USAGE_ASSET_COLUMNS: string[] = [
    SEARCH_STAR_COLUMN,
    SEARCH_USAGE_FIELDS.downloads,
    SEARCH_USAGE_FIELDS.uploads,
    SEARCH_USAGE_FIELDS.favorites,
    SEARCH_USAGE_FIELDS.workflowRuns,
    SEARCH_USAGE_FIELDS.viewerDownloads,
    SEARCH_USAGE_FIELDS.lastDownload,
    SEARCH_USAGE_FIELDS.lastUpload,
];

/**
 * Usage columns of a file table: the asset-only counters are not in the file index. The star is the
 * file's parent asset's (read-only, headed "Favorite Asset").
 */
export const SEARCH_USAGE_FILE_COLUMNS: string[] = [
    SEARCH_STAR_COLUMN,
    SEARCH_USAGE_FIELDS.downloads,
    SEARCH_USAGE_FIELDS.viewerDownloads,
    SEARCH_USAGE_FIELDS.lastDownload,
];

const ALL_USAGE_COLUMNS = new Set<string>(SEARCH_USAGE_ASSET_COLUMNS);

/** Columns an asset table has and a file table lacks, hidden by default (Last Upload). */
export const SEARCH_USAGE_HIDDEN_BY_DEFAULT: string[] = [SEARCH_USAGE_FIELDS.lastUpload];

export const isSearchUsageColumn = (name: string): boolean => ALL_USAGE_COLUMNS.has(name);

/** The counter columns whose header carries the "can lag about a minute" help. */
export const isSearchUsageCounter = (name: string): boolean =>
    isSearchUsageColumn(name) && name !== SEARCH_STAR_COLUMN;

/**
 * Whether the search offers usage at all: the deployment lists the usage switch. Keyword search reads
 * the counters from its indexes (so it needs OpenSearch, which it has whenever it runs); natural-language
 * search reads them from the usage tables, so it offers the same columns and filters with or without
 * OpenSearch. Off: every usage column, the star, the Favorites only and the usage filters are hidden.
 */
export function searchUsageAvailable(args: {
    usageOn: boolean;
    useNoOpenSearch: boolean;
    searchMode: SearchMode;
}): boolean {
    return args.usageOn && (!args.useNoOpenSearch || args.searchMode === "nlp");
}

/** The columns to show: the user's set without the usage columns when usage is not available. */
export function withoutUnavailableUsageColumns(columns: string[], available: boolean): string[] {
    return available ? columns : columns.filter((name) => !isSearchUsageColumn(name));
}

/** A usage count of a hit: the number, or null when the document has none (never read as zero). */
export function hitCount(hit: any, field: string): number | null {
    const value = hit?.[field];
    return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export type UsageOperator = ">" | "<" | "=" | "between";

export interface UsageRangeFilter<T> {
    operator: UsageOperator;
    value: T | T[] | "" | null;
}

/** The sidebar keys of the two usage filters (never query_string keys of their own). */
export const USAGE_DOWNLOADS_FILTER = "usage_downloads_filter";
export const USAGE_LAST_UPLOAD_FILTER = "usage_lastupload_filter";

/** At least / at most / equal / between as the lower and upper bound; a bound is absent when not set. */
function bounds<T>(filter: UsageRangeFilter<T> | null | undefined): { low?: T; high?: T } {
    if (!filter) return {};
    const { operator, value } = filter;
    const isSet = (v: unknown): v is T => v !== "" && v !== null && v !== undefined;
    if (operator === "between") {
        if (!Array.isArray(value)) return {};
        return {
            low: isSet(value[0]) ? value[0] : undefined,
            high: isSet(value[1]) ? value[1] : undefined,
        };
    }
    if (Array.isArray(value) || !isSet(value)) return {};
    if (operator === ">") return { low: value };
    if (operator === "<") return { high: value };
    return { low: value, high: value };
}

export function downloadsBounds(filter: UsageRangeFilter<number | ""> | null | undefined) {
    const { low, high } = bounds<number | "">(filter);
    return {
        min: typeof low === "number" ? low : undefined,
        max: typeof high === "number" ? high : undefined,
    };
}

export function lastUploadBounds(filter: UsageRangeFilter<string> | null | undefined) {
    const { low, high } = bounds<string>(filter);
    return { from: low || undefined, to: high || undefined };
}

/**
 * The keyword-search clauses of the usage filters. A record with no downloads has no counter field and
 * reads as zero, so a range that includes zero also keeps records without the field. Last Upload Date
 * applies to assets only (the file index has no such field), so it is dropped for any other entity.
 */
export function usageFilterClauses(
    filters: { [key: string]: any },
    entity: "asset" | "file" | undefined
): object[] {
    const clauses: object[] = [];
    const { min, max } = downloadsBounds(filters[USAGE_DOWNLOADS_FILTER]);
    if (min !== undefined || max !== undefined) {
        let query = `num_um_dl_count:[${min ?? "*"} TO ${max ?? "*"}]`;
        if ((min ?? 0) <= 0) {
            query = `(${query} OR (*:* AND NOT _exists_:num_um_dl_count))`;
        }
        clauses.push({ query_string: { query } });
    }
    if (entity === "asset") {
        const { from, to } = lastUploadBounds(filters[USAGE_LAST_UPLOAD_FILTER]);
        if (from !== undefined || to !== undefined) {
            clauses.push({
                query_string: {
                    query: `date_um_ul_last:[${from ? `"${from}"` : "*"} TO ${
                        to ? `"${to}"` : "*"
                    }]`,
                },
            });
        }
    }
    return clauses;
}

/** The natural-language request fields of the usage filters (answered from the usage tables). */
export function usageNlpFields(
    filters: { [key: string]: any },
    entity: "asset" | "file" | undefined
): {
    totalDownloadsMin?: number;
    totalDownloadsMax?: number;
    lastUploadFrom?: string;
    lastUploadTo?: string;
} {
    const fields: ReturnType<typeof usageNlpFields> = {};
    const { min, max } = downloadsBounds(filters[USAGE_DOWNLOADS_FILTER]);
    if (min !== undefined) fields.totalDownloadsMin = min;
    if (max !== undefined) fields.totalDownloadsMax = max;
    if (entity === "asset") {
        const { from, to } = lastUploadBounds(filters[USAGE_LAST_UPLOAD_FILTER]);
        if (from !== undefined) fields.lastUploadFrom = from;
        if (to !== undefined) fields.lastUploadTo = to;
    }
    return fields;
}
