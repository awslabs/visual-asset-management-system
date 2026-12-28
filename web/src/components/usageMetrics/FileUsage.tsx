/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import Popover from "@cloudscape-design/components/popover";
import { USAGE_LABELS, USAGE_TEXT, usageOfFile } from "../../common/constants/usageMetricsLabels";
import { SpokenValue } from "./ScreenReaderText";
import ActorLine from "./ActorLine";
import {
    EM_DASH,
    formatMetricCount,
    formatMetricDate,
    metricCount,
    metricLastAt,
    metricLastBy,
    METRIC_DOWNLOADS,
    METRIC_VIEWER_DOWNLOADS,
} from "./usageMetricsView";
import type { MetricsById } from "../../services/UsageMetricsService";

export interface FileUsageRow {
    label: string;
    value: string;
    by?: string | null;
}

/**
 * The per-file rows: downloads, viewer downloads, last download and last viewed (the last viewer
 * pull). `by` is set only when the API returned the actor for this caller.
 */
export function fileUsageRows(metrics: MetricsById): FileUsageRow[] {
    return [
        {
            label: USAGE_LABELS.downloads,
            value: formatMetricCount(metricCount(metrics, METRIC_DOWNLOADS)),
        },
        {
            label: USAGE_LABELS.viewerDownloads,
            value: formatMetricCount(metricCount(metrics, METRIC_VIEWER_DOWNLOADS)),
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
    ];
}

/** The rows as Cloudscape key-value pairs: two columns, wrapping with the container. */
export const FileUsageList: React.FC<{ metrics: MetricsById }> = ({ metrics }) => (
    <KeyValuePairs
        columns={2}
        items={fileUsageRows(metrics).map((row) => ({
            label: row.label,
            value: (
                <>
                    {row.value}
                    {row.by && <ActorLine actor={row.by} />}
                </>
            ),
        }))}
    />
);

/**
 * A small icon button beside a file in the tree. It opens a popover with the file's usage (a hover
 * tooltip alone is not reachable by keyboard, so the button is focusable and a click or Enter opens
 * it). Rendered only for a file whose metrics the API returned; the row stays uncluttered.
 */
export const FileUsagePopover: React.FC<{ fileName: string; metrics: MetricsById }> = ({
    fileName,
    metrics,
}) => (
    <span
        onClick={(event) => event.stopPropagation()}
        onKeyDown={(event) => event.stopPropagation()}
    >
        <Box display="inline-block" margin={{ left: "xs" }}>
            <Popover
                header={USAGE_TEXT.usage}
                // Large: the four values sit in two columns, so the popover is two rows high. It
                // opens below its file, so it covers neither the row's own icons nor the details
                // pane's actions to the right, nor the asset's usage values above. In a portal, so
                // the pane's overflow cannot clip it.
                position="bottom"
                size="large"
                renderWithPortal
                triggerType="custom"
                dismissAriaLabel={USAGE_TEXT.closeUsage}
                content={<FileUsageList metrics={metrics} />}
            >
                {/* inline-icon: a 24 px target with Cloudscape's own focus ring */}
                <Button
                    variant="inline-icon"
                    iconName="status-info"
                    ariaLabel={usageOfFile(fileName)}
                    data-testid="file-usage-button"
                />
            </Popover>
        </Box>
    </span>
);

/** The same usage for the selected file's details panel; a dash when the API sent none. */
export const FileUsageDetails: React.FC<{ metrics?: MetricsById | null }> = ({ metrics }) =>
    metrics ? (
        <div data-testid="file-usage-details">
            <FileUsageList metrics={metrics} />
        </div>
    ) : (
        <SpokenValue
            testId="file-usage-unavailable"
            visible={EM_DASH}
            spoken={USAGE_TEXT.usageNotAvailable}
        />
    );
