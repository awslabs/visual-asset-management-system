/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import Synonyms from "../../synonyms";

/**
 * Counts of the assets a logical-table query left out, by reason. The API returns counts only, so
 * the page never learns the id of an asset the caller may not read.
 */
export interface AssetsExcluded {
    schemaMismatch?: number;
    noSuchTable?: number;
    outOfTimeRange?: number;
    unsupportedSource?: number;
    truncated?: number;
}

const count = (value: unknown): number =>
    typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;

/** Reads the counts from a response body; a missing or malformed field counts as zero. */
export function readAssetsExcluded(value: unknown): AssetsExcluded | undefined {
    if (!value || typeof value !== "object") return undefined;
    const source = value as Record<string, unknown>;
    const result: AssetsExcluded = {
        schemaMismatch: count(source.schemaMismatch),
        noSuchTable: count(source.noSuchTable),
        outOfTimeRange: count(source.outOfTimeRange),
        unsupportedSource: count(source.unsupportedSource),
        truncated: count(source.truncated),
    };
    return result;
}

const plural = (n: number): string => (n === 1 ? Synonyms.asset : Synonyms.assets);

/**
 * "N of M assets" for a logical-table query: N the assets the statement read, M the assets the
 * caller may read that hold the table. Without N there is nothing to say; without M the sentence
 * names N alone.
 */
export function coverageSentence(included?: number, holding?: number): string | undefined {
    if (included === undefined) return undefined;
    if (holding === undefined || holding < included) {
        return `${included.toLocaleString("en-US")} ${plural(included)} queried.`;
    }
    return `${included.toLocaleString("en-US")} of ${holding.toLocaleString("en-US")} ${plural(
        holding
    )} queried.`;
}

/**
 * M of "N of M": the API's `assetsReadable` when it sends one, else the assets included plus every
 * count left out, else the schema route's count for the table. Undefined when none is known.
 */
export function holdingTotal(
    included: number | undefined,
    excluded: AssetsExcluded | undefined,
    readable: number | undefined,
    tableCount: number | undefined
): number | undefined {
    if (typeof readable === "number" && readable >= 0) return Math.floor(readable);
    if (included !== undefined && excluded) {
        return (
            included + Object.values(excluded).reduce<number>((sum, value) => sum + count(value), 0)
        );
    }
    return tableCount;
}

/** One sentence per reason that left assets out, in a fixed order. */
export function excludedSentences(excluded?: AssetsExcluded): string[] {
    if (!excluded) return [];
    const out: string[] = [];
    const mismatch = count(excluded.schemaMismatch);
    if (mismatch > 0) {
        out.push(
            `${mismatch.toLocaleString("en-US")} ${plural(
                mismatch
            )} left out because a column type differs from the other ${Synonyms.assets}.`
        );
    }
    const range = count(excluded.outOfTimeRange);
    if (range > 0) {
        out.push(
            `${range.toLocaleString("en-US")} ${plural(
                range
            )} left out because no file overlaps the time range.`
        );
    }
    const unsupported = count(excluded.unsupportedSource);
    if (unsupported > 0) {
        out.push(
            `${unsupported.toLocaleString("en-US")} ${plural(
                unsupported
            )} left out because the table reads folders the query cannot cover.`
        );
    }
    const cut = count(excluded.truncated);
    if (cut > 0) {
        out.push(
            `${cut.toLocaleString("en-US")} ${plural(
                cut
            )} left out because there are too many for one query.`
        );
    }
    const none = count(excluded.noSuchTable);
    if (none > 0) {
        out.push(
            `${none.toLocaleString("en-US")} ${plural(
                none
            )} left out because the table is not there any more.`
        );
    }
    return out;
}

/** The hint under the table select: how many readable assets hold the logical table. */
export function holdingSentence(holding?: number): string | undefined {
    if (holding === undefined || holding < 0) return undefined;
    return `${holding.toLocaleString("en-US")} ${plural(holding)} you may read ${
        holding === 1 ? "holds" : "hold"
    } this table.`;
}
