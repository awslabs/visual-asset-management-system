/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Usage metrics and favorites API calls (#3103).
 *
 * Every function returns a tuple: `[true, data]` or `[false, message, status?]`. The API makes every
 * decision (who may read, who sees an actor, the favorites cap); this layer only sends the request and
 * words a refusal. Nothing here derives a permission.
 */

import { ApiError, apiClient } from "./apiClient";
import {
    FAVORITES_OFF_MESSAGE,
    FAVORITES_OFF_RESPONSE_MESSAGE,
} from "../common/constants/usageMetricsLabels";

/** One metric of an asset or file: a count, when it last happened and, only when the API sent it, who. */
export interface MetricEntry {
    count: number;
    /** Files delivered, for the metrics that count files as well as actions. */
    fileCount?: number;
    lastAt?: string;
    /** Sent by the API only to a caller who may also edit the asset. */
    lastBy?: string;
}

export type MetricsById = Record<string, MetricEntry>;

export interface AssetMetricsResult {
    metrics: MetricsById;
    /** The caller's own favorite flag; null when the API could not read it (unknown, never false). */
    isFavorite: boolean | null;
}

export interface FavoriteResult {
    isFavorite: boolean;
    changed: boolean;
}

export type ServiceFailure = [false, string, number?];

export const FAVORITES_BUSY_MESSAGE = "Favorites are busy. Try again in a moment.";
export const FAVORITES_FAILED_MESSAGE = "The favorite could not be changed. Try again.";
export const ASSET_NOT_FOUND_MESSAGE = "This asset could not be found.";
export const METRICS_FAILED_MESSAGE = "Usage metrics could not be loaded.";

function failureOf(error: unknown, fallback: string): ServiceFailure {
    if (error instanceof ApiError) {
        const apiMessage = typeof error.body?.message === "string" ? error.body.message : "";
        return [false, apiMessage || fallback, error.status];
    }
    return [false, fallback, undefined];
}

const assetPath = (databaseId: string, assetId: string) =>
    `database/${encodeURIComponent(databaseId)}/assets/${encodeURIComponent(assetId)}`;

/** The asset's usage counters and the caller's own favorite flag. */
export async function fetchAssetMetrics({
    databaseId,
    assetId,
    signal,
}: {
    databaseId: string;
    assetId: string;
    signal?: AbortSignal;
}): Promise<[true, AssetMetricsResult] | ServiceFailure> {
    try {
        const response = await apiClient.get(`${assetPath(databaseId, assetId)}/metrics`, {
            ...(signal ? { signal } : {}),
        });
        if (!response || typeof response.metrics !== "object" || response.metrics === null) {
            return [false, METRICS_FAILED_MESSAGE];
        }
        // `isFavorite` is a boolean, or null when the API could not read the caller's row. A response
        // without the key (an older API) is unknown as well, never "not a favorite".
        const flag = typeof response.isFavorite === "boolean" ? response.isFavorite : null;
        return [true, { metrics: response.metrics, isFavorite: flag }];
    } catch (error) {
        return failureOf(error, METRICS_FAILED_MESSAGE);
    }
}

/**
 * Adds (`favorite` true) or removes (false) the caller's own favorite. The caller is named by the
 * token, never by the request. Both are idempotent.
 */
export async function setAssetFavorite({
    databaseId,
    assetId,
    favorite,
}: {
    databaseId: string;
    assetId: string;
    favorite: boolean;
}): Promise<[true, FavoriteResult] | ServiceFailure> {
    try {
        const path = `${assetPath(databaseId, assetId)}/favorite`;
        const response = favorite ? await apiClient.put(path, {}) : await apiClient.del(path, {});
        return [
            true,
            { isFavorite: response?.isFavorite === true, changed: response?.changed === true },
        ];
    } catch (error) {
        return failureOf(error, FAVORITES_FAILED_MESSAGE);
    }
}

/** The words shown for a refused favorite change; the API's own text for the cap, a fixed text otherwise. */
export function favoriteFailureMessage(message: string, status?: number): string {
    // The favorites routes answer 404 "Not found" with the switch off and "Asset not found" for an
    // asset the caller cannot read.
    if (status === 404)
        return message === FAVORITES_OFF_RESPONSE_MESSAGE
            ? FAVORITES_OFF_MESSAGE
            : ASSET_NOT_FOUND_MESSAGE;
    if (status === 429) return FAVORITES_BUSY_MESSAGE;
    // 409 is the cap: the API names the limit.
    return message || FAVORITES_FAILED_MESSAGE;
}
