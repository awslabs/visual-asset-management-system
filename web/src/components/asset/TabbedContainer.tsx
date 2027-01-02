/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { Suspense, useEffect, useState } from "react";
import { Container, Tabs } from "@cloudscape-design/components";
import ErrorBoundary from "../common/ErrorBoundary";
import { LoadingSpinner } from "../common/LoadingSpinner";
import Synonyms from "../../synonyms";
import {
    DOWNLOAD_QUEUE_TAB_LABEL,
    isZipDownloadsEnabled,
    ZIP_DOWNLOADS_TAB_ID,
} from "../zipDownloads/zipDownloads";
import { addonAssetTabs, AssetTabEntry } from "../../addons/addonAssetTabs";
import { customAssetTabs } from "../../custom/customAssetTabs";
import { JOBS_TAB_ID, JOBS_TAB_LABEL } from "../jobs/jobs";

// Lazy load the tab components
const FileManagerTab = React.lazy(() => import("./tabs/FileManagerTab"));
const AssetLinksTab = React.lazy(() => import("./tabs/AssetLinksTab"));
const AssetExecutionsTab = React.lazy(() => import("./tabs/AssetExecutionsTab"));
const CommentsTab = React.lazy(() => import("./tabs/CommentsTab"));
const VersionsTab = React.lazy(() => import("./tabs/VersionsTab"));
const ZipDownloadsTab = React.lazy(() => import("./tabs/ZipDownloadsTab"));
const ComplianceTab = React.lazy(() => import("./tabs/ComplianceTab"));
const JobsTab = React.lazy(() => import("./tabs/JobsTab"));

export { ZIP_DOWNLOADS_TAB_ID };

const DEFAULT_TAB_ID = "file-manager";
const BASE_TAB_IDS = [
    DEFAULT_TAB_ID,
    "relationships",
    "workflows",
    "comments",
    "versions",
    "compliance",
    JOBS_TAB_ID,
];

/**
 * The add-on then custom lane tabs whose `isVisible` resolved true for this asset. A pending,
 * rejected or false predicate leaves the tab out, and an entry whose id repeats a reserved id or an
 * earlier lane id is skipped, so a lane entry never replaces a core tab.
 */
const useVisibleLaneTabs = (
    databaseId: string,
    assetId: string,
    reservedIds: string[]
): AssetTabEntry[] => {
    const [visible, setVisible] = useState<AssetTabEntry[]>([]);
    const reservedKey = reservedIds.join("|");
    useEffect(() => {
        let cancelled = false;
        // Keep the same (empty) array when nothing was visible, so an empty lane adds no render.
        setVisible((previous) => (previous.length ? [] : previous));
        const taken = new Set(reservedIds);
        const entries: AssetTabEntry[] = [];
        for (const entry of [...addonAssetTabs, ...customAssetTabs]) {
            if (taken.has(entry.id)) {
                console.error(
                    `Asset tab "${entry.id}" repeats an existing tab id and is not shown`
                );
                continue;
            }
            taken.add(entry.id);
            entries.push(entry);
        }
        if (entries.length === 0) return;
        // A predicate that throws synchronously must reject, not escape allSettled and the effect.
        Promise.allSettled(
            entries.map((entry) =>
                Promise.resolve().then(() => entry.isVisible({ databaseId, assetId }))
            )
        ).then((results) => {
            if (cancelled) return;
            setVisible(
                entries.filter(
                    (_, index) =>
                        results[index].status === "fulfilled" &&
                        (results[index] as PromiseFulfilledResult<boolean>).value === true
                )
            );
        });
        return () => {
            cancelled = true;
        };
        // reservedKey stands for reservedIds, which is a new array on every render.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [databaseId, assetId, reservedKey]);
    return visible;
};

interface TabbedContainerProps {
    assetName: string;
    assetId: string;
    databaseId: string;
    filePathToNavigate?: string; // Optional file path to navigate to in File Manager
    assetVersionId?: string; // Optional version ID to filter files and metadata
    /** Bubbled-up notification when the user changes the file/folder selection. */
    onSelectedPathChange?: (path: string | null) => void;
    /**
     * Tab named by the page's `?tab=` query parameter. A change selects that tab without
     * remounting the page; an unknown id (or a tab the deployment does not show) is ignored.
     */
    requestedTabId?: string | null;
    /** Called when the user picks a tab, so the page can keep `?tab=` in step. */
    onTabChange?: (tabId: string) => void;
    /**
     * Called with the tab that is actually showing, on mount and whenever it changes (a pick, a
     * `?tab=` deep link, or a lane tab that resolves or disappears). The page uses it to show
     * content that belongs to the File Manager tab only.
     */
    onActiveTabChange?: (tabId: string) => void;
    /** Called after a version is created, reverted to, edited, archived or unarchived. */
    onVersionsChanged?: () => void;
    /** The `isDistributable` flag of the loaded asset record, passed on to the add-on tabs. */
    isDistributable?: boolean;
}

export const TabbedContainer: React.FC<TabbedContainerProps> = ({
    assetName,
    assetId,
    databaseId,
    filePathToNavigate,
    assetVersionId,
    onSelectedPathChange,
    requestedTabId,
    onTabChange,
    onActiveTabChange,
    onVersionsChanged,
    isDistributable,
}) => {
    // The feature switches are applied before the app renders, so one reading per mount is enough.
    const [zipDownloadsEnabled] = useState(() => isZipDownloadsEnabled());
    const laneTabs = useVisibleLaneTabs(
        databaseId,
        assetId,
        zipDownloadsEnabled ? [...BASE_TAB_IDS, ZIP_DOWNLOADS_TAB_ID] : BASE_TAB_IDS
    );
    const laneTabIds = laneTabs.map((entry) => entry.id).join("|");
    const isKnownTab = (id?: string | null): id is string =>
        !!id &&
        (BASE_TAB_IDS.includes(id) ||
            (zipDownloadsEnabled && id === ZIP_DOWNLOADS_TAB_ID) ||
            laneTabs.some((entry) => entry.id === id));
    // File Manager is active by default (a file path to navigate to opens there); `?tab=` picks
    // another tab, such as the Download Queue a newly created zip job links to.
    const [activeTabId, setActiveTabId] = useState(() =>
        isKnownTab(requestedTabId) ? requestedTabId : DEFAULT_TAB_ID
    );
    useEffect(() => {
        if (isKnownTab(requestedTabId)) setActiveTabId(requestedTabId);
        else if (!requestedTabId) setActiveTabId(DEFAULT_TAB_ID);
        // isKnownTab only reads the mount-time feature switch.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [requestedTabId]);
    // A `?tab=` naming a lane tab opens it once that tab's predicate resolves. An active lane tab
    // that is no longer visible (the asset changed) returns to the default tab.
    useEffect(() => {
        if (requestedTabId && laneTabs.some((entry) => entry.id === requestedTabId)) {
            setActiveTabId(requestedTabId);
        } else if (
            !BASE_TAB_IDS.includes(activeTabId) &&
            !(zipDownloadsEnabled && activeTabId === ZIP_DOWNLOADS_TAB_ID) &&
            !laneTabs.some((entry) => entry.id === activeTabId)
        ) {
            setActiveTabId(DEFAULT_TAB_ID);
        }
        // Runs when the visible lane tabs change; the requested id alone is the effect above.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [laneTabIds]);

    useEffect(() => {
        onActiveTabChange?.(activeTabId);
        // The callback is a notification; only a change of the active tab reports.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [activeTabId]);

    return (
        <ErrorBoundary componentName="Tabbed Container">
            <Container>
                <div style={{ marginBottom: "-20px" }}>
                    <Tabs
                        activeTabId={activeTabId}
                        onChange={({ detail }) => {
                            setActiveTabId(detail.activeTabId);
                            onTabChange?.(detail.activeTabId);
                        }}
                        tabs={[
                            {
                                id: "file-manager",
                                label: assetVersionId
                                    ? `File Manager (v${assetVersionId})`
                                    : "File Manager",
                                content: (
                                    <Suspense
                                        fallback={<LoadingSpinner text="Loading File Manager..." />}
                                    >
                                        <FileManagerTab
                                            assetName={assetName}
                                            filePathToNavigate={filePathToNavigate}
                                            assetVersionId={assetVersionId}
                                            onSelectedPathChange={onSelectedPathChange}
                                        />
                                    </Suspense>
                                ),
                            },
                            {
                                id: "relationships",
                                label: "Relationships",
                                content: (
                                    <Suspense
                                        fallback={
                                            <LoadingSpinner text="Loading Relationships..." />
                                        }
                                    >
                                        <AssetLinksTab
                                            mode="view"
                                            assetId={assetId}
                                            databaseId={databaseId}
                                            isActive={activeTabId === "relationships"}
                                        />
                                    </Suspense>
                                ),
                            },
                            {
                                id: "workflows",
                                label: "Executions",
                                content: (
                                    <Suspense
                                        fallback={<LoadingSpinner text="Loading Executions..." />}
                                    >
                                        <AssetExecutionsTab
                                            databaseId={databaseId}
                                            assetId={assetId}
                                            isActive={activeTabId === "workflows"}
                                        />
                                    </Suspense>
                                ),
                            },
                            {
                                id: "comments",
                                label: Synonyms.Comments,
                                content: (
                                    <Suspense
                                        fallback={
                                            <LoadingSpinner
                                                text={`Loading ${Synonyms.Comments}...`}
                                            />
                                        }
                                    >
                                        <CommentsTab
                                            databaseId={databaseId}
                                            assetId={assetId}
                                            isActive={activeTabId === "comments"}
                                        />
                                    </Suspense>
                                ),
                            },
                            {
                                id: "versions",
                                label: "Versions",
                                content: (
                                    <Suspense
                                        fallback={<LoadingSpinner text="Loading Versions..." />}
                                    >
                                        <VersionsTab
                                            databaseId={databaseId}
                                            assetId={assetId}
                                            isActive={activeTabId === "versions"}
                                            onVersionsChanged={onVersionsChanged}
                                        />
                                    </Suspense>
                                ),
                            },
                            {
                                id: "compliance",
                                label: "Compliance",
                                content: (
                                    <Suspense
                                        fallback={<LoadingSpinner text="Loading Compliance..." />}
                                    >
                                        <ComplianceTab
                                            databaseId={databaseId}
                                            assetId={assetId}
                                            isActive={activeTabId === "compliance"}
                                        />
                                    </Suspense>
                                ),
                            },
                            // Jobs (the core job framework): before the Download Queue, which stays the last tab; served in every deployment; the tab
                            // says when the role's route listing does not allow listing jobs
                            {
                                id: JOBS_TAB_ID,
                                label: JOBS_TAB_LABEL,
                                content: (
                                    <Suspense fallback={<LoadingSpinner text="Loading Jobs..." />}>
                                        <JobsTab
                                            databaseId={databaseId}
                                            assetId={assetId}
                                            isActive={activeTabId === JOBS_TAB_ID}
                                        />
                                    </Suspense>
                                ),
                            },
                            // Download as Zip: after Compliance; present only when the deployment has the feature
                            ...(zipDownloadsEnabled
                                ? [
                                      {
                                          id: ZIP_DOWNLOADS_TAB_ID,
                                          label: DOWNLOAD_QUEUE_TAB_LABEL,
                                          content: (
                                              <Suspense
                                                  fallback={
                                                      <LoadingSpinner text="Loading download queue..." />
                                                  }
                                              >
                                                  <ZipDownloadsTab
                                                      databaseId={databaseId}
                                                      assetId={assetId}
                                                      isActive={
                                                          activeTabId === ZIP_DOWNLOADS_TAB_ID
                                                      }
                                                  />
                                              </Suspense>
                                          ),
                                      },
                                  ]
                                : []),
                            // Add-on tabs, then the fork's: each in its own error boundary and Suspense
                            ...laneTabs.map((entry) => ({
                                id: entry.id,
                                // A tab label never breaks inside a word in the narrow, scrolling tab strip.
                                label: <span style={{ whiteSpace: "nowrap" }}>{entry.label}</span>,
                                content: (
                                    <ErrorBoundary componentName={entry.label}>
                                        <Suspense
                                            fallback={
                                                <LoadingSpinner
                                                    text={`Loading ${entry.label}...`}
                                                />
                                            }
                                        >
                                            <entry.Tab
                                                databaseId={databaseId}
                                                assetId={assetId}
                                                assetName={assetName}
                                                assetVersionId={assetVersionId}
                                                isActive={activeTabId === entry.id}
                                                isDistributable={isDistributable}
                                            />
                                        </Suspense>
                                    </ErrorBoundary>
                                ),
                            })),
                        ]}
                    />
                </div>
            </Container>
        </ErrorBoundary>
    );
};

export default TabbedContainer;
