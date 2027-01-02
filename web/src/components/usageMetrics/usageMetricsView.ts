/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Reading usage metrics for display (#3103). Pure helpers, no requests and no permission logic: the
 * API decides what a caller may see, and these only show what was sent.
 *
 * A `metrics` object that is missing or null (the API could not read it) never reads as zero: the
 * helpers return null and the views show an em dash with an accessible label.
 */

import { featuresEnabled } from "../../common/constants/featuresEnabled";
import { appCache } from "../../services/appCache";
import { USAGE_TEXT } from "../../common/constants/usageMetricsLabels";
import type { MetricEntry, MetricsById } from "../../services/UsageMetricsService";

export const USAGE_UNAVAILABLE_LABEL = USAGE_TEXT.usageNotAvailable;
export const EM_DASH = "\u2014";

/** Metric ids the API returns (usageMetricsRegistry). */
export const METRIC_DOWNLOADS = "dl";
export const METRIC_VIEWER_DOWNLOADS = "dlViewer";
export const METRIC_UPLOADS = "ul";
export const METRIC_WORKFLOWS = "wf";
export const METRIC_FAVORITES = "fav";

/** Whether the deployment lists the USAGEMETRICS switch in `/secure-config` (the app config). */
export function usageMetricsEnabled(config: any = appCache.getItem("config")): boolean {
    const enabled = config?.featuresEnabled;
    return Array.isArray(enabled) && enabled.includes(featuresEnabled.USAGEMETRICS);
}

function entryOf(metrics: MetricsById | null | undefined, id: string): MetricEntry | null {
    if (!metrics || typeof metrics !== "object") return null;
    const entry = metrics[id];
    return entry && typeof entry === "object" ? entry : null;
}

/** The count of a metric, or null when the metrics are missing (never zero for unreadable). */
export function metricCount(metrics: MetricsById | null | undefined, id: string): number | null {
    const entry = entryOf(metrics, id);
    return entry && Number.isFinite(entry.count) ? entry.count : null;
}

/** The files-delivered count of a metric that carries one, or null. */
export function metricFileCount(
    metrics: MetricsById | null | undefined,
    id: string
): number | null {
    const entry = entryOf(metrics, id);
    return entry && Number.isFinite(entry.fileCount) ? (entry.fileCount as number) : null;
}

export function metricLastAt(metrics: MetricsById | null | undefined, id: string): string | null {
    return entryOf(metrics, id)?.lastAt || null;
}

/** The actor of the last event, present only when the API returned it for this caller. */
export function metricLastBy(metrics: MetricsById | null | undefined, id: string): string | null {
    return entryOf(metrics, id)?.lastBy || null;
}

/** A date for display; an unreadable value is shown as it is, never as a guessed date. */
export function formatMetricDate(value: string | null | undefined): string {
    if (!value) return EM_DASH;
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

/** A count for display: the number, or an em dash when the metrics were not read. */
export function formatMetricCount(count: number | null): string {
    return count === null ? EM_DASH : count.toLocaleString();
}

/**
 * The database list fields the table sorts and shows, flattened from each row's `metrics`. Every
 * field is null when the row has no metrics, so the cell can show a dash instead of zero.
 */
export function withDatabaseUsageFields<T extends { metrics?: MetricsById | null }>(rows: T[]) {
    return rows.map((row) => {
        const metrics = row?.metrics ?? null;
        return {
            ...row,
            usageDownloads: metricCount(metrics, METRIC_DOWNLOADS),
            usageViewerDownloads: metricCount(metrics, METRIC_VIEWER_DOWNLOADS),
            usageUploads: metricCount(metrics, METRIC_UPLOADS),
            usageFavorites: metricCount(metrics, METRIC_FAVORITES),
            usageLastDownload: metricLastAt(metrics, METRIC_DOWNLOADS),
            usageLastViewed: metricLastAt(metrics, METRIC_VIEWER_DOWNLOADS),
            usageLastUpload: metricLastAt(metrics, METRIC_UPLOADS),
        };
    });
}

/**
 * The asset list fields the table sorts and shows, flattened from each row's `metrics`, `isFavorite`
 * and `favCount` (`includeMetrics=true`). Every field is null when the API sent no value, so the
 * cell shows a dash instead of zero or "not a favorite". `usageFavorites` follows `favCount`, which
 * the list updates on a star toggle, and falls back to the metric.
 */
export function withAssetUsageFields<
    T extends { metrics?: MetricsById | null; favCount?: number | null }
>(rows: T[]) {
    return rows.map((row) => {
        const metrics = row?.metrics ?? null;
        const favCount =
            typeof row?.favCount === "number" && Number.isFinite(row.favCount)
                ? row.favCount
                : metricCount(metrics, METRIC_FAVORITES);
        return {
            ...row,
            usageDownloads: metricCount(metrics, METRIC_DOWNLOADS),
            usageViewerDownloads: metricCount(metrics, METRIC_VIEWER_DOWNLOADS),
            usageUploads: metricCount(metrics, METRIC_UPLOADS),
            usageWorkflowRuns: metricCount(metrics, METRIC_WORKFLOWS),
            usageFavorites: favCount,
            usageLastDownload: metricLastAt(metrics, METRIC_DOWNLOADS),
        };
    });
}
