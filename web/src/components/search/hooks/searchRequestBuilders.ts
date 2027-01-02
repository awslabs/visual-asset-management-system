/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { MetadataFilter, NlpSearchRequest, SearchQuery } from "../types";
import { usageFilterClauses, usageNlpFields } from "../utils/searchUsage";

/**
 * Translation of the search sidebar state into request bodies. Pure so the two request shapes
 * (`POST /search` and `POST /search/nlp`) are built by one set of rules and tested without React.
 */

/** Sidebar keys that are UI flags or ride in dedicated request fields, never query_string clauses. */
const NON_CLAUSE_FILTER_KEYS = new Set([
    "includeMetadataInKeywordSearch",
    "showResultExplanation",
    "includeSegments",
    "favoritesOnly",
    "usage_downloads_filter",
    "usage_lastupload_filter",
    "_rectype",
    "bool_archived",
    "date_lastmodified_filter",
    "num_filesize_filter",
    "geo_filter",
]);

/**
 * Filter keys matched on their `.keyword` subfield. These id fields are analyzed text, so a quoted
 * value on the field itself is a phrase over the id's hyphen-separated words and also matches
 * similar ids; the `.keyword` subfield holds the exact, case-sensitive id.
 */
const EXACT_MATCH_FILTER_KEYS = new Set(["str_databaseid"]);

/** Quote a filter value for a query_string clause, escaping any embedded quote or backslash. */
export const quoteFilterValue = (value: unknown): string =>
    `"${String(value).replace(/[\\"]/g, (c) => "\\" + c)}"`;

/** Candidates one NLP call returns: the DynamoDB SearchVectors TopK ceiling. */
export const NLP_SEARCH_SIZE = 100;

/** Longest natural-language query the route accepts (MAX_QUERY_LENGTH in backend/backend/models/vectorsearch.py). */
export const NLP_QUERY_MAX_LENGTH = 1000;

/**
 * The length the route measures: the query is sent trimmed, and the route counts characters, so a
 * character outside the Basic Multilingual Plane (two UTF-16 units) counts once.
 */
export function nlpQueryLength(query: string): number {
    return Array.from(query.trim()).length;
}

const TYPE_PREFIXES = ["str_", "num_", "bool_", "date_", "list_", "gp_", "gs_"];

/** `MD_str_<name>` from what a person typed: the MD_ prefix, a type prefix and wildcards are dropped. */
function metadataFieldName(key: string): string {
    let fieldName = key;
    if (fieldName.startsWith("MD_")) {
        fieldName = fieldName.substring(3);
    }
    for (const prefix of TYPE_PREFIXES) {
        if (fieldName.startsWith(prefix)) {
            fieldName = fieldName.substring(prefix.length);
            break;
        }
    }
    fieldName = fieldName.replace(/[*?]/g, "");
    return `MD_str_${fieldName}`;
}

/**
 * The `query_string` clauses for the sidebar filters. `omitKeys` names filter keys carried elsewhere
 * in a request (the NLP body has `databaseIds`/`fileExtensions` fields), and also suppresses the
 * URL-locked database clause when it contains "str_databaseid".
 */
export function buildKeywordFilters(
    searchQuery: SearchQuery,
    databaseId?: string,
    omitKeys: string[] = []
): object[] {
    const omit = new Set(omitKeys);
    const filters: object[] = [];

    Object.keys(searchQuery.filters).forEach((key) => {
        if (NON_CLAUSE_FILTER_KEYS.has(key) || omit.has(key)) return;
        const filter = searchQuery.filters[key];
        const field = EXACT_MATCH_FILTER_KEYS.has(key) ? `${key}.keyword` : key;

        if (key.startsWith("bool_") && filter && typeof filter.value === "boolean") {
            filters.push({ query_string: { query: `(${key}:${filter.value})` } });
        } else if (
            filter &&
            filter.values &&
            Array.isArray(filter.values) &&
            filter.values.length > 0
        ) {
            const orQuery = filter.values.map(quoteFilterValue).join(" OR ");
            filters.push({ query_string: { query: `(${field}:(${orQuery}))` } });
        } else if (filter && filter.value !== "all" && filter.value !== "") {
            filters.push({
                query_string: { query: `(${field}:(${quoteFilterValue(filter.value)}))` },
            });
        }
    });

    const dateFilter = searchQuery.filters.date_lastmodified_filter;
    if (dateFilter) {
        let queryString = "";
        if (dateFilter.operator === "between" && Array.isArray(dateFilter.value)) {
            const [startDate, endDate] = dateFilter.value;
            if (startDate && endDate) {
                queryString = `date_lastmodified:[${startDate} TO ${endDate}]`;
            }
        } else if (typeof dateFilter.value === "string" && dateFilter.value) {
            switch (dateFilter.operator) {
                case ">":
                    queryString = `date_lastmodified:>=${dateFilter.value}`;
                    break;
                case "<":
                    queryString = `date_lastmodified:<=${dateFilter.value}`;
                    break;
                case "=":
                    queryString = `date_lastmodified:${dateFilter.value}`;
                    break;
            }
        }
        if (queryString) {
            filters.push({ query_string: { query: queryString } });
        }
    }

    const sizeFilter = searchQuery.filters.num_filesize_filter;
    if (sizeFilter) {
        let queryString = "";
        if (sizeFilter.operator === "between" && Array.isArray(sizeFilter.value)) {
            const [minSize, maxSize] = sizeFilter.value;
            if (minSize !== undefined && maxSize !== undefined) {
                queryString = `num_filesize:[${minSize} TO ${maxSize}]`;
            }
        } else if (typeof sizeFilter.value === "number") {
            switch (sizeFilter.operator) {
                case ">":
                    queryString = `num_filesize:>=${sizeFilter.value}`;
                    break;
                case "<":
                    queryString = `num_filesize:<=${sizeFilter.value}`;
                    break;
                case "=":
                    queryString = `num_filesize:${sizeFilter.value}`;
                    break;
            }
        }
        if (queryString) {
            filters.push({ query_string: { query: queryString } });
        }
    }

    // Total Downloads and Last Upload Date (#3103), only where the page offers usage; the NLP body
    // sends them as request fields instead, so it omits these keys.
    if (!omit.has("usage_downloads_filter")) {
        filters.push(...usageFilterClauses(searchQuery.filters, singleEntity(searchQuery)));
    }

    // The URL-locked database targets the `.keyword` subfield for an exact match: str_databaseid is
    // analyzed, so a phrase on it also matches "smoke-db-2" when locked to "smoke-db". It stays a
    // query_string because the backend's SearchFilterModel requires that key.
    if (databaseId && !omit.has("str_databaseid")) {
        filters.push({
            query_string: { query: `str_databaseid.keyword:${quoteFilterValue(databaseId)}` },
        });
    }

    return filters;
}

/**
 * The `metadataQuery` string: `MD_str_<name>:<value>` terms in "both" mode, names only in "key" mode,
 * values only in "value" mode, joined by the operator (AND when none is given). Rows with an empty
 * field name (or, in value mode, an empty value) are ignored.
 */
export function buildMetadataQuery(
    metadataFilters: MetadataFilter[],
    metadataSearchMode?: string,
    metadataOperator?: string
): string {
    if (metadataFilters.length === 0) return "";
    const operator = metadataOperator || "AND";

    if (metadataSearchMode === "value") {
        return metadataFilters
            .filter((filter) => filter.value && filter.value.trim() !== "")
            .map((filter) => filter.value.trim())
            .join(` ${operator} `);
    }
    if (metadataSearchMode === "key") {
        return metadataFilters
            .filter((filter) => filter.key && filter.key.trim() !== "")
            .map((filter) => metadataFieldName(filter.key))
            .join(` ${operator} `);
    }
    return metadataFilters
        .filter((filter) => filter.key && filter.key.trim() !== "")
        .map((filter) => `${metadataFieldName(filter.key)}:${filter.value}`)
        .join(` ${operator} `);
}

/** The entity types the `_rectype` filter selects; both when it is absent. */
export function entityTypesFor(searchQuery: SearchQuery): ("asset" | "file")[] {
    const rectypeFilter = searchQuery.filters._rectype;
    if (!rectypeFilter) return ["asset", "file"];
    if (rectypeFilter.value === "asset") return ["asset"];
    if (rectypeFilter.value === "file") return ["file"];
    return [];
}

/** The one entity type a search is limited to, or undefined for both. */
function singleEntity(searchQuery: SearchQuery): "asset" | "file" | undefined {
    const types = entityTypesFor(searchQuery);
    return types.length === 1 ? types[0] : undefined;
}

/**
 * The Map view's one addition to a keyword search: only records with a location. The indexers write
 * `geo_MD_location` from a `location` metadata value or from latitude / longitude fields, matching
 * the key in any letter case, and leave it out when the values are unusable (common/indexing/
 * geoLocation.py), so it is the field the map plots first (utils/locationUtils.ts).
 */
export const HAS_LOCATION_FILTER = { query_string: { query: "_exists_:geo_MD_location" } };

export interface KeywordRequestOptions {
    /** The Map view: only records with a location, added to the user's filters, which stay as set. */
    requireLocation?: boolean;
    /**
     * Usage is available (usage switch on, OpenSearch, keyword mode): the request asks for the
     * caller's star on each asset hit (`includeMetrics`) and may carry the Favorites only filter.
     * Without it neither is sent, so a stale filter never reaches a deployment without favorites.
     */
    usage?: boolean;
}

/** The `POST /search` body (`SearchRequestModel`). */
export function buildKeywordSearchRequest(
    searchQuery: SearchQuery,
    databaseId?: string,
    metadataSearchMode?: string,
    metadataOperator?: string,
    { requireLocation = false, usage = false }: KeywordRequestOptions = {}
): Record<string, unknown> {
    const filters = buildKeywordFilters(
        searchQuery,
        databaseId,
        usage ? [] : ["usage_downloads_filter", "usage_lastupload_filter"]
    );
    if (requireLocation) {
        filters.push(HAS_LOCATION_FILTER);
    }
    const metadataQuery = buildMetadataQuery(
        searchQuery.metadataFilters,
        metadataSearchMode,
        metadataOperator
    );
    const entityTypes = entityTypesFor(searchQuery);

    return {
        query: searchQuery.query || undefined,
        filters: filters.length > 0 ? filters : undefined,
        sort: searchQuery.sort && searchQuery.sort.length > 0 ? searchQuery.sort : undefined,
        from: searchQuery.pagination.from,
        size: searchQuery.pagination.size,
        entityTypes: entityTypes.length > 0 ? entityTypes : undefined,
        metadataQuery: metadataQuery || undefined,
        metadataSearchMode: metadataSearchMode || "both",
        includeMetadataInSearch: searchQuery.filters.includeMetadataInKeywordSearch !== false,
        aggregations: true,
        includeHighlights: true,
        explainResults: searchQuery.filters.showResultExplanation || false,
        includeArchived: !!searchQuery.filters.bool_archived,
        geoSearch: searchQuery.filters.geo_filter || undefined,
        includeMetrics: usage ? true : undefined,
        favoritesOnly: usage && searchQuery.filters.favoritesOnly === true ? true : undefined,
    };
}

export interface NlpRequestOptions {
    /** The URL-locked database; wins over the sidebar multiselect. */
    databaseId?: string;
    metadataSearchMode?: string;
    metadataOperator?: string;
    /** False when OpenSearch is off: the route would ignore the constraints and warn. */
    includeOpenSearchConstraints: boolean;
    /** Usage is available (#3103): ask for the star and counters and send the usage filters. */
    usage?: boolean;
}

/**
 * The values a multiselect-style filter holds (`values`, else its single `value`). The filter a
 * database route locks carries only `value`, so the sidebar panels read their selection through this
 * too (lockedDatabasePlaceholder in SearchLayout/lockedDatabase.ts).
 */
export function selectedValues(filter: any): string[] {
    if (!filter) return [];
    if (Array.isArray(filter.values) && filter.values.length > 0) return filter.values;
    if (filter.value && filter.value !== "all") return [filter.value];
    return [];
}

/** The `POST /search/nlp` body (`NlpSearchRequestModel`). */
export function buildNlpSearchRequest(
    searchQuery: SearchQuery,
    options: NlpRequestOptions
): NlpSearchRequest {
    const { filters } = searchQuery;
    const body: NlpSearchRequest = {
        query: searchQuery.query.trim(),
        size: NLP_SEARCH_SIZE,
        includeArchived: !!filters.bool_archived,
    };
    // `Search inside files` cleared: rank over whole-file vectors only. Checked (the default)
    // sends nothing, so the route's own default applies.
    if (filters.includeSegments === false) {
        body.includeSegments = false;
    }

    const entityTypes = entityTypesFor(searchQuery);
    if (entityTypes.length === 1) {
        body.entityTypes = entityTypes;
    }

    // Usage (#3103): the same star, favorites and filters as keyword search, answered by the API from
    // the usage tables (never the index).
    if (options.usage) {
        body.includeMetrics = true;
        if (filters.favoritesOnly === true) body.favoritesOnly = true;
        Object.assign(
            body,
            usageNlpFields(filters, entityTypes.length === 1 ? entityTypes[0] : "asset")
        );
    }

    const databaseIds = options.databaseId
        ? [options.databaseId]
        : selectedValues(filters.str_databaseid);
    if (databaseIds.length > 0) {
        body.databaseIds = databaseIds;
    }

    const fileExtensions = selectedValues(filters.str_fileext);
    if (fileExtensions.length > 0) {
        body.fileExtensions = fileExtensions;
    }

    if (options.includeOpenSearchConstraints) {
        const clauses = buildKeywordFilters(searchQuery, undefined, [
            "str_databaseid",
            "str_fileext",
            "usage_downloads_filter",
            "usage_lastupload_filter",
        ]);
        if (clauses.length > 0) {
            body.filters = clauses;
        }
        const metadataQuery = buildMetadataQuery(
            searchQuery.metadataFilters,
            options.metadataSearchMode,
            options.metadataOperator
        );
        if (metadataQuery) {
            body.metadataQuery = metadataQuery;
            body.metadataSearchMode = options.metadataSearchMode || "both";
        }
        if (filters.geo_filter) {
            body.geoSearch = filters.geo_filter;
        }
    }

    return body;
}
