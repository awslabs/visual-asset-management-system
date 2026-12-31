/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useMemo, useRef } from "react";
import ReloadResumeBanner from "../features/transfers/components/ReloadResumeBanner";
import LiveRegion from "@cloudscape-design/components/live-region";
import { EmptyState, ProgressBar, formatBytes, formatEta, formatRate } from "../features/transfers";
import {
    useAggregateProgress,
    useDownloadToasts,
    useTransferToasts,
} from "../features/transfers/hooks";
import DownloadsList from "../features/transfers/components/DownloadsList";
import UploadsList from "../features/transfers/components/UploadsList";
import { useWebRouteAllowed } from "../hooks/useWebRouteAllowed";
import { StorageBlockedNotice } from "./StorageNotice";
import { PANEL_COPY, STATE_COPY, TRANSFERS_PAGE_TITLE, assetDisplayName, detailFor } from "./copy";
import { DOWNLOAD_STATE_COPY, useDownloadSnapshot, type DownloadSnapshot } from "./downloads";
import { TERMINAL_STATES, TransferItem, TransferSnapshot } from "./types";
import { TRANSFER_PANEL_MAX_ROWS } from "../common/constants/transfers";
import { refreshRemoteSessions, useTransferSnapshot, useTransfersLoadState } from "./index";

/**
 * A link to the Transfers page, shown only after the API's web-route decision allows `/transfers`.
 * The panel itself does not depend on that route: a role without it keeps the panel and no link.
 */
function OpenTransfersPageLink({
    onFollow,
    shown,
    total,
}: {
    onFollow: () => void;
    shown: number;
    total: number;
}) {
    const allowed = useWebRouteAllowed("/transfers");
    const capped = shown < total;
    if (!allowed && !capped) return null;
    return (
        <div
            className="border-t border-border-default px-4 py-2 orch-outline"
            data-testid="transfer-panel-footer"
        >
            {allowed ? (
                <a
                    href="#/transfers/"
                    onClick={onFollow}
                    className="text-xs font-semibold text-blue-700 underline rounded focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 dark:text-blue-300"
                >
                    {capped ? PANEL_COPY.showAll(total) : `Open ${TRANSFERS_PAGE_TITLE} page`}
                </a>
            ) : (
                <p className="m-0 text-xs text-text-secondary">
                    {PANEL_COPY.shownOf(shown, total)}
                </p>
            )}
        </div>
    );
}

/**
 * The rows the panel lists (owner UAT 2026-12-31): every upload still running, in queue order, then the
 * finished ones, most recent first, up to `max` rows in all. The snapshot itself, and so the top-bar
 * button's percent and badge, still count every upload.
 */
export function panelItems(
    items: TransferItem[],
    max: number = TRANSFER_PANEL_MAX_ROWS
): TransferItem[] {
    const running = items.filter((item) => !TERMINAL_STATES.includes(item.state));
    const finished = items
        .filter((item) => TERMINAL_STATES.includes(item.state))
        .sort((a, b) => b.createdAt - a.createdAt);
    return [...running, ...finished].slice(0, max);
}

/** The combined percent of unfinished uploads and downloads, weighed by bytes. */
export function combinedPercent(snapshot: TransferSnapshot, downloads?: DownloadSnapshot): number {
    if (!downloads || downloads.activeCount === 0) return snapshot.aggregatePercent;
    if (snapshot.activeCount === 0) return downloads.aggregatePercent;
    const total = (snapshot.openBytesTotal ?? 0) + downloads.openBytesTotal;
    const done = (snapshot.openBytesDone ?? 0) + downloads.openBytesDone;
    return total === 0 ? 0 : Math.floor((done / total) * 100);
}

/**
 * The Cloudscape TopNavigation utility that opens the panel. It is always there while upload sessions are on
 * (owner 2026-12-31): the panel, empty or not, is the way to the Transfers page, which has no profile-menu
 * entry.
 * `downloads` adds the browser downloads the queue tracks (#2938) to the count and the percent.
 */
export function transferUtility(
    snapshot: TransferSnapshot,
    open: boolean,
    onToggle: () => void,
    downloads?: DownloadSnapshot
) {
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

/**
 * The floating transfer list under the top bar (Tailwind + Radix lane; design scales in
 * web/e2e/support/lookAndFeel.ts). It overlays
 * the page instead of pushing it, so it cannot collide with the toasts, and it fits a 390 px screen.
 * Escape closes it. A transfer that ends raises a toast through the app's toast layer.
 */
export function TransferPanel({ open, onClose }: { open: boolean; onClose: () => void }) {
    const snapshot = useTransferSnapshot();
    const loadState = useTransfersLoadState();
    const downloads = useDownloadSnapshot();
    const aggregate = useAggregateProgress(snapshot, downloads);
    useTransferToasts(snapshot);
    useDownloadToasts(downloads);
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
            // Escape inside a row's open menu closes the menu only, not the panel.
            if ((event.target as Element | null)?.closest?.('[role="menu"]')) return;
            if (event.key === "Escape") onClose();
        };
        document.addEventListener("keydown", onKey);
        ref.current?.focus();
        void refreshRemoteSessions();
        return () => document.removeEventListener("keydown", onKey);
    }, [open, onClose]);

    // A short sentence for assistive technology when the set of states changes, not on every byte.
    const shown = useMemo(() => panelItems(snapshot.items), [snapshot.items]);
    const summary = shown
        .map(
            (item) =>
                `${assetDisplayName(item)}: ${STATE_COPY[item.state].label}. ${detailFor(item)}`
        )
        .concat(
            downloads.items.map(
                (item) => `${item.fileName}: ${DOWNLOAD_STATE_COPY[item.state].label}.`
            )
        )
        .join(" ");
    const announce = summary !== lastAnnounced.current ? summary : lastAnnounced.current;
    lastAnnounced.current = summary;

    const activeCount = snapshot.activeCount + downloads.activeCount;
    const busy = activeCount > 0;
    const rateLine = [
        `${aggregate.percent}%`,
        `${formatBytes(aggregate.done)} of ${formatBytes(aggregate.total)}`,
        aggregate.offline ? PANEL_COPY.offlineRate : null,
        !aggregate.offline && aggregate.speed ? formatRate(aggregate.speed) : null,
        !aggregate.offline && aggregate.etaSeconds !== null
            ? `${formatEta(aggregate.etaSeconds)} left`
            : null,
    ]
        .filter(Boolean)
        .join(" · ");

    return (
        <>
            {/* hidden: the text is announced to screen readers and never drawn on the page. */}
            <LiveRegion hidden>{announce}</LiveRegion>
            {open && (
                <div
                    ref={ref}
                    role="region"
                    aria-label={PANEL_COPY.title}
                    tabIndex={-1}
                    data-testid="transfer-panel"
                    className="orchestration-root orch-outline fixed top-[56px] left-2 right-2 z-[2000] flex max-h-[calc(100vh-72px)] flex-col overflow-hidden box-border rounded-lg border border-solid border-border-input bg-surface-container text-text-primary shadow-2xl ring-1 ring-black/5 dark:ring-white/10 focus:outline-none sm:left-auto sm:w-[440px]"
                >
                    <div className="flex items-center justify-between gap-2 px-4 py-3 border-b border-border-default">
                        <h2 className="text-xl font-semibold text-text-heading">
                            {PANEL_COPY.title}
                            {busy && (
                                <span className="ml-2 text-sm font-normal text-text-secondary">
                                    {PANEL_COPY.inProgress(activeCount)}
                                </span>
                            )}
                        </h2>
                        <button
                            type="button"
                            aria-label={PANEL_COPY.close}
                            onClick={onClose}
                            className="rounded px-2 text-xl leading-7 text-text-secondary hover:text-text-primary focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
                        >
                            <span aria-hidden="true">×</span>
                        </button>
                    </div>
                    {busy && (
                        <div
                            data-testid="transfer-aggregate"
                            className="flex flex-col gap-1 px-4 py-2 border-b border-border-default"
                        >
                            <ProgressBar
                                value={aggregate.percent}
                                label={PANEL_COPY.aggregateLabel}
                                valueText={rateLine}
                            />
                            <p className="text-xs text-text-secondary">{rateLine}</p>
                        </div>
                    )}
                    <StorageBlockedNotice />
                    {loadState === "ready" && <ReloadResumeBanner items={snapshot.items} />}
                    <div className="min-h-0 flex-1 overflow-y-auto">
                        {loadState === "loading" ? (
                            <EmptyState kind="loading" title={PANEL_COPY.loadingTitle} />
                        ) : loadState === "error" ? (
                            <EmptyState
                                kind="error"
                                title={PANEL_COPY.errorTitle}
                                action={
                                    <button
                                        type="button"
                                        onClick={() => window.location.reload()}
                                        className="orch-outline inline-flex px-3 py-1 text-sm font-bold rounded-lg border border-border-input bg-surface text-text-primary hover:bg-surface-hover focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
                                    >
                                        {PANEL_COPY.retry}
                                    </button>
                                }
                            >
                                {PANEL_COPY.errorBody}
                            </EmptyState>
                        ) : snapshot.items.length === 0 && downloads.items.length === 0 ? (
                            <EmptyState kind="empty" title={PANEL_COPY.emptyTitle}>
                                {PANEL_COPY.emptyBody}
                            </EmptyState>
                        ) : (
                            <>
                                {snapshot.items.length > 0 && <UploadsList items={shown} />}
                                {downloads.items.length > 0 && (
                                    <DownloadsList
                                        items={downloads.items}
                                        separated={snapshot.items.length > 0}
                                    />
                                )}
                            </>
                        )}
                    </div>
                    <OpenTransfersPageLink
                        onFollow={onClose}
                        shown={shown.length}
                        total={snapshot.items.length}
                    />
                </div>
            )}
        </>
    );
}
