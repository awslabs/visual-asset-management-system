/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { DOWNLOAD_STATES_NEEDING_USER } from "../../../common/constants/transfers";
import {
    DOWNLOAD_STATE_COPY,
    DOWNLOAD_TERMINAL_STATES,
    HANDOFF_COPY,
    NOT_RESUMABLE_COPY,
    getDownloadQueue,
    type DownloadItem,
} from "../../../transfers/downloads";
import { PROCESSED_DOWNLOAD_LABEL, assetDisplayName } from "../../../transfers/copy";
import type { ContextMenuItem } from "../../orchestration/components/ContextMenu";
import { formatBytes, percentOf } from "../format";
import type { TransferAction } from "./TransferActions";
import TransferRow from "./TransferRow";

/**
 * One download of the queue (#2938) as a row of the shared transfers list. A download has no Pause: it
 * can be retried when it failed or was cancelled (and this tab still holds a way to run it again),
 * cancelled while it runs, and dismissed when it has ended. An "Interrupted" download (the tab was
 * reloaded while it ran) can only be dismissed; the file is downloaded again from the file manager.
 */
const DownloadRow: React.FC<{ item: DownloadItem; variant?: "compact" | "wide" }> = ({
    item,
    variant = "compact",
}) => {
    const queue = getDownloadQueue();
    const copy = DOWNLOAD_STATE_COPY[item.state];
    const terminal = DOWNLOAD_TERMINAL_STATES.includes(item.state);
    const percent = percentOf(
        Math.min(item.bytesDone, item.sizeBytes),
        item.sizeBytes,
        item.state === "succeeded"
    );
    const canRetry =
        item.canRetry &&
        (item.state === "failed" || item.state === "cancelled" || item.state === "handedOff");
    const target = assetDisplayName(item);

    const actions: TransferAction[] = [];
    const menu: ContextMenuItem[] = [];
    if (canRetry) {
        actions.push({
            key: "retry",
            label: "Retry",
            icon: "resume",
            tone: "primary",
            onClick: () => queue.retry(item.id),
        });
    }
    if (terminal) {
        actions.push({
            key: "dismiss",
            label: "Dismiss",
            icon: "dismiss",
            onClick: () => queue.dismiss(item.id),
        });
    } else {
        menu.push({ label: "Cancel", danger: true, onSelect: () => queue.cancel(item.id) });
    }

    return (
        <TransferRow
            testId="download-row"
            stateAttribute="data-download-state"
            state={item.state}
            stateLabel={copy.label}
            stateDetail={item.message || copy.detail}
            detailShown={
                DOWNLOAD_STATES_NEEDING_USER.includes(item.state) ||
                (item.state === "handedOff" && !!item.message)
            }
            title={item.fileName}
            caption={`${
                terminal
                    ? formatBytes(item.sizeBytes)
                    : `${formatBytes(item.bytesDone)} of ${formatBytes(item.sizeBytes)}`
            } · ${item.kind === "processed" ? `${PROCESSED_DOWNLOAD_LABEL} · ` : ""}${target}`}
            progress={
                terminal
                    ? undefined
                    : {
                          percent,
                          tone: "active",
                          label: `Saved: ${item.fileName}`,
                          valueText: `${percent} percent, ${formatBytes(
                              item.bytesDone
                          )} of ${formatBytes(item.sizeBytes)}`,
                      }
            }
            actions={actions}
            menu={menu}
            menuName={item.fileName}
            variant={variant}
        >
            {item.handoff ? (
                <p className="text-xs text-vams-warning" data-testid="download-handoff">
                    {HANDOFF_COPY}
                </p>
            ) : !item.resumable && !terminal ? (
                <p className="text-xs text-vams-warning" data-testid="download-no-resume">
                    {NOT_RESUMABLE_COPY}
                </p>
            ) : null}
        </TransferRow>
    );
};

export default DownloadRow;
