/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { FileInfo } from "../../visualizerPlugin/core/types";
import {
    getDataCatalogQuery,
    getDataCatalogQueryResults,
    startAssetDataCatalogQuery,
    startDatabaseDataCatalogQuery,
    type DataCatalogResolvedFile,
} from "./api/assetDataCatalogAPIService";
import { nextPollDelayMs } from "./constants";
import { toRequestBody } from "./dslTypes";
import type { DataCatalogQueryRequest, Predicate, ScalarLiteral } from "./dslTypes";

type Scope = { databaseId: string; assetId?: string };

/**
 * The viewer's files for a resolved query. `key` is `relativeFileKey` exactly as the API gave it,
 * with no trimming and no collapsing of slashes, so a path with an empty folder name keeps its own
 * identity on the bulk download route.
 */
export function toDatasetFiles(files: DataCatalogResolvedFile[]): FileInfo[] {
    return files.map((file) => {
        const info: FileInfo = {
            filename: file.relativeFileKey.slice(file.relativeFileKey.lastIndexOf("/") + 1),
            key: file.relativeFileKey,
            isDirectory: false,
            assetId: file.assetId,
            databaseId: file.databaseId,
        };
        if (file.versionId) info.versionId = file.versionId;
        return info;
    });
}

const MS_TO_NS = BigInt(1_000_000);

/** A literal as nanoseconds since the epoch, in decimal digits; undefined when it is not a time. */
function literalToNs(literal: ScalarLiteral): string | undefined {
    if (typeof literal === "bigint") return literal.toString();
    if (typeof literal === "object") {
        if (literal.kind === "decimal") return undefined;
        const ms = Date.parse(
            literal.kind === "date" ? `${literal.value}T00:00:00Z` : literal.value
        );
        return Number.isNaN(ms) ? undefined : (BigInt(ms) * MS_TO_NS).toString();
    }
    return undefined;
}

/** The time window a request asks for: a top-level `timeRange`, or one inside a top-level `and`. */
export function deriveTimeRange(
    request: DataCatalogQueryRequest
): { startNs: string; endNs: string } | undefined {
    const where = request.where;
    if (!where) return undefined;
    const candidates: Predicate[] = "args" in where && where.kind === "and" ? where.args : [where];
    for (const node of candidates) {
        if (node.kind !== "timeRange") continue;
        const startNs = literalToNs(node.from);
        const endNs = literalToNs(node.to);
        if (startNs !== undefined && endNs !== undefined) return { startNs, endNs };
    }
    return undefined;
}

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
const MAX_LOOKUP_POLLS = 12;

/**
 * The start time of each file, in nanoseconds, from the `file_index` table: one `rows` query with
 * an `in` condition on `relative_key`. A key two assets share with different start times is left
 * out, and so is a file with no start time. Any failure returns nothing, and files then play from
 * their start.
 */
export async function lookupFileStartNs(
    scope: Scope,
    files: FileInfo[]
): Promise<Record<string, string>> {
    const keys = Array.from(new Set(files.map((file) => file.key)));
    if (keys.length === 0) return {};
    const request: DataCatalogQueryRequest = {
        table: "file_index",
        mode: "rows",
        select: [
            { kind: "column", ref: { column: "asset_id" } },
            { kind: "column", ref: { column: "relative_key" } },
            { kind: "column", ref: { column: "start_time_ns" } },
        ],
        where: { kind: "in", ref: { column: "relative_key" }, literals: keys },
        limit: 1000,
    };
    try {
        const body = toRequestBody(request);
        const [started, start] = scope.assetId
            ? await startAssetDataCatalogQuery(scope.databaseId, scope.assetId, body)
            : await startDatabaseDataCatalogQuery(scope.databaseId, body);
        if (!started) return {};
        for (let attempt = 0; attempt < MAX_LOOKUP_POLLS; attempt++) {
            await sleep(nextPollDelayMs(attempt));
            const [ok, status] = await getDataCatalogQuery(start.queryId);
            if (!ok) continue;
            if (status.status === "SUCCEEDED") {
                const [read, page] = await getDataCatalogQueryResults(start.queryId, {
                    pageSize: 1000,
                });
                if (!read) return {};
                const names = page.columns.map((column) => column.name);
                const keyAt = names.indexOf("relative_key");
                const startAt = names.indexOf("start_time_ns");
                if (keyAt < 0 || startAt < 0) return {};
                const found = new Map<string, string | null>();
                for (const row of page.rows) {
                    const key = String(row[keyAt]);
                    const value = row[startAt];
                    const text = value === null || value === undefined ? null : String(value);
                    if (found.has(key) && found.get(key) !== text) found.set(key, null);
                    else if (!found.has(key)) found.set(key, text);
                }
                const result: Record<string, string> = {};
                found.forEach((value, key) => {
                    if (value !== null) result[key] = value;
                });
                return result;
            }
            if (status.status === "FAILED" || status.status === "CANCELLED") return {};
        }
    } catch {
        return {};
    }
    return {};
}
