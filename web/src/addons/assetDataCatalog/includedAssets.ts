/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The "Assets included" list of the database page: which assets a database query searches. It is
 * built from the file index itself (no extra route) with two aggregate queries, so what the list
 * shows is what a database query reads. Nothing here decides who may read an asset: the scope of
 * the query is built by the API.
 */

import type { DataCatalogQueryRequest, Predicate } from "./dslTypes";

/** The most rows an aggregate query returns (the DSL's `maxLimit`). */
export const INCLUDED_ASSETS_ROW_LIMIT = 10_000;

/** One asset of the list. */
export interface IncludedAsset {
    assetId: string;
    /** Files of the asset in the file index. */
    fileCount: number;
    /** Files the catalog read as a data table (Parquet, CSV, JSON Lines, MCAP, ROS 1 bag). */
    tableFileCount: number;
    /** The formats of those files, sorted; empty when the formats could not be read. */
    tableFormats: string[];
    /** The latest `cataloged_at` of the asset's files (ISO text), if any. */
    lastCataloged?: string;
}

/** One row per asset: the files, the files read as tables (a count of non-null `record_count`) and the last catalog time. */
export function buildTotalsRequest(): DataCatalogQueryRequest {
    return {
        table: "file_index",
        mode: "aggregate",
        select: [
            { kind: "column", ref: { column: "asset_id" } },
            { kind: "aggregate", fn: "count", as: "file_count" },
            {
                kind: "aggregate",
                fn: "count",
                ref: { column: "record_count" },
                as: "table_file_count",
            },
            {
                kind: "aggregate",
                fn: "max",
                ref: { column: "cataloged_at" },
                as: "last_cataloged",
            },
        ],
        groupBy: [{ column: "asset_id" }],
        orderBy: [{ ref: { column: "asset_id" }, direction: "asc" }],
        limit: INCLUDED_ASSETS_ROW_LIMIT,
    };
}

/** One row per asset and format, over the files read as a table. */
export function buildFormatsRequest(): DataCatalogQueryRequest {
    return {
        table: "file_index",
        mode: "aggregate",
        select: [
            { kind: "column", ref: { column: "asset_id" } },
            { kind: "column", ref: { column: "format" } },
            { kind: "aggregate", fn: "count", as: "file_count" },
        ],
        where: { kind: "null", ref: { column: "record_count" }, negate: true },
        groupBy: [{ column: "asset_id" }, { column: "format" }],
        orderBy: [{ ref: { column: "asset_id" }, direction: "asc" }],
        limit: INCLUDED_ASSETS_ROW_LIMIT,
    };
}

export interface ResultSet {
    columns: { name: string }[];
    rows: unknown[][];
}

const toCount = (value: unknown): number => {
    const number = Number(value);
    return Number.isFinite(number) ? number : 0;
};

const toText = (value: unknown): string | undefined =>
    value === null || value === undefined || value === "" ? undefined : String(value);

const cellReader = (result: ResultSet) => {
    const at = new Map(result.columns.map((column, index) => [column.name, index]));
    return (row: unknown[], name: string): unknown => {
        const index = at.get(name);
        return index === undefined ? undefined : row[index];
    };
};

/** The list from the two results; `formats` may be missing when its query failed. */
export function buildIncludedAssets(totals: ResultSet, formats?: ResultSet): IncludedAsset[] {
    const formatsByAsset = new Map<string, Set<string>>();
    if (formats) {
        const read = cellReader(formats);
        for (const row of formats.rows) {
            const assetId = toText(read(row, "asset_id"));
            const format = toText(read(row, "format"));
            if (!assetId || !format) continue;
            const set = formatsByAsset.get(assetId) ?? new Set<string>();
            set.add(format);
            formatsByAsset.set(assetId, set);
        }
    }
    const read = cellReader(totals);
    const assets: IncludedAsset[] = [];
    for (const row of totals.rows) {
        const assetId = toText(read(row, "asset_id"));
        if (!assetId) continue;
        assets.push({
            assetId,
            fileCount: toCount(read(row, "file_count")),
            tableFileCount: toCount(read(row, "table_file_count")),
            tableFormats: Array.from(formatsByAsset.get(assetId) ?? []).sort(),
            lastCataloged: toText(read(row, "last_cataloged")),
        });
    }
    return assets;
}

/** The most asset ids one `in` condition holds (the DSL's `maxInLiterals`). */
export const ASSET_FILTER_MAX = 100;

/**
 * The request narrowed to the chosen assets: `asset_id` is one of them, joined to any condition
 * of the request with "all of these". No ids leaves the request as it is (all assets).
 */
export function withAssetFilter(
    request: DataCatalogQueryRequest,
    assetIds: string[]
): DataCatalogQueryRequest {
    if (assetIds.length === 0 || request.table !== "file_index") return request;
    const filter: Predicate = {
        kind: "in",
        ref: { column: "asset_id" },
        literals: assetIds,
    };
    return {
        ...request,
        where: request.where ? { kind: "and", args: [request.where, filter] } : filter,
    };
}

/** A sentence for the count line. `truncated` says the count stopped at the deployment's limit. */
export function countSentence(
    count: number,
    truncated: boolean,
    assetWord: string,
    assetsWord: string,
    databaseWord: string
): string {
    const noun = count === 1 && !truncated ? assetWord : assetsWord;
    return `${truncated ? "At least " : ""}${count} ${noun} in this ${databaseWord} ${
        count === 1 && !truncated ? "has" : "have"
    } a Data Catalog that you may read.`;
}
