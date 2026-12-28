/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import Grid, { GridProps } from "@cloudscape-design/components/grid";
import Spinner from "@cloudscape-design/components/spinner";
import {
    USAGE_LABELS,
    USAGE_TEXT,
    filesDelivered,
    usageSectionLabel,
    usageUnavailableForAsset,
} from "../../common/constants/usageMetricsLabels";
import { SpokenValue } from "./ScreenReaderText";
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

/** Three equal columns when the page passes no grid of its own (12 Cloudscape grid columns). */
const DEFAULT_GRID: GridProps.ElementDefinition[] = [
    { colspan: { default: 12, xs: 4 } },
    { colspan: { default: 12, xs: 4 } },
    { colspan: { default: 12, xs: 4 } },
];

/**
 * The panel's three columns, top to bottom: counts first, then the dates. The three dates that can
 * carry "by <user>" share the last row, so a line under one of them never pushes a row out of line
 * with its neighbours.
 */
const COLUMNS: string[][] = [
    [USAGE_LABELS.downloads, USAGE_LABELS.workflowRuns, USAGE_LABELS.lastDownload],
    [USAGE_LABELS.viewerDownloads, USAGE_LABELS.favorites, USAGE_LABELS.lastViewed],
    [USAGE_LABELS.uploads, USAGE_LABELS.lastWorkflowRun, USAGE_LABELS.lastUpload],
];

/**
 * Overall usage of one asset: counts, last dates and, only when the API sent it, who acted last.
 * One Cloudscape `Grid` with the column definition the page passes (the asset header passes its own,
 * so the values line up under the header's columns at every breakpoint); each column stacks three
 * fields with the header's label size and spacing, so a narrow page stacks them the way it stacks
 * the header. "by <user>" is a line of its own. A failed read says so; it is never shown as zeros.
 */
export const AssetUsagePanel: React.FC<{
    usage: AssetUsageState;
    gridDefinition?: GridProps.ElementDefinition[];
}> = ({ usage, gridDefinition = DEFAULT_GRID }) => {
    if (usage.loading) {
        return (
            <Box margin={{ bottom: "m" }}>
                <Spinner /> {USAGE_TEXT.loadingUsage}
            </Box>
        );
    }
    if (usage.failed || !usage.metrics) {
        return (
            <Box
                margin={{ bottom: "m" }}
                color="text-status-inactive"
                data-testid="usage-unavailable"
            >
                <span role="status">{usageUnavailableForAsset()}</span>
            </Box>
        );
    }
    const byLabel = new Map(usageRows(usage.metrics).map((row) => [row.label, row]));
    return (
        <section aria-label={usageSectionLabel()} data-testid="asset-usage-panel">
            <Box margin={{ top: "xxs" }}>
                <Grid gridDefinition={gridDefinition}>
                    {COLUMNS.map((column, index) => (
                        <div key={index} data-testid="asset-usage-column">
                            {column.map((label) => {
                                const row = byLabel.get(label)!;
                                return (
                                    <div key={label} data-testid="asset-usage-field">
                                        <Box
                                            fontSize="heading-s"
                                            fontWeight="bold"
                                            margin={{ bottom: "xxs" }}
                                        >
                                            {row.label}
                                        </Box>
                                        <Box margin={{ bottom: "m" }}>
                                            {row.value === EM_DASH ? (
                                                <SpokenValue
                                                    visible={row.value}
                                                    spoken={USAGE_TEXT.noneRecorded}
                                                />
                                            ) : (
                                                row.value
                                            )}
                                            {row.by && <ActorLine actor={row.by} />}
                                        </Box>
                                    </div>
                                );
                            })}
                        </div>
                    ))}
                </Grid>
            </Box>
        </section>
    );
};

export default AssetUsagePanel;
