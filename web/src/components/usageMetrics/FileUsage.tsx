/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import Icon from "@cloudscape-design/components/icon";
import Popover from "@cloudscape-design/components/popover";
import { SpokenValue } from "./ScreenReaderText";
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
        { label: "Downloads", value: formatMetricCount(metricCount(metrics, METRIC_DOWNLOADS)) },
        {
            label: "Viewer downloads",
            value: formatMetricCount(metricCount(metrics, METRIC_VIEWER_DOWNLOADS)),
        },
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
    ];
}

/** The rows as a compact definition list. */
export const FileUsageList: React.FC<{ metrics: MetricsById }> = ({ metrics }) => (
    <dl style={{ margin: 0, display: "grid", gridTemplateColumns: "auto 1fr", gap: "2px 12px" }}>
        {fileUsageRows(metrics).map((row) => (
            <React.Fragment key={row.label}>
                <dt style={{ fontWeight: "bold" }}>{row.label}</dt>
                <dd style={{ margin: 0 }}>
                    {row.value}
                    {row.by && (
                        <Box variant="small" color="text-body-secondary" display="inline">
                            {" "}
                            by {row.by}
                        </Box>
                    )}
                </dd>
            </React.Fragment>
        ))}
    </dl>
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
        style={{ marginLeft: "6px" }}
    >
        <Popover
            header="Usage"
            position="right"
            size="medium"
            triggerType="custom"
            dismissAriaLabel="Close usage"
            content={<FileUsageList metrics={metrics} />}
        >
            <button
                type="button"
                aria-label={`Usage of ${fileName}`}
                data-testid="file-usage-button"
                style={{
                    background: "none",
                    border: 0,
                    padding: 0,
                    cursor: "pointer",
                    color: "var(--vams-color-info, inherit)",
                }}
            >
                <Icon name="status-info" size="small" />
            </button>
        </Popover>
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
            spoken="Usage not available"
        />
    );
