/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useRef, useState } from "react";
import {
    borderRadiusContainer,
    colorBackgroundContainerContent,
    colorBorderDividerDefault,
    colorTextBodyDefault,
    shadowContainerActive,
} from "@cloudscape-design/design-tokens";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Link from "@cloudscape-design/components/link";
import LiveRegion from "@cloudscape-design/components/live-region";
import ProgressBar from "@cloudscape-design/components/progress-bar";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { useWebRouteAllowed } from "../hooks/useWebRouteAllowed";
import { HANDLE_COPY, STATE_COPY, TRANSFERS_PAGE_TITLE, detailFor, displayPath } from "./copy";
import { sourcesForItem } from "./handover";
import { reopenFiles, type HandleRecord } from "./handleStore";
import { getHandleStore, getTransferEngine, useTransferSnapshot } from "./index";
import { DownloadRow } from "./DownloadRow";
import { DOWNLOAD_STATE_COPY, useDownloadSnapshot, type DownloadSnapshot } from "./downloads";
import { StorageBlockedNotice } from "./StorageNotice";
import { itemBytes } from "./store";
import { TERMINAL_STATES, TransferItem, TransferSnapshot } from "./types";

/** The combined percent of unfinished uploads and downloads, weighed by bytes. */
export function combinedPercent(snapshot: TransferSnapshot, downloads?: DownloadSnapshot): number {
    if (!downloads || downloads.activeCount === 0) return snapshot.aggregatePercent;
    if (snapshot.activeCount === 0) return downloads.aggregatePercent;
    const total = (snapshot.openBytesTotal ?? 0) + downloads.openBytesTotal;
    const done = (snapshot.openBytesDone ?? 0) + downloads.openBytesDone;
    return total === 0 ? 0 : Math.floor((done / total) * 100);
}

/**
 * The Cloudscape TopNavigation utility that opens the panel. Absent when there is nothing to show.
 * `downloads` adds the browser downloads the queue tracks (#2938) to the count and the percent.
 */
export function transferUtility(
    snapshot: TransferSnapshot,
    open: boolean,
    onToggle: () => void,
    downloads?: DownloadSnapshot
) {
    const itemCount = snapshot.items.length + (downloads?.items.length ?? 0);
    if (itemCount === 0) return null;
    const activeCount = snapshot.activeCount + (downloads?.activeCount ?? 0);
    const percent = combinedPercent(snapshot, downloads);
    const busy = activeCount > 0;
    const text = busy ? `Transfers ${percent}%` : "Transfers";
    return {
        type: "button" as const,
        iconName: "upload" as const,
        text,
        title: "Transfers",
        ariaLabel: busy
            ? `Transfers, ${activeCount} in progress, ${percent} percent done. ${
                  open ? "Close" : "Open"
              } the transfer list`
            : `Transfers. ${open ? "Close" : "Open"} the transfer list`,
        badge: snapshot.needsAttention,
        onClick: onToggle,
    };
}

function actionRow(item: TransferItem, pickFiles: () => void) {
    const engine = getTransferEngine();
    const terminal = TERMINAL_STATES.includes(item.state);
    const runningLike = [
        "preparing",
        "active",
        "retrying",
        "offline",
        "queued",
        "finalizing",
    ].includes(item.state);
    return (
        <SpaceBetween direction="horizontal" size="xs">
            {runningLike && item.state !== "finalizing" && (
                <Button variant="link" onClick={() => engine.pause(item.id)}>
                    Pause
                </Button>
            )}
            {["paused", "failed", "signInRequired"].includes(item.state) && (
                <Button
                    variant="link"
                    disabled={!item.canResume}
                    disabledReason={
                        item.canResume
                            ? undefined
                            : "The server does not allow resuming this upload."
                    }
                    onClick={() => void engine.resume(item.id)}
                >
                    Resume
                </Button>
            )}
            {item.state === "needsFiles" && (
                <Button variant="link" onClick={pickFiles}>
                    Choose files
                </Button>
            )}
            {item.state === "failed" && item.canResume && (
                <Button variant="link" onClick={() => void engine.finishWithoutFailed(item.id)}>
                    Finish without failed files
                </Button>
            )}
            {(!terminal || (item.state === "failed" && !!item.sessionId)) && (
                <Button
                    variant="link"
                    disabled={!!item.sessionId && !item.canAbort}
                    disabledReason={
                        item.sessionId && !item.canAbort
                            ? "The server does not allow cancelling this upload."
                            : undefined
                    }
                    onClick={() => void engine.cancel(item.id)}
                >
                    Cancel
                </Button>
            )}
            {terminal && (
                <Button variant="link" onClick={() => engine.dismiss(item.id)}>
                    Dismiss
                </Button>
            )}
        </SpaceBetween>
    );
}

export function TransferRow({ item }: { item: TransferItem }) {
    const input = useRef<HTMLInputElement>(null);
    const folderInput = useRef<HTMLInputElement>(null);
    const copy = STATE_COPY[item.state];
    const { total, done } = itemBytes(item);
    const percent =
        total === 0 ? (item.state === "succeeded" ? 100 : 0) : Math.floor((done / total) * 100);
    const failedFiles = item.files.filter((file) => file.state === "failed");

    // Chromium only: the folder or files this transfer was started from, reopened with the user's say-so (#2932).
    const [saved, setSaved] = useState<HandleRecord | undefined>();
    const [savedNote, setSavedNote] = useState("");
    useEffect(() => {
        if (item.state !== "needsFiles") {
            setSaved(undefined);
            return;
        }
        let live = true;
        void getHandleStore()
            .get(item.id)
            .then((record) => live && setSaved(record));
        return () => {
            live = false;
        };
    }, [item.id, item.state]);

    const continueWithSavedAccess = async () => {
        if (!saved) return;
        // requestPermission runs inside reopenFiles, from this click.
        const result = await reopenFiles(saved);
        if (result.kind === "ready") {
            setSavedNote("");
            getTransferEngine().reselect(item.id, result.sources);
        } else if (result.kind === "denied") {
            setSavedNote(HANDLE_COPY.denied);
        } else {
            // Nothing can be reopened any more: forget the handles and fall back to choosing the files.
            setSaved(undefined);
            setSavedNote(HANDLE_COPY.stale);
            void getHandleStore().remove(item.id);
        }
    };

    const choose = (event: React.ChangeEvent<HTMLInputElement>) => {
        const chosen = Array.from(event.target.files ?? []);
        event.target.value = "";
        getTransferEngine().reselect(item.id, sourcesForItem(item, chosen));
    };

    return (
        <li
            data-testid="transfer-row"
            data-transfer-state={item.state}
            style={{
                listStyle: "none",
                padding: "12px 0",
                borderBottom: `1px solid ${colorBorderDividerDefault}`,
            }}
        >
            <SpaceBetween size="xxs">
                <Box variant="strong">
                    {item.assetLabel || item.assetId}{" "}
                    <Box variant="span" color="text-body-secondary">
                        ({item.files.length} {item.files.length === 1 ? "file" : "files"})
                    </Box>
                </Box>
                <StatusIndicator type={copy.indicator}>{copy.label}</StatusIndicator>
                <Box variant="small" color="text-body-secondary">
                    {saved && item.state === "needsFiles" && !item.message
                        ? HANDLE_COPY.detail
                        : detailFor(item)}
                </Box>
                {!TERMINAL_STATES.includes(item.state) && (
                    <ProgressBar
                        value={percent}
                        label="Sent"
                        description={`${formatBytes(done)} of ${formatBytes(total)}`}
                        variant="standalone"
                    />
                )}
                {failedFiles.length > 0 && (
                    <Box variant="small" color="text-status-error">
                        {failedFiles.slice(0, 3).map((file) => (
                            <div key={file.relativeKey} data-testid="transfer-failed-file">
                                {displayPath(file.relativeKey)}: {file.error || "Failed"}{" "}
                                {file.changed && (
                                    <Button
                                        variant="inline-link"
                                        disabled={!item.canResume}
                                        disabledReason={
                                            item.canResume
                                                ? undefined
                                                : "The server does not allow a new upload for this asset."
                                        }
                                        ariaLabel={`Upload ${displayPath(file.relativeKey)} again`}
                                        onClick={() =>
                                            void getTransferEngine().uploadAgain(
                                                item.id,
                                                file.relativeKey
                                            )
                                        }
                                    >
                                        Upload again
                                    </Button>
                                )}
                            </div>
                        ))}
                        {failedFiles.length > 3 && <div>and {failedFiles.length - 3} more</div>}
                    </Box>
                )}
                {saved && item.state === "needsFiles" && (
                    <Button variant="primary" onClick={() => void continueWithSavedAccess()}>
                        {HANDLE_COPY.action}
                    </Button>
                )}
                <div aria-live="polite" data-testid="transfer-saved-note">
                    {savedNote && (
                        <Box variant="small" color="text-status-warning">
                            {savedNote}
                        </Box>
                    )}
                </div>
                {actionRow(item, () => input.current?.click())}
                <input
                    ref={input}
                    type="file"
                    multiple
                    hidden
                    onChange={choose}
                    aria-hidden="true"
                    tabIndex={-1}
                />
                <input
                    ref={folderInput}
                    type="file"
                    hidden
                    onChange={choose}
                    aria-hidden="true"
                    tabIndex={-1}
                    {...({ webkitdirectory: "" } as any)}
                />
                {item.state === "needsFiles" && (
                    <Button variant="link" onClick={() => folderInput.current?.click()}>
                        Choose a folder
                    </Button>
                )}
            </SpaceBetween>
        </li>
    );
}

/**
 * A link to the Transfers page, shown only after the API's web-route decision allows `/transfers`.
 * The panel itself does not depend on that route: a role without it keeps the panel and no link.
 */
function OpenTransfersPageLink({ onFollow }: { onFollow: () => void }) {
    const allowed = useWebRouteAllowed("/transfers");
    if (!allowed) return null;
    return (
        <Link href="#/transfers/" onFollow={onFollow}>
            Open {TRANSFERS_PAGE_TITLE} page
        </Link>
    );
}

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

/**
 * The floating transfer list under the top bar. It overlays the page instead of pushing it, so it
 * cannot collide with the Flashbar, and it fits a 390 px screen. Escape closes it.
 */
export function TransferPanel({ open, onClose }: { open: boolean; onClose: () => void }) {
    const snapshot = useTransferSnapshot();
    const downloads = useDownloadSnapshot();
    const lastAnnounced = useRef("");
    const ref = useRef<HTMLDivElement>(null);

    // Focus goes back to what opened the panel (the Transfers button) when it closes.
    const opener = useRef<HTMLElement | null>(null);
    const wasOpen = useRef(false);
    useEffect(() => {
        if (open && !wasOpen.current) {
            opener.current = document.activeElement as HTMLElement | null;
        } else if (!open && wasOpen.current) {
            const target =
                opener.current && document.contains(opener.current)
                    ? opener.current
                    : (document.querySelector(
                          'button[aria-label^="Transfers"]'
                      ) as HTMLElement | null);
            target?.focus();
            opener.current = null;
        }
        wasOpen.current = open;
    }, [open]);

    useEffect(() => {
        if (!open) return;
        const onKey = (event: KeyboardEvent) => {
            if (event.key === "Escape") onClose();
        };
        document.addEventListener("keydown", onKey);
        ref.current?.focus();
        return () => document.removeEventListener("keydown", onKey);
    }, [open, onClose]);

    // A short sentence for assistive technology when the set of states changes, not on every byte.
    const summary = [
        ...snapshot.items.map(
            (item) => `${item.assetLabel || item.assetId}: ${STATE_COPY[item.state].label}`
        ),
        ...downloads.items.map(
            (item) => `${item.fileName}: ${DOWNLOAD_STATE_COPY[item.state].label}`
        ),
    ].join(". ");
    const announce = summary !== lastAnnounced.current ? summary : lastAnnounced.current;
    lastAnnounced.current = summary;

    return (
        <>
            {/* hidden: the text is announced to screen readers and never drawn on the page. */}
            <LiveRegion hidden>{announce}</LiveRegion>
            {open && (
                <div
                    ref={ref}
                    role="region"
                    aria-label="Transfers"
                    tabIndex={-1}
                    data-testid="transfer-panel"
                    style={{
                        position: "fixed",
                        top: 56,
                        right: 8,
                        zIndex: 2000,
                        width: "min(420px, calc(100vw - 16px))",
                        maxHeight: "calc(100vh - 72px)",
                        overflowY: "auto",
                        boxSizing: "border-box",
                        padding: 16,
                        background: colorBackgroundContainerContent,
                        color: colorTextBodyDefault,
                        border: `1px solid ${colorBorderDividerDefault}`,
                        borderRadius: borderRadiusContainer,
                        boxShadow: shadowContainerActive,
                    }}
                >
                    <SpaceBetween size="s">
                        <SpaceBetween direction="horizontal" size="s">
                            <Box variant="h3">Transfers</Box>
                            <Button
                                variant="icon"
                                iconName="close"
                                ariaLabel="Close transfers"
                                onClick={onClose}
                            />
                        </SpaceBetween>
                        <OpenTransfersPageLink onFollow={onClose} />
                        <StorageBlockedNotice />
                        {snapshot.items.length === 0 && downloads.items.length === 0 ? (
                            <Box color="text-body-secondary">No transfers.</Box>
                        ) : (
                            <ul style={{ margin: 0, padding: 0 }}>
                                {snapshot.items.map((item) => (
                                    <TransferRow key={item.id} item={item} />
                                ))}
                                {downloads.items.map((item) => (
                                    <DownloadRow key={item.id} item={item} />
                                ))}
                            </ul>
                        )}
                    </SpaceBetween>
                </div>
            )}
        </>
    );
}
