/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useRef, useState } from "react";
import ReloadResumeBanner from "../features/transfers/components/ReloadResumeBanner";
import LiveRegion from "@cloudscape-design/components/live-region";
import {
    DOWNLOAD_QUEUE_PAGE_TITLE,
    isZipDownloadsEnabled,
    ZIP_ROUTES,
} from "../components/zipDownloads/zipDownloads";
import { TRANSFERS_VIEW_PARAM, TRANSFERS_VIEW_PROCESSED } from "../common/constants/transfers";
import { useAllowedRoutes } from "../features/orchestration/permissions/useAllowedRoutes";
import { EmptyState, NoticeBanner } from "../features/transfers";
import ArchiveView from "../features/transfers/components/ArchiveView";
import SegmentTabs from "../features/transfers/components/SegmentTabs";
import DownloadsList from "../features/transfers/components/DownloadsList";
import UploadsList from "../features/transfers/components/UploadsList";
import { usePageTitle } from "../hooks/usePageTitle";
import {
    DOWNLOAD_TERMINAL_STATES,
    useDownloadSnapshot,
    type DownloadState,
} from "../transfers/downloads";
import { StorageBlockedNotice } from "../transfers/StorageNotice";
import { STATE_COPY, TRANSFERS_PAGE_COPY, TRANSFERS_PAGE_TITLE } from "../transfers/copy";
import {
    initTransfers,
    refreshRemoteSessions,
    uploadSessionsEnabled,
    useTransferSnapshot,
    useTransfersLoadState,
} from "../transfers";

type SegmentId = "uploads" | "downloads";

/** One sentence for assistive technology: how many uploads there are and how many wait for the user. */
export function uploadsSummary(
    items: { state: keyof typeof STATE_COPY }[],
    needsAttention: boolean
): string {
    if (items.length === 0) return "No uploads.";
    const active = items.filter(
        (item) => !["succeeded", "failed", "cancelled", "expired"].includes(item.state)
    ).length;
    const base = `${items.length} ${
        items.length === 1 ? "upload" : "uploads"
    }, ${active} in progress.`;
    return needsAttention ? `${base} Some need your attention.` : base;
}

/** The bordered frame that holds a list, in the style of the orchestration tables. */
const Frame: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <div className="orch-outline overflow-hidden rounded-lg border border-border-default bg-surface-container">
        {children}
    </div>
);

function UploadsSegment() {
    const snapshot = useTransferSnapshot();
    const loadState = useTransfersLoadState();
    useEffect(() => {
        void initTransfers()
            .then(() => refreshRemoteSessions())
            .catch(() => undefined);
    }, []);
    return (
        <div className="flex flex-col gap-3">
            {/* With no uploads the empty state is the visible message, so the summary is only announced. */}
            <LiveRegion hidden={snapshot.items.length === 0}>
                {uploadsSummary(snapshot.items, snapshot.needsAttention)}
            </LiveRegion>
            <StorageBlockedNotice className="" />
            {loadState === "ready" && <ReloadResumeBanner items={snapshot.items} />}
            {snapshot.needsAttention && (
                <NoticeBanner tone="warning" title="Some uploads need you" announce={false}>
                    Open the rows marked Needs files or Sign in required to continue them.
                </NoticeBanner>
            )}
            <Frame>
                {loadState === "loading" ? (
                    <EmptyState kind="loading" title="Loading uploads" />
                ) : loadState === "error" ? (
                    <EmptyState kind="error" title="Uploads could not be loaded">
                        Your uploads could not be read from this browser. Reload the page to try
                        again.
                    </EmptyState>
                ) : snapshot.items.length === 0 ? (
                    <div data-testid="transfers-uploads-empty">
                        <EmptyState kind="empty" title={TRANSFERS_PAGE_COPY.uploadsEmptyTitle}>
                            {TRANSFERS_PAGE_COPY.uploadsEmpty}
                        </EmptyState>
                    </div>
                ) : (
                    <UploadsList
                        items={snapshot.items}
                        variant="wide"
                        ariaLabel={TRANSFERS_PAGE_COPY.uploadsLabel}
                    />
                )}
            </Frame>
        </div>
    );
}

/** One sentence for assistive technology: how many downloads there are and how many are unfinished. */
export function downloadsSummary(items: { state: DownloadState }[]): string {
    if (items.length === 0) return "No downloads.";
    const active = items.filter((item) => !DOWNLOAD_TERMINAL_STATES.includes(item.state)).length;
    return `${items.length} ${
        items.length === 1 ? "download" : "downloads"
    }, ${active} in progress.`;
}

function DownloadsSegment() {
    const snapshot = useDownloadSnapshot();
    return (
        <div className="flex flex-col gap-3">
            <LiveRegion hidden={snapshot.items.length === 0}>
                {downloadsSummary(snapshot.items)}
            </LiveRegion>
            <Frame>
                {snapshot.items.length === 0 ? (
                    <div data-testid="transfers-downloads-empty">
                        <EmptyState kind="empty" title={TRANSFERS_PAGE_COPY.downloadsEmptyTitle}>
                            {TRANSFERS_PAGE_COPY.downloadsEmpty}
                        </EmptyState>
                    </div>
                ) : (
                    <DownloadsList
                        items={snapshot.items}
                        variant="wide"
                        ariaLabel={TRANSFERS_PAGE_COPY.downloadsLabel}
                    />
                )}
            </Frame>
            <p className="text-xs text-text-secondary">{TRANSFERS_PAGE_COPY.downloadsLimited}</p>
        </div>
    );
}

/** Whether the page's address asks for the Processed Download Queue (`#/transfers/?view=processed`). */
export function wantsProcessedQueue(hash: string): boolean {
    const query = hash.includes("?") ? hash.slice(hash.indexOf("?") + 1) : "";
    return new URLSearchParams(query).get(TRANSFERS_VIEW_PARAM) === TRANSFERS_VIEW_PROCESSED;
}

/** One titled part of the Downloads segment. */
const DownloadsPart: React.FC<{
    id: string;
    title: string;
    help: string;
    children: React.ReactNode;
}> = ({ id, title, help, children }) => (
    <section
        id={id}
        aria-labelledby={`${id}-title`}
        data-testid={id}
        className="flex flex-col gap-3 scroll-mt-4"
    >
        <div>
            <h2 id={`${id}-title`} className="m-0 text-lg font-bold text-text-primary">
                {title}
            </h2>
            <p className="m-0 mt-1 text-sm text-text-secondary">{help}</p>
        </div>
        {children}
    </section>
);

/**
 * The Downloads segment (owner 2026-12-31): the downloads this tab runs, then the Processed Download
 * Queue (the server-prepared downloads, zip archives today). The queue part is there only when the
 * caller passes `processed` (the deployment's switch and the API's route answer decide it).
 */
function DownloadsArea({
    processed,
    focusProcessed,
}: {
    processed: boolean;
    focusProcessed: boolean;
}) {
    const ref = useRef<HTMLDivElement>(null);
    useEffect(() => {
        if (!processed || !focusProcessed) return;
        ref.current?.scrollIntoView?.({ block: "start" });
    }, [processed, focusProcessed]);
    return (
        <div className="flex flex-col gap-6">
            <DownloadsPart
                id="transfers-active-downloads"
                title={TRANSFERS_PAGE_COPY.activeDownloadsTitle}
                help={TRANSFERS_PAGE_COPY.activeDownloadsHelp}
            >
                <DownloadsSegment />
            </DownloadsPart>
            {processed && (
                <div ref={ref}>
                    <DownloadsPart
                        id="transfers-processed-queue"
                        title={DOWNLOAD_QUEUE_PAGE_TITLE}
                        help={TRANSFERS_PAGE_COPY.processedHelp}
                    >
                        <ArchiveView />
                    </DownloadsPart>
                </div>
            )}
        </div>
    );
}

/**
 * Global "Transfers" page (#/transfers, #2931 of #1528), in the orchestration page style: Uploads (the
 * transfer queue) and Downloads (this tab's downloads and the Processed Download Queue of zip jobs).
 * The queue part exists only when the deployment has Download as Zip on and the API's route listing
 * allows the caller's job list; no role or ownership rule lives here. `?view=processed` opens it.
 */
const TransfersPage: React.FC = () => {
    usePageTitle(TRANSFERS_PAGE_TITLE);
    const enabled = uploadSessionsEnabled();
    const { loading, can } = useAllowedRoutes();
    const [focusProcessed] = useState(() => wantsProcessedQueue(window.location.hash));
    const [segment, setSegment] = useState<SegmentId>(focusProcessed ? "downloads" : "uploads");
    const processedVisible = isZipDownloadsEnabled() && !loading && can("GET", ZIP_ROUTES.global);

    const segments = [
        { id: "uploads", label: TRANSFERS_PAGE_COPY.uploadsLabel, content: <UploadsSegment /> },
        {
            id: "downloads",
            label: TRANSFERS_PAGE_COPY.downloadsLabel,
            content: <DownloadsArea processed={processedVisible} focusProcessed={focusProcessed} />,
        },
    ];

    return (
        <div
            data-testid="transfers-page"
            className="orchestration-root orchestration-page space-y-4 bg-surface"
        >
            <div>
                <h1 className="text-text-primary">{TRANSFERS_PAGE_TITLE}</h1>
                <p className="mt-1 text-sm text-text-secondary">
                    {TRANSFERS_PAGE_COPY.description}
                </p>
            </div>
            {enabled ? (
                <SegmentTabs
                    segments={segments}
                    value={segment}
                    onChange={(id) => setSegment(id as SegmentId)}
                    ariaLabel={TRANSFERS_PAGE_COPY.segmentsLabel}
                />
            ) : (
                <NoticeBanner tone="info" title={TRANSFERS_PAGE_COPY.disabledTitle}>
                    {TRANSFERS_PAGE_COPY.disabled}
                </NoticeBanner>
            )}
        </div>
    );
};

export default TransfersPage;
