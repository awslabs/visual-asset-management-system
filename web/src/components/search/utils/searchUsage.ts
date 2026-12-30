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
];

/** Usage columns of a file table: the asset-only counters are not in the file index. */
export const SEARCH_USAGE_FILE_COLUMNS: string[] = [
    SEARCH_USAGE_FIELDS.downloads,
    SEARCH_USAGE_FIELDS.viewerDownloads,
    SEARCH_USAGE_FIELDS.lastDownload,
];

const ALL_USAGE_COLUMNS = new Set<string>(SEARCH_USAGE_ASSET_COLUMNS);

export const isSearchUsageColumn = (name: string): boolean => ALL_USAGE_COLUMNS.has(name);

/** The counter columns whose header carries the "can lag about a minute" help. */
export const isSearchUsageCounter = (name: string): boolean =>
    isSearchUsageColumn(name) && name !== SEARCH_STAR_COLUMN;

/**
 * Whether the search offers usage at all: the deployment lists the usage switch, OpenSearch answers
 * the search (the counters live in its indexes), and the keyword engine runs (the natural-language
 * route takes neither `favoritesOnly` nor `includeMetrics`). Off in any other case: every usage
 * column, the star and the Favorites only filter are hidden.
 */
export function searchUsageAvailable(args: {
    usageOn: boolean;
    useNoOpenSearch: boolean;
    searchMode: SearchMode;
}): boolean {
    return args.usageOn && !args.useNoOpenSearch && args.searchMode !== "nlp";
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
