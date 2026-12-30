/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import Spinner from "@cloudscape-design/components/spinner";
import {
    USAGE_LABELS,
    USAGE_TEXT,
    filesDelivered,
    usageSectionLabel,
    usageUnavailableForAsset,
} from "../../common/constants/usageMetricsLabels";
import { SpokenValue } from "./ScreenReaderText";
import { UsageIconPopover } from "./FileUsage";
import ActorLine from "./ActorLine";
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
 * Overall usage of one asset as a single icon with a popover (the asset's Usage row in the File
 * Manager, shown when the asset's root node is selected). The popover lists the counts, the last
 * dates and, only when the API sent it, who acted last. A failed read says so inside the popover;
 * it is never shown as zeros.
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
        >
            <KeyValuePairs
                columns={2}
                items={usageRows(usage.metrics).map((row) => ({
                    label: row.label,
                    value: (
                        <span data-testid="asset-usage-field">
                            {row.value === EM_DASH ? (
                                <SpokenValue visible={row.value} spoken={USAGE_TEXT.noneRecorded} />
                            ) : (
                                row.value
                            )}
                            {row.by && <ActorLine actor={row.by} />}
                        </span>
                    ),
                }))}
            />
        </UsageIconPopover>
    );
};

export default AssetUsagePanel;
