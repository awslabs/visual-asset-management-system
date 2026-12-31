/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import ProgressBar from "@cloudscape-design/components/progress-bar";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { useWebRouteAllowed } from "../../hooks/useWebRouteAllowed";
import { TRANSFERS_PAGE_TITLE } from "../../transfers/copy";
import { useTransferSnapshot } from "../../transfers";
import { itemBytes } from "../../transfers/store";
import type { TransferItem } from "../../transfers/types";

type Indicator = "loading" | "success" | "error" | "warning" | "info" | "stopped";

/** What the step says for the queue's state of this upload. It never says Completed before the queue does. */
function describe(item: TransferItem | undefined): { type: Indicator; text: string } {
    switch (item?.state) {
        case "succeeded":
            return { type: "success", text: "Completed" };
        case "failed":
            return { type: "error", text: "Needs attention in Transfers" };
        case "expired":
            return { type: "warning", text: "Expired: start it again from Transfers" };
        case "cancelled":
            return { type: "stopped", text: "Cancelled" };
        case "paused":
            return { type: "stopped", text: "Paused: resume it from Transfers" };
        case "needsFiles":
        case "signInRequired":
            return { type: "warning", text: "Waiting for you in Transfers" };
        case "offline":
            return { type: "warning", text: "Offline: continues when the connection returns" };
        case undefined:
            return { type: "info", text: "Handed to the Transfers queue" };
        default:
            return { type: "loading", text: "Handed to the Transfers queue" };
    }
}

/**
 * The upload step of the Create Asset and Add Files pages once the files are in the transfer queue.
 * It replaces the Upload Initialization, File Upload and Upload Completion rows, whose parts counts
 * and Completed marks belong to the page's own direct upload and read 0/0 and Completed while the
 * queue is still sending. The live numbers come from the queue's item for this upload.
 */
const QueuedTransferStep: React.FC<{
    transferId: string;
    fileCount: number;
    /** The page is still creating the asset or handing the files over: the queue has no item yet. */
    handingOver?: boolean;
}> = ({ transferId, fileCount, handingOver = false }) => {
    const snapshot = useTransferSnapshot();
    const item = handingOver ? undefined : snapshot.items.find((entry) => entry.id === transferId);
    // The page link shows only after the API's decision allows the /transfers web route.
    const pageAllowed = useWebRouteAllowed("/transfers");
    const { type, text } = handingOver
        ? { type: "loading" as Indicator, text: "Handing the files to the Transfers queue" }
        : describe(item);
    const total = item?.files.length ?? fileCount;
    const finished = item
        ? item.files.filter((file) => ["done", "uploaded", "skipped"].includes(file.state)).length
        : 0;
    const bytes = item ? itemBytes(item) : { total: 0, done: 0 };
    const percent =
        item?.state === "succeeded"
            ? 100
            : bytes.total > 0
            ? Math.floor((bytes.done / bytes.total) * 100)
            : 0;
    const running = !item || !["succeeded", "failed", "expired", "cancelled"].includes(item.state);
    return (
        <Box data-testid="queued-transfer-step">
            <SpaceBetween direction="vertical" size="xs">
                <Box variant="awsui-key-label">File Upload</Box>
                <StatusIndicator type={type}>{text}</StatusIndicator>
                <ProgressBar
                    value={percent}
                    status={
                        item?.state === "succeeded"
                            ? "success"
                            : item?.state === "failed"
                            ? "error"
                            : "in-progress"
                    }
                    label="Overall Upload Progress"
                    additionalInfo={`${finished} of ${total} ${
                        total === 1 ? "file" : "files"
                    } complete`}
                />
                {running && (
                    <Box variant="small" color="text-body-secondary">
                        You can leave this page. Follow the upload in Transfers in the top bar.
                    </Box>
                )}
                {pageAllowed && (
                    <Box variant="small">
                        <a href="#/transfers/" data-testid="queued-transfer-page-link">
                            Open {TRANSFERS_PAGE_TITLE} page
                        </a>
                    </Box>
                )}
            </SpaceBetween>
        </Box>
    );
};

export default QueuedTransferStep;
