/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import Popover from "@cloudscape-design/components/popover";
import SpaceBetween from "@cloudscape-design/components/space-between";
import { USAGE_LABELS, USAGE_TEXT, usageOfFile } from "../../common/constants/usageMetricsLabels";
import { SpokenValue } from "./ScreenReaderText";
import ActorLine, { UsageFileName } from "./ActorLine";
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
                // Left of the trigger, in the file tree's own column: the details pane beside the
                // tree holds the action buttons, and with its layout (issue #2912) they can sit at
                // any height, so a popover that reaches into that pane can cover them. Medium is the
                // width that fits the tree column; Cloudscape flips it when there is no room on the
                // left. In a portal, so the pane's overflow cannot clip it.
                position="left"
                size="medium"
                renderWithPortal
                triggerType="custom"
                dismissAriaLabel={USAGE_TEXT.closeUsage}
                content={
                    // The file is named first, because the popover may cover the row it belongs to.
                    // A long name wraps (the header line would cut it at the close button).
                    <SpaceBetween size="s">
                        <UsageFileName name={fileName} />
                        <FileUsageList metrics={metrics} />
                    </SpaceBetween>
                }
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

/**
 * One icon button that opens a popover with `children` (a hover tooltip alone is not reachable by
 * keyboard, so the button is focusable and a click or Enter opens it). Used for the usage row of a
 * file and of the asset root in the details pane.
 */
export const UsageIconPopover: React.FC<{
    ariaLabel: string;
    testId: string;
    wrapperTestId: string;
    children: React.ReactNode;
}> = ({ ariaLabel, testId, wrapperTestId, children }) => (
    <span data-testid={wrapperTestId}>
        <Popover
            header={USAGE_TEXT.usage}
            position="right"
            size="medium"
            renderWithPortal
            triggerType="custom"
            dismissAriaLabel={USAGE_TEXT.closeUsage}
            content={children}
        >
            <Button
                variant="inline-icon"
                iconName="status-info"
                ariaLabel={ariaLabel}
                data-testid={testId}
            />
        </Popover>
    </span>
);

/** The selected file's usage row: one icon whose popover lists the figures; a dash when the API sent none. */
export const FileUsageDetails: React.FC<{ metrics?: MetricsById | null; fileName?: string }> = ({
    metrics,
    fileName = "",
}) =>
    metrics ? (
        <UsageIconPopover
            ariaLabel={fileName ? usageOfFile(fileName) : USAGE_TEXT.usage}
            testId="file-usage-details-button"
            wrapperTestId="file-usage-details"
        >
            <FileUsageList metrics={metrics} />
        </UsageIconPopover>
    ) : (
        <SpokenValue
            testId="file-usage-unavailable"
            visible={EM_DASH}
            spoken={USAGE_TEXT.usageNotAvailable}
        />
    );
