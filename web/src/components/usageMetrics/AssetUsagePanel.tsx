/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import Spinner from "@cloudscape-design/components/spinner";
import {
    USAGE_GROUPS,
    USAGE_LABELS,
    USAGE_TEXT,
    filesDelivered,
    usageSectionLabel,
    usageUnavailableForAsset,
} from "../../common/constants/usageMetricsLabels";
import { UsageIconPopover } from "./FileUsage";
import UsageColumns, { type UsageGroup, type UsageRow } from "./UsageColumns";
import {
    formatMetricCount,
    formatMetricDate,
    metricCount,
    metricFileCount,
    metricLastAt,
    metricLastBy,
    METRIC_DOWNLOADS,
    METRIC_FAVORITES,
    METRIC_UPLOADS,
    METRIC_VIEWER_DOWNLOADS,
    METRIC_WORKFLOWS,
} from "./usageMetricsView";
import type { AssetUsageState } from "./useAssetUsage";

type Row = UsageRow;

/** The rows of the panel, from the metrics the API returned. A missing metric reads as a dash. */
export function usageRows(metrics: AssetUsageState["metrics"]): Row[] {
    const files = metricFileCount(metrics, METRIC_DOWNLOADS);
    const dl = formatMetricCount(metricCount(metrics, METRIC_DOWNLOADS));
    return [
        {
            label: USAGE_LABELS.downloads,
            value: files === null ? dl : `${dl} (${filesDelivered(files)})`,
            count: metricCount(metrics, METRIC_DOWNLOADS),
            fileCount: files,
        },
        {
            label: USAGE_LABELS.viewerDownloads,
            value: formatMetricCount(metricCount(metrics, METRIC_VIEWER_DOWNLOADS)),
            count: metricCount(metrics, METRIC_VIEWER_DOWNLOADS),
        },
        {
            label: USAGE_LABELS.uploads,
            value: formatMetricCount(metricCount(metrics, METRIC_UPLOADS)),
            count: metricCount(metrics, METRIC_UPLOADS),
        },
        {
            label: USAGE_LABELS.workflowRuns,
            value: formatMetricCount(metricCount(metrics, METRIC_WORKFLOWS)),
            count: metricCount(metrics, METRIC_WORKFLOWS),
        },
        {
            label: USAGE_LABELS.favorites,
            value: formatMetricCount(metricCount(metrics, METRIC_FAVORITES)),
            count: metricCount(metrics, METRIC_FAVORITES),
        },
        {
            label: USAGE_LABELS.lastDownload,
            value: formatMetricDate(metricLastAt(metrics, METRIC_DOWNLOADS)),
            by: metricLastBy(metrics, METRIC_DOWNLOADS),
        },
        {
            label: USAGE_LABELS.lastViewed,
            value: formatMetricDate(metricLastAt(metrics, METRIC_VIEWER_DOWNLOADS)),
            by: metricLastBy(metrics, METRIC_VIEWER_DOWNLOADS),
        },
        {
            label: USAGE_LABELS.lastUpload,
            value: formatMetricDate(metricLastAt(metrics, METRIC_UPLOADS)),
            by: metricLastBy(metrics, METRIC_UPLOADS),
        },
        {
            label: USAGE_LABELS.lastWorkflowRun,
            value: formatMetricDate(metricLastAt(metrics, METRIC_WORKFLOWS)),
        },
    ];
}

/**
 * The rows in columns by kind: favorites and workflow runs, downloads and views, uploads. The
 * current popover has no file-type figure, so there is no type column.
 */
export function usageGroups(metrics: AssetUsageState["metrics"]): UsageGroup[] {
    const rows = usageRows(metrics);
    const pick = (...labels: string[]) =>
        labels.map((label) => rows.find((row) => row.label === label) as Row);
    return [
        {
            id: "favorites-workflows",
            heading: USAGE_GROUPS.favoritesWorkflows,
            rows: pick(
                USAGE_LABELS.favorites,
                USAGE_LABELS.workflowRuns,
                USAGE_LABELS.lastWorkflowRun
            ),
        },
        {
            id: "downloads",
            heading: USAGE_GROUPS.downloads,
            rows: pick(
                USAGE_LABELS.downloads,
                USAGE_LABELS.viewerDownloads,
                USAGE_LABELS.lastDownload,
                USAGE_LABELS.lastViewed
            ),
        },
        {
            id: "uploads",
            heading: USAGE_GROUPS.uploads,
            rows: pick(USAGE_LABELS.uploads, USAGE_LABELS.lastUpload),
        },
    ];
}

/**
 * Overall usage of one asset as a single icon with a popover (the asset's Usage row in the File
 * Manager, shown when the asset's root node is selected). The popover lists the counts, the last
 * dates and, only when the API sent it, who acted last, in columns by kind. A failed read says so
 * inside the popover; it is never shown as zeros.
 */
export const AssetUsagePanel: React.FC<{ usage: AssetUsageState }> = ({ usage }) => {
    if (usage.loading) {
        return (
            <Box data-testid="usage-loading">
                <Spinner /> {USAGE_TEXT.loadingUsage}
            </Box>
        );
    }
    if (usage.failed || !usage.metrics) {
        return (
            <UsageIconPopover
                ariaLabel={usageSectionLabel()}
                testId="asset-usage-button"
                wrapperTestId="usage-unavailable"
            >
                <span role="status">{usageUnavailableForAsset()}</span>
            </UsageIconPopover>
        );
    }
    return (
        <UsageIconPopover
            ariaLabel={usageSectionLabel()}
            testId="asset-usage-button"
            wrapperTestId="asset-usage-panel"
            size="large"
        >
            <UsageColumns groups={usageGroups(usage.metrics)} />
        </UsageIconPopover>
    );
};

export default AssetUsagePanel;
