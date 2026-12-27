/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import Spinner from "@cloudscape-design/components/spinner";
import Synonyms from "../../synonyms";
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
            label: "Downloads",
            value: files === null ? dl : `${dl} (${files.toLocaleString()} files)`,
        },
        {
            label: "Viewer downloads",
            value: formatMetricCount(metricCount(metrics, METRIC_VIEWER_DOWNLOADS)),
        },
        { label: "Uploads", value: formatMetricCount(metricCount(metrics, METRIC_UPLOADS)) },
        {
            label: "Workflow runs",
            value: formatMetricCount(metricCount(metrics, METRIC_WORKFLOWS)),
        },
        { label: "Favorites", value: formatMetricCount(metricCount(metrics, METRIC_FAVORITES)) },
        {
            label: "Last download",
            value: formatMetricDate(metricLastAt(metrics, METRIC_DOWNLOADS)),
            by: metricLastBy(metrics, METRIC_DOWNLOADS),
        },
        {
            label: "Last viewed",
            value: formatMetricDate(metricLastAt(metrics, METRIC_VIEWER_DOWNLOADS)),
            by: metricLastBy(metrics, METRIC_VIEWER_DOWNLOADS),
        },
        {
            label: "Last upload",
            value: formatMetricDate(metricLastAt(metrics, METRIC_UPLOADS)),
            by: metricLastBy(metrics, METRIC_UPLOADS),
        },
        {
            label: "Last workflow run",
            value: formatMetricDate(metricLastAt(metrics, METRIC_WORKFLOWS)),
        },
    ];
}

/**
 * Overall usage of one asset: counts, last dates and, only when the API sent it, who acted last.
 * The block wraps on a narrow container. A failed read says so; it is never shown as zeros.
 */
export const AssetUsagePanel: React.FC<{ usage: AssetUsageState }> = ({ usage }) => {
    if (usage.loading) {
        return (
            <Box margin={{ top: "s" }}>
                <Spinner /> Loading usage
            </Box>
        );
    }
    if (usage.failed || !usage.metrics) {
        return (
            <Box margin={{ top: "s" }} color="text-status-inactive" data-testid="usage-unavailable">
                <span role="status">
                    Usage metrics are not available for this {Synonyms.asset}.
                </span>
            </Box>
        );
    }
    return (
        <section aria-label={`${Synonyms.Asset} usage`} data-testid="asset-usage-panel">
            <div style={{ display: "flex", flexWrap: "wrap", gap: "8px 24px", marginTop: "8px" }}>
                {usageRows(usage.metrics).map((row) => (
                    <div key={row.label} style={{ minWidth: 0 }}>
                        <Box variant="awsui-key-label">{row.label}</Box>
                        <div>
                            {row.value === EM_DASH ? (
                                <SpokenValue visible={row.value} spoken="none recorded" />
                            ) : (
                                row.value
                            )}
                            {row.by && (
                                <Box variant="small" color="text-body-secondary" display="inline">
                                    {" "}
                                    by {row.by}
                                </Box>
                            )}
                        </div>
                    </div>
                ))}
            </div>
        </section>
    );
};

export default AssetUsagePanel;
