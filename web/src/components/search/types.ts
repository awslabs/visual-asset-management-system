/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

export interface SearchFilters {
    _rectype?: {
        label: string;
        value: "asset" | "file";
    };
    str_databaseid?: {
        label: string;
        value: string;
        values?: string[]; // Support multi-select
    };
    str_assettype?: {
        label: string;
        value: string;
        values?: string[]; // Support multi-select
    };
    str_fileext?: {
        label: string;
        value: string;
        values?: string[]; // Support multi-select
    };
    list_tags?: {
        label: string;
        value: string;
        values?: string[]; // Support multi-select
    };
    includeMetadataInKeywordSearch?: boolean;
    showResultExplanation?: boolean;
    /** Keep only the caller's own favorite assets and their files (`POST /search` `favoritesOnly`, #3103). */
    favoritesOnly?: boolean;
    includeSegments?: boolean; // `Search inside files` (NLP mode); false only when cleared
    bool_has_asset_children?: {
        value: boolean;
    } | null;
    bool_has_asset_parents?: {
        value: boolean;
    } | null;
    bool_has_assets_related?: {
        value: boolean;
    } | null;
    date_lastmodified_filter?: {
        operator: ">" | "<" | "=" | "between";
        value: string | string[]; // ISO date string(s)
    } | null;
    /** Total Downloads range (assets and files); `>` reads "at least", `<` "at most" (#3103). */
    usage_downloads_filter?: {
        operator: ">" | "<" | "=" | "between";
        value: number | number[] | "";
    } | null;
    /** Last Upload Date range (assets only); ISO dates (#3103). */
    usage_lastupload_filter?: {
        operator: ">" | "<" | "=" | "between";
        value: string | string[];
    } | null;
    num_filesize_filter?: {
        operator: ">" | "<" | "=" | "between";
        value: number | number[]; // Size in bytes
        unit?: "bytes" | "KB" | "MB" | "GB"; // For display purposes
    } | null;
    str_assetname?: {
        value: string;
    } | null;
    geo_filter?: GeoSearchFilter | null;
    [key: string]: any;
}

/**
 * Geospatial filter against the geo_MD_location field on search documents.
 * Mirrors the backend GeoSearchModel: exactly one of point, bbox, or geoJson.
 */
export interface GeoSearchFilter {
    relation?: "intersects" | "within" | "contains" | "disjoint";
    point?: {
        lat: number;
        lon: number;
        radiusMeters?: number;
    };
    bbox?: {
        topLeft: { lat: number; lon: number };
        bottomRight: { lat: number; lon: number };
    };
    geoJson?: any;
}

export interface MetadataFilter {
    key: string;
    value: string;
    operator: "=" | "!=" | ">" | "<" | ">=" | "<=" | "contains";
    type: "string" | "number" | "date" | "boolean";
    // fieldType removed - all metadata searches now use string type
}

export interface SearchQuery {
    query: string;
    filters: SearchFilters;
    metadataFilters: MetadataFilter[];
    sort: any[];
    pagination: {
        from: number;
        size: number;
    };
}

export interface SearchExplanation {
    matched_fields: string[];
    match_reasons: {
        [field: string]: string;
    };
    query_type: string;
    index_type: string;
    score_breakdown: {
        total_score: number;
        field_matches: number;
        highlight_matches: number;
    };
}

/**
 * The segment vector that scored best for a hit: a video time window (`videoTime`, with a
 * millisecond range) or a document content chunk (`textChunk`, range `null`). `null` on the hit
 * when the whole-file vector won.
 */
export interface NlpSegmentRef {
    segmentKey: string;
    segmentKind: string;
    segmentLabel: string;
    segmentStartMs: number | null;
    segmentEndMs: number | null;
}

/** Per-hit vector details the NLP search returns beside `_score`; never part of `_source`. */
export interface NlpVectorInfo {
    distance: number;
    embeddingModelId: string;
    sourceModalities: string[];
    indexedAt: string;
    fileClass: string;
    /** Segment vectors collapsed into this hit; `0` when only the whole-file vector matched. */
    segmentHits: number;
    bestSegment: NlpSegmentRef | null;
}

export interface SearchResult {
    _id: string;
    _score?: number;
    _index_type?: string;
    _vector?: NlpVectorInfo;
    _source: {
        str_assetid?: string;
        str_assetname?: string;
        str_databaseid?: string;
        str_assettype?: string;
        str_description?: string;
        str_key?: string;
        list_tags?: string[];
        date_created?: string;
        str_createdby?: string;
        num_size?: number;
        gp_location?: {
            lat: number;
            lon: number;
        };
        [key: string]: any;
    };
    explanation?: SearchExplanation;
}

export interface SearchResponse {
    hits: {
        total: {
            value: number;
            relation: string;
        };
        hits: SearchResult[];
    };
    /**
     * Advisories of the answer, `{code, message}`. A keyword answer sends `truncated:time` when the
     * time bound stopped the permission checks before the page was full (utils/nlpWarnings.ts
     * KEYWORD_WARNING_CODES); the natural-language codes are listed at NlpSearchWarning.
     */
    warnings?: NlpSearchWarning[];
    aggregations?: {
        [key: string]: {
            buckets: Array<{
                key: string;
                doc_count: number;
            }>;
            /**
             * Records whose value is not among `buckets` (a facet returns at most 1,000 per index);
             * 0 when every value is listed, null when the aggregation reports no such count.
             */
            sum_other_doc_count?: number | null;
        };
    };
    aggregationTotal?: number;
    /**
     * How many records the result can page through, when that is fewer than the count it shows: a
     * natural-language answer counts every match it found but returns at most 100 of them, so the
     * pages cover the returned hits. Unset for keyword search, which pages through its total.
     */
    pagedTotal?: number;
}

export type SearchMode = "keyword" | "nlp";

/** Body of `POST /search/nlp`. The OpenSearch-only constraints are ignored (with a warning) when OpenSearch is off. */
export interface NlpSearchRequest {
    query: string;
    entityTypes?: ("asset" | "file")[];
    databaseIds?: string[];
    includeArchived?: boolean;
    includeSegments?: boolean;
    fileClasses?: string[];
    fileExtensions?: string[];
    size?: number;
    filters?: object[];
    metadataQuery?: string;
    metadataSearchMode?: string;
    geoSearch?: GeoSearchFilter;
    tags?: string[];
    enrich?: boolean;
    /** Usage (#3103): answered by the API from the favorites and usage tables. */
    favoritesOnly?: boolean;
    includeMetrics?: boolean;
    totalDownloadsMin?: number;
    totalDownloadsMax?: number;
    lastUploadFrom?: string;
    lastUploadTo?: string;
}

export interface NlpSearchSummary {
    query: string;
    embeddingModelId: string;
    databasesSearched: number;
    candidatesEvaluated: number;
    /** Segment items folded into their file's hit. */
    itemsCollapsed: number;
    /** File classes the query's type words named; their hits get a small ranking bonus. */
    classIntent: string[];
    truncated: boolean;
}

/**
 * One advisory attached to an otherwise successful natural-language response. `code` is one of a
 * fixed set (`truncated:window`, `truncated:targets`, `databases:none_accessible`,
 * `opensearch:fields_ignored`, `opensearch:enrichment_failed`, `location:unavailable` (no OpenSearch: a hit's
 * location could not be read from the metadata table), `segments:window_full` — a segment
 * search window filled while the answer is not already truncated); `message` is written for API and
 * CLI callers. The search page states the two window-full codes under the results and shows every
 * other code in its Search notice above the results, in its own text for each code
 * (utils/nlpWarnings.ts) and the API's `message` only for a code it does not know.
 */
export interface NlpSearchWarning {
    code: string;
    message: string;
}

/** The `POST /search` envelope plus the `nlp` summary and `warnings` the NLP route adds. */
export interface NlpSearchResponse extends SearchResponse {
    nlp: NlpSearchSummary;
    warnings: NlpSearchWarning[];
}

export interface SearchPreferences {
    viewMode: "table" | "card" | "map";
    assetTableColumns: string[]; // Columns for asset view
    fileTableColumns: string[]; // Columns for file view
    cardSize: "small" | "medium" | "large";
    pageSize: number;
    sortField: string;
    sortDirection: "asc" | "desc";
    showThumbnails: boolean;
    showMapThumbnails: boolean; // Show map thumbnails for assets with location data
    filterPresets: FilterPreset[];
    lastUsedFilters: SearchFilters;
    sidebarWidth?: number; // Width of the search sidebar (resizable)
    searchMode?: SearchMode; // Keyword vs natural-language search when both engines are enabled
}

export interface FilterPreset {
    id: string;
    name: string;
    filters: SearchFilters;
    metadataFilters: MetadataFilter[];
    createdAt: string;
}

export interface ToastNotification {
    id: string;
    type: "success" | "error" | "warning" | "info";
    title: string;
    message?: string;
    dismissible?: boolean;
    autoHide?: boolean;
    duration?: number;
}

export interface SearchContainerProps {
    mode: "full" | "modal" | "embedded";
    initialFilters?: SearchFilters;
    initialQuery?: string;
    onSelectionChange?: (items: SearchResult[]) => void;
    allowedViews?: ("table" | "card" | "map")[];
    showPreferences?: boolean;
    showBulkActions?: boolean;
    maxHeight?: string;
    databaseId?: string;
    embedded?: {
        title?: string;
        showHeader?: boolean;
        allowNavigation?: boolean;
    };
}

export interface FieldMapping {
    [key: string]: {
        label: string;
        type: "string" | "number" | "date" | "boolean" | "array";
        sortable?: boolean;
        filterable?: boolean;
        searchable?: boolean;
    };
}

export const FIELD_MAPPINGS: FieldMapping = {
    // Asset fields
    str_assetname: {
        label: "Asset Name",
        type: "string",
        sortable: true,
        filterable: true,
        searchable: true,
    },
    str_assetid: {
        label: "Asset ID",
        type: "string",
        sortable: true,
        filterable: true,
        searchable: true,
    },
    str_databaseid: {
        label: "Database",
        type: "string",
        sortable: true,
        filterable: true,
        searchable: true,
    },
    str_bucketid: {
        label: "Bucket ID",
        type: "string",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    str_bucketname: {
        label: "Bucket Name",
        type: "string",
        sortable: true,
        filterable: false,
        searchable: false,
    },
    str_bucketprefix: {
        label: "Bucket Prefix",
        type: "string",
        sortable: true,
        filterable: false,
        searchable: false,
    },
    str_assettype: {
        label: "Asset Type",
        type: "string",
        sortable: true,
        filterable: true,
        searchable: true,
    },
    str_description: {
        label: "Description",
        type: "string",
        sortable: true,
        filterable: false,
        searchable: true,
    },
    bool_isdistributable: {
        label: "Distributable",
        type: "boolean",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    list_tags: {
        label: "Tags",
        type: "array",
        sortable: false,
        filterable: true,
        searchable: true,
    },
    str_asset_version_id: {
        label: "Asset Version ID",
        type: "string",
        sortable: true,
        filterable: false,
        searchable: false,
    },
    date_asset_version_createdate: {
        label: "Version Created",
        type: "date",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    str_asset_version_comment: {
        label: "Version Comment",
        type: "string",
        sortable: false,
        filterable: false,
        searchable: true,
    },
    bool_has_asset_children: {
        label: "Has Child Assets",
        type: "boolean",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    bool_has_asset_parents: {
        label: "Has Parent Assets",
        type: "boolean",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    bool_has_assets_related: {
        label: "Has Related Assets",
        type: "boolean",
        sortable: true,
        filterable: true,
        searchable: false,
    },

    // File fields
    str_key: {
        label: "File Path",
        type: "string",
        sortable: true,
        filterable: false,
        searchable: true,
    },
    str_fileext: {
        label: "Type",
        type: "string",
        sortable: true,
        filterable: true,
        searchable: true,
    },
    num_filesize: {
        label: "Size",
        type: "number",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    num_size: {
        label: "Size",
        type: "number",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    date_lastmodified: {
        label: "Last Modified",
        type: "date",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    str_etag: {
        label: "ETag",
        type: "string",
        sortable: true,
        filterable: false,
        searchable: false,
    },
    str_s3_version_id: {
        label: "S3 Version",
        type: "string",
        sortable: true,
        filterable: false,
        searchable: false,
    },

    // Common fields
    bool_archived: {
        label: "Archived",
        type: "boolean",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    str_rectype: {
        label: "Record Type",
        type: "string",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    // Usage metrics and favorites (#3103): shown only when the deployment's usage switch is on and the
    // keyword search runs on OpenSearch. Counts come from the search index and can lag by about a minute.
    um_star: {
        label: "Favorite",
        type: "boolean",
        sortable: false,
        filterable: false,
        searchable: false,
    },
    num_um_dl_count: {
        label: "Total Downloads",
        type: "number",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    num_um_ul_count: {
        label: "Total Uploads",
        type: "number",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    num_um_fav_count: {
        label: "Total Favorites",
        type: "number",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    num_um_wf_count: {
        label: "Total Workflow Runs",
        type: "number",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    num_um_dlviewer_count: {
        label: "Total Viewer downloads",
        type: "number",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    date_um_dl_last: {
        label: "Last download",
        type: "date",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    date_um_ul_last: {
        label: "Last Upload",
        type: "date",
        sortable: true,
        filterable: true,
        searchable: false,
    },
    // Natural-language search only: the hit's `_score` (1 - cosine distance) shown as a percentage
    relevance: {
        label: "Relevance",
        type: "number",
        sortable: true,
        filterable: false,
        searchable: false,
    },

    // Metadata fields (dynamic)
    "MD_*": {
        label: "Metadata",
        type: "string",
        sortable: false,
        filterable: true,
        searchable: true,
    },
    // Metadata column (always available)
    metadata: {
        label: "Metadata",
        type: "string",
        sortable: false,
        filterable: false,
        searchable: false,
    },
};

/**
 * Get the best available total count from search results: the larger of hits.total.value and
 * aggregationTotal. Both count only records the caller can open; either can be a lower bound
 * (see isTotalLowerBound), and an older backend's hits.total.value stops at its fetch window.
 */
export function getTotalResultCount(result: SearchResponse | null | undefined): number {
    if (!result) return 0;
    return Math.max(result.aggregationTotal || 0, result.hits?.total?.value || 0);
}

/**
 * Whether the total is a minimum rather than an exact count, as the backend reports it
 * (hits.total.relation "gte"). Keyword search reports one when some of the caller's permission rules
 * cannot be counted ahead of the per-record check; natural-language search reports every total that is
 * not zero as one, because its matching is approximate.
 */
export function isTotalLowerBound(result: SearchResponse | null | undefined): boolean {
    return result?.hits?.total?.relation === "gte";
}

/** A total for display, with "+" when it is a minimum. */
export function formatTotalResultCount(result: SearchResponse | null | undefined): string {
    return `${getTotalResultCount(result).toLocaleString()}${isTotalLowerBound(result) ? "+" : ""}`;
}

/** The number of records the pages cover: `pagedTotal` when the result sets it, else its total. */
export function getPagedResultCount(result: SearchResponse | null | undefined): number {
    if (result && typeof result.pagedTotal === "number") return result.pagedTotal;
    return getTotalResultCount(result);
}

/**
 * The search API pages with from + size and rejects a request whose from + size exceeds this
 * window (backend/backend/models/search.py), so no page past it can load.
 */
export const SEARCH_RESULT_WINDOW = 10000;

/** Number of result pages that can be requested: the total's pages, capped at the result window. */
export function getPageCount(totalResults: number, pageSize: number): number {
    if (!pageSize || pageSize <= 0) return 0;
    return Math.min(
        Math.ceil(totalResults / pageSize),
        Math.floor(SEARCH_RESULT_WINDOW / pageSize)
    );
}

export const DEFAULT_PREFERENCES: SearchPreferences = {
    viewMode: "table",
    // The star and Total Downloads (#3103) are hidden by the table itself where usage is not available.
    assetTableColumns: [
        "str_assetname",
        "um_star",
        "str_databaseid",
        "str_assettype",
        "str_description",
        "str_asset_version_id",
        "list_tags",
        "num_um_dl_count",
        "metadata",
    ],
    fileTableColumns: [
        "str_key",
        "str_assetname",
        "um_star",
        "str_databaseid",
        "str_fileext",
        "num_filesize",
        "date_lastmodified",
        "list_tags",
        "num_um_dl_count",
        "metadata",
    ],
    cardSize: "medium",
    pageSize: 50, // Default page size changed to 50
    sortField: "str_assetname",
    sortDirection: "asc",
    showThumbnails: false,
    showMapThumbnails: false, // Default off
    filterPresets: [],
    lastUsedFilters: {
        _rectype: {
            label: "Assets",
            value: "asset",
        },
    },
    sidebarWidth: 400, // Default sidebar width
    searchMode: "keyword",
};
