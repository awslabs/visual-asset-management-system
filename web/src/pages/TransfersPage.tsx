/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Container from "@cloudscape-design/components/container";
import Grid from "@cloudscape-design/components/grid";
import LiveRegion from "@cloudscape-design/components/live-region";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Tabs from "@cloudscape-design/components/tabs";
import TextContent from "@cloudscape-design/components/text-content";
import ZipDownloadsTable from "../components/zipDownloads/ZipDownloadsTable";
import { isZipDownloadsEnabled, ZIP_ROUTES } from "../components/zipDownloads/zipDownloads";
import { useAllowedRoutes } from "../features/orchestration/permissions/useAllowedRoutes";
import { usePageTitle } from "../hooks/usePageTitle";
import { STATE_COPY, TRANSFERS_PAGE_COPY, TRANSFERS_PAGE_TITLE } from "../transfers/copy";
import { initTransfers, uploadSessionsEnabled, useTransferSnapshot } from "../transfers";
import { DownloadRow } from "../transfers/DownloadRow";
import {
    DOWNLOAD_TERMINAL_STATES,
    useDownloadSnapshot,
    type DownloadState,
} from "../transfers/downloads";
import { TransferRow } from "../transfers/TransferPanel";
import { StorageBlockedNotice } from "../transfers/StorageNotice";

type SegmentId = "uploads" | "downloads" | "archive";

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

function UploadsSegment() {
    const snapshot = useTransferSnapshot();
    useEffect(() => {
        void initTransfers().catch(() => undefined);
    }, []);
    return (
        <SpaceBetween size="s">
            <StorageBlockedNotice />
            {/* With no uploads the empty-state text is the visible message, so the summary is only announced. */}
            <LiveRegion hidden={snapshot.items.length === 0}>
                {uploadsSummary(snapshot.items, snapshot.needsAttention)}
            </LiveRegion>
            {snapshot.items.length === 0 ? (
                <Box color="text-body-secondary" data-testid="transfers-uploads-empty">
                    {TRANSFERS_PAGE_COPY.uploadsEmpty}
                </Box>
            ) : (
                <ul style={{ margin: 0, padding: 0 }} aria-label="Uploads">
                    {snapshot.items.map((item) => (
                        <TransferRow key={item.id} item={item} />
                    ))}
                </ul>
            )}
        </SpaceBetween>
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
        <SpaceBetween size="s">
            <LiveRegion hidden={snapshot.items.length === 0}>
                {downloadsSummary(snapshot.items)}
            </LiveRegion>
            {snapshot.items.length === 0 ? (
                <Box color="text-body-secondary" data-testid="transfers-downloads-empty">
                    {TRANSFERS_PAGE_COPY.downloadsEmpty}
                </Box>
            ) : (
                <ul style={{ margin: 0, padding: 0 }} aria-label="Downloads">
                    {snapshot.items.map((item) => (
                        <DownloadRow key={item.id} item={item} />
                    ))}
                </ul>
            )}
            <Box variant="small" color="text-body-secondary">
                {TRANSFERS_PAGE_COPY.downloadsLimited}
            </Box>
        </SpaceBetween>
    );
}

/**
 * Global "Transfers" page (#/transfers, #2931 of #1528): Uploads (the transfer queue), Downloads
 * and Archive (the zip download queue). The Archive segment exists only when the deployment has
 * Download as Zip on and the API's route listing allows the caller's job list; no role or ownership
 * rule lives here.
 */
const TransfersPage: React.FC = () => {
    usePageTitle(TRANSFERS_PAGE_TITLE);
    const enabled = uploadSessionsEnabled();
    const { loading, can } = useAllowedRoutes();
    const [segment, setSegment] = useState<SegmentId>("uploads");
    const archiveVisible = isZipDownloadsEnabled() && !loading && can("GET", ZIP_ROUTES.global);

    // The Archive segment can disappear (routes reloaded); never stay on a segment that is gone.
    useEffect(() => {
        if (segment === "archive" && !archiveVisible && !loading) setSegment("uploads");
    }, [segment, archiveVisible, loading]);

    const tabs = [
        {
            id: "uploads",
            label: "Uploads",
            content: <UploadsSegment />,
        },
        {
            id: "downloads",
            label: "Downloads",
            content: <DownloadsSegment />,
        },
        ...(archiveVisible
            ? [
                  {
                      id: "archive",
                      label: "Archive",
                      content: <ZipDownloadsTable headerVariant="h2" />,
                  },
              ]
            : []),
    ];

    return (
        <Box padding={{ top: "m", horizontal: "l" }}>
            <Grid gridDefinition={[{ colspan: 12 }]}>
                <div>
                    <TextContent>
                        <h1>{TRANSFERS_PAGE_TITLE}</h1>
                    </TextContent>
                </div>
            </Grid>
            <Grid gridDefinition={[{ colspan: 12 }]}>
                {enabled ? (
                    <Container>
                        <Tabs
                            ariaLabel="Transfer types"
                            activeTabId={segment}
                            onChange={({ detail }) => setSegment(detail.activeTabId as SegmentId)}
                            tabs={tabs}
                        />
                    </Container>
                ) : (
                    <Alert
                        type="info"
                        statusIconAriaLabel="Info"
                        header="Transfers are not available"
                    >
                        {TRANSFERS_PAGE_COPY.disabled}
                    </Alert>
                )}
            </Grid>
            <div style={{ paddingBottom: "20px" }} />
        </Box>
    );
};

export default TransfersPage;
