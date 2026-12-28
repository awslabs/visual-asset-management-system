/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Spinner from "@cloudscape-design/components/spinner";
import {
    USAGE_LABELS,
    USAGE_TEXT,
    filesDelivered,
    lastActor,
    usageSectionLabel,
    usageUnavailableForAsset,
} from "../../common/constants/usageMetricsLabels";
import { SpokenValue } from "./ScreenReaderText";
import {
    EM_DASH,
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

interface Row {
    label: string;
    value: string;
    /** The actor of the last event, only when the API returned it for this caller. */
    by?: string | null;
}

/** The rows of the panel, from the metrics the API returned. A missing metric reads as a dash. */
export function usageRows(metrics: AssetUsageState["metrics"]): Row[] {
    const files = metricFileCount(metrics, METRIC_DOWNLOADS);
    const dl = formatMetricCount(metricCount(metrics, METRIC_DOWNLOADS));
    return [
        {
            label: USAGE_LABELS.downloads,
            value: files === null ? dl : `${dl} (${filesDelivered(files)})`,
        },
        {
            label: USAGE_LABELS.viewerDownloads,
            value: formatMetricCount(metricCount(metrics, METRIC_VIEWER_DOWNLOADS)),
        },
        {
            label: USAGE_LABELS.uploads,
            value: formatMetricCount(metricCount(metrics, METRIC_UPLOADS)),
        },
        {
            label: USAGE_LABELS.workflowRuns,
            value: formatMetricCount(metricCount(metrics, METRIC_WORKFLOWS)),
        },
        {
            label: USAGE_LABELS.favorites,
            value: formatMetricCount(metricCount(metrics, METRIC_FAVORITES)),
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
 * Overall usage of one asset: counts, last dates and, only when the API sent it, who acted last.
 * The nine values sit in a three-column grid, so rows stay even on a narrow container. A failed read says so; it is never shown as zeros.
 */
export const AssetUsagePanel: React.FC<{ usage: AssetUsageState }> = ({ usage }) => {
    if (usage.loading) {
        return (
            <Box margin={{ top: "s" }}>
                <Spinner /> {USAGE_TEXT.loadingUsage}
            </Box>
        );
    }
    if (usage.failed || !usage.metrics) {
        return (
            <Box margin={{ top: "s" }} color="text-status-inactive" data-testid="usage-unavailable">
                <span role="status">{usageUnavailableForAsset()}</span>
            </Box>
        );
    }
    return (
        <section aria-label={usageSectionLabel()} data-testid="asset-usage-panel">
            <Box margin={{ top: "xs" }}>
                <ColumnLayout columns={3} variant="text-grid">
                    {usageRows(usage.metrics).map((row) => (
                        <div key={row.label}>
                            <Box variant="awsui-key-label">{row.label}</Box>
                            <div>
                                {row.value === EM_DASH ? (
                                    <SpokenValue
                                        visible={row.value}
                                        spoken={USAGE_TEXT.noneRecorded}
                                    />
                                ) : (
                                    row.value
                                )}
                                {row.by && (
                                    <Box
                                        variant="small"
                                        color="text-body-secondary"
                                        display="inline"
                                    >
                                        {" "}
                                        {lastActor(row.by)}
                                    </Box>
                                )}
                            </div>
                        </div>
                    ))}
                </ColumnLayout>
            </Box>
        </section>
    );
};

export default AssetUsagePanel;
