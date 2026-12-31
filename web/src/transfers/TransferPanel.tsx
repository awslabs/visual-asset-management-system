/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useRef } from "react";
import LiveRegion from "@cloudscape-design/components/live-region";
import {
    EmptyState,
    GroupHeader,
    ProgressBar,
    formatBytes,
    formatEta,
    formatRate,
} from "../features/transfers";
import { useAggregateProgress, useTransferToasts } from "../features/transfers/hooks";
import UploadRow from "../features/transfers/components/UploadRow";
import { PANEL_COPY, STATE_COPY, assetDisplayName, detailFor } from "./copy";
import { useTransferSnapshot, useTransfersLoadState } from "./index";
import { TransferItem, TransferSnapshot } from "./types";

/** Uploads to one target sit under one header when there is more than one. */
function groupByTarget(items: TransferItem[]): TransferItem[][] {
    const groups = new Map<string, TransferItem[]>();
    for (const item of items) {
        const key = `${item.databaseId}/${item.assetId}`;
        groups.set(key, [...(groups.get(key) ?? []), item]);
    }
    return Array.from(groups.values());
}

/** The Cloudscape TopNavigation utility that opens the panel. Absent when there is nothing to show. */
export function transferUtility(snapshot: TransferSnapshot, open: boolean, onToggle: () => void) {
    if (snapshot.items.length === 0) return null;
    const busy = snapshot.activeCount > 0;
    const text = busy ? `Transfers ${snapshot.aggregatePercent}%` : "Transfers";
    return {
        type: "button" as const,
        iconName: "upload" as const,
        text,
        title: "Transfers",
        ariaLabel: busy
            ? `Transfers, ${snapshot.activeCount} in progress, ${
                  snapshot.aggregatePercent
              } percent sent. ${open ? "Close" : "Open"} the transfer list`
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
    const aggregate = useAggregateProgress(snapshot);
    useTransferToasts(snapshot);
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
        return () => document.removeEventListener("keydown", onKey);
    }, [open, onClose]);

    // A short sentence for assistive technology when the set of states changes, not on every byte.
    const summary = snapshot.items
        .map(
            (item) =>
                `${assetDisplayName(item)}: ${STATE_COPY[item.state].label}. ${detailFor(item)}`
        )
        .join(" ");
    const announce = summary !== lastAnnounced.current ? summary : lastAnnounced.current;
    lastAnnounced.current = summary;

    const busy = snapshot.activeCount > 0;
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
                                    {PANEL_COPY.inProgress(snapshot.activeCount)}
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
                        ) : snapshot.items.length === 0 ? (
                            <EmptyState kind="empty" title={PANEL_COPY.emptyTitle}>
                                {PANEL_COPY.emptyBody}
                            </EmptyState>
                        ) : (
                            <ul className="m-0 p-0">
                                {groupByTarget(snapshot.items).map((group) =>
                                    group.length === 1 ? (
                                        <UploadRow key={group[0].id} item={group[0]} />
                                    ) : (
                                        <li key={group[0].id} className="list-none">
                                            <GroupHeader
                                                title={assetDisplayName(group[0])}
                                                count={PANEL_COPY.uploadCount(group.length)}
                                            />
                                            <ul className="m-0 p-0">
                                                {group.map((item) => (
                                                    <UploadRow key={item.id} item={item} grouped />
                                                ))}
                                            </ul>
                                        </li>
                                    )
                                )}
                            </ul>
                        )}
                    </div>
                </div>
            )}
        </>
    );
}
