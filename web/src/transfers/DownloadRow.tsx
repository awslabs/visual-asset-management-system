/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { colorBorderDividerDefault } from "@cloudscape-design/design-tokens";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ProgressBar from "@cloudscape-design/components/progress-bar";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import {
    DOWNLOAD_STATE_COPY,
    DOWNLOAD_TERMINAL_STATES,
    NOT_RESUMABLE_COPY,
    getDownloadQueue,
    type DownloadItem,
} from "./downloads";

function formatBytes(bytes: number): string {
    if (bytes < 1024) return `${bytes} B`;
    const units = ["KB", "MB", "GB", "TB"];
    let value = bytes / 1024;
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) {
        value /= 1024;
        unit += 1;
    }
    return `${value.toFixed(value >= 10 ? 0 : 1)} ${units[unit]}`;
}

/** One download in the panel and on the Transfers page's Downloads segment. */
export function DownloadRow({ item }: { item: DownloadItem }) {
    const queue = getDownloadQueue();
    const copy = DOWNLOAD_STATE_COPY[item.state];
    const terminal = DOWNLOAD_TERMINAL_STATES.includes(item.state);
    const percent =
        item.sizeBytes === 0
            ? item.state === "succeeded"
                ? 100
                : 0
            : Math.floor((Math.min(item.bytesDone, item.sizeBytes) / item.sizeBytes) * 100);
    const canRetry = item.canRetry && (item.state === "failed" || item.state === "cancelled");
    return (
        <li
            data-testid="download-row"
            data-download-state={item.state}
            style={{
                listStyle: "none",
                padding: "12px 0",
                borderBottom: `1px solid ${colorBorderDividerDefault}`,
            }}
        >
            <SpaceBetween size="xxs">
                <Box variant="strong">
                    {item.fileName}{" "}
                    <Box variant="span" color="text-body-secondary">
                        ({item.assetLabel || item.assetId})
                    </Box>
                </Box>
                <StatusIndicator type={copy.indicator}>{copy.label}</StatusIndicator>
                <Box variant="small" color="text-body-secondary">
                    {item.message || copy.detail}
                </Box>
                {!item.resumable && !terminal && (
                    <Box
                        variant="small"
                        color="text-status-warning"
                        data-testid="download-no-resume"
                    >
                        {NOT_RESUMABLE_COPY}
                    </Box>
                )}
                {!terminal && (
                    <ProgressBar
                        value={percent}
                        label="Saved"
                        description={`${formatBytes(item.bytesDone)} of ${formatBytes(
                            item.sizeBytes
                        )}`}
                        variant="standalone"
                    />
                )}
                <SpaceBetween direction="horizontal" size="xs">
                    {canRetry && (
                        <Button variant="link" onClick={() => queue.retry(item.id)}>
                            Retry
                        </Button>
                    )}
                    {!terminal && (
                        <Button variant="link" onClick={() => queue.cancel(item.id)}>
                            Cancel
                        </Button>
                    )}
                    {terminal && (
                        <Button variant="link" onClick={() => queue.dismiss(item.id)}>
                            Dismiss
                        </Button>
                    )}
                </SpaceBetween>
            </SpaceBetween>
        </li>
    );
}
