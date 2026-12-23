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
    /**
     * Files whose `table_names` is not empty: files the catalog read into at least one data table
     * (Parquet, CSV, JSON Lines, MCAP, ROS 1 bag, ROS 2 db3). `record_count` is not used: it is empty for most
     * CSV and Parquet files that do form tables.
     */
    tableFileCount: number;
    /** The formats of those files, sorted. */
    tableFormats: string[];
    /** The latest `cataloged_at` of the asset's files (ISO text), if any. */
    lastCataloged?: string;
}

/** One row per asset: its files and the last catalog time (an exact count of every file). */
export function buildTotalsRequest(): DataCatalogQueryRequest {
    return {
        table: "file_index",
        mode: "aggregate",
        select: [
            { kind: "column", ref: { column: "asset_id" } },
            { kind: "aggregate", fn: "count", as: "file_count" },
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

/**
 * One row per file with its asset, format and `table_names`. The DSL has no "array is not empty"
 * condition and an array cannot be grouped, so the files are read and counted here; the read stops
 * at the query's row limit, and the list then says its data table counts are a lower bound.
 */
export function buildTableFilesRequest(): DataCatalogQueryRequest {
    return {
        table: "file_index",
        mode: "rows",
        select: [
            { kind: "column", ref: { column: "asset_id" } },
            { kind: "column", ref: { column: "format" } },
            { kind: "column", ref: { column: "table_names" } },
        ],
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

/**
 * Whether a `table_names` cell names at least one table. The results route sends an array column
 * as JSON text (`["data"]`); an array value is read as it is. An empty array, `null` or text that
 * is not a JSON array is "no table".
 */
export function namesATable(value: unknown): boolean {
    if (Array.isArray(value)) return value.length > 0;
    if (typeof value !== "string") return false;
    try {
        const parsed = JSON.parse(value);
        return Array.isArray(parsed) && parsed.length > 0;
    } catch {
        return false;
    }
}

const cellReader = (result: ResultSet) => {
    const at = new Map(result.columns.map((column, index) => [column.name, index]));
    return (row: unknown[], name: string): unknown => {
        const index = at.get(name);
        return index === undefined ? undefined : row[index];
    };
};

/** The list from the totals and, when it could be read, the per-file rows. */
export function buildIncludedAssets(totals: ResultSet, files?: ResultSet): IncludedAsset[] {
    const tableFiles = new Map<string, { count: number; formats: Set<string> }>();
    if (files) {
        const read = cellReader(files);
        for (const row of files.rows) {
            const assetId = toText(read(row, "asset_id"));
            if (!assetId || !namesATable(read(row, "table_names"))) continue;
            const entry = tableFiles.get(assetId) ?? { count: 0, formats: new Set<string>() };
            entry.count += 1;
            const format = toText(read(row, "format"));
            if (format) entry.formats.add(format);
            tableFiles.set(assetId, entry);
        }
    }
    const read = cellReader(totals);
    const assets: IncludedAsset[] = [];
    for (const row of totals.rows) {
        const assetId = toText(read(row, "asset_id"));
        if (!assetId) continue;
        const entry = tableFiles.get(assetId);
        assets.push({
            assetId,
            fileCount: toCount(read(row, "file_count")),
            tableFileCount: entry?.count ?? 0,
            tableFormats: Array.from(entry?.formats ?? []).sort(),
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

/**
 * The sentence over the Assets included list: N counted, M listed (assets with indexed files), and
 * N - M with none yet. The count can hold assets with no file in the index (a first run still
 * building, or no file the catalog can read), and a list read from the file index cannot show them.
 */
export function listedSentence(
    count: number,
    truncated: boolean,
    listed: number,
    assetWord: string,
    assetsWord: string
): string {
    const counted = `${truncated ? "At least " : ""}${count} ${
        count === 1 && !truncated ? assetWord : assetsWord
    } ${count === 1 && !truncated ? "has" : "have"} a Data Catalog that you may read`;
    const shown = Math.min(listed, count);
    const rest = count - shown;
    const why = "no indexed files yet (still building, or no data files the catalog can read).";
    // A cut count has an unknown rest, so it is not given a number.
    const tail = truncated
        ? `; the others have ${why}`
        : rest > 0
        ? `; the other ${rest} ${rest === 1 ? "has" : "have"} ${why}`
        : ".";
    return `${counted}; ${shown} of them ${
        shown === 1 ? "has" : "have"
    } indexed files (listed below)${tail}`;
}

const isAssetFilter = (node: Predicate | undefined): node is Extract<Predicate, { kind: "in" }> =>
    node?.kind === "in" &&
    node.ref.column === "asset_id" &&
    !node.ref.field &&
    node.ref.mapKey === undefined &&
    !node.negate &&
    node.literals.every((literal) => typeof literal === "string");

/**
 * The reverse of `withAssetFilter`, for a recent query loaded back into the form: the request
 * without the condition the Assets filter added, and the asset ids it held. A request the filter
 * did not shape is returned as it is, with no ids.
 */
export function splitAssetFilter(request: DataCatalogQueryRequest): {
    request: DataCatalogQueryRequest;
    assetIds: string[];
} {
    if (request.table !== "file_index" || !request.where) return { request, assetIds: [] };
    const where = request.where;
    if (isAssetFilter(where)) {
        const rest = { ...request };
        delete rest.where;
        return { request: rest, assetIds: where.literals as string[] };
    }
    if (where.kind === "and" && where.args.length === 2 && isAssetFilter(where.args[1])) {
        return {
            request: { ...request, where: where.args[0] },
            assetIds: where.args[1].literals as string[],
        };
    }
    return { request, assetIds: [] };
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
