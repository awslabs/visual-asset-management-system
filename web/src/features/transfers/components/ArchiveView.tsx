/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Synonyms from "../../../synonyms";
import { STATUS_LABELS, ZIP_DISABLED_MESSAGE } from "../../../components/zipDownloads/zipDownloads";
import { useZipDownloads } from "../../../components/zipDownloads/useZipDownloads";
import { BusyButton } from "../../orchestration/components/BusyControls";
import Dialog from "../../orchestration/components/Dialog";
import LoadMoreButton from "../../orchestration/components/LoadMoreButton";
import RefreshButton from "../../orchestration/components/RefreshButton";
import SearchInput from "../../orchestration/components/SearchInput";
import ArchiveRow, { ARCHIVE_WIDE_COLUMNS } from "./ArchiveRow";
import EmptyState from "./EmptyState";
import NoticeBanner from "./NoticeBanner";

const RETRY =
    "rounded border border-border-input px-3 py-1 text-sm text-text-primary hover:bg-surface-hover focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500";

const HEADERS = [
    "Requested",
    Synonyms.Asset,
    "Archive",
    "Selection",
    "Format",
    "Size",
    "Status",
    "Expires",
];

/**
 * The Archive segment of the Transfers page: the caller's zip download jobs in the Transfers list style
 * (Tailwind lane). The data, polling, route decisions and actions come from `useZipDownloads`, the
 * same hook the Cloudscape Processed Download Queue table uses, so both views follow one set of rules. The
 * whose-jobs toggle belongs to an asset's own tab and is not offered here.
 */
const ArchiveView: React.FC<{ isActive?: boolean }> = ({ isActive = true }) => {
    const zip = useZipDownloads({ isActive });
    const {
        permissionsLoading,
        permissionsFailed,
        retryPermissions,
        canList,
        shownJobs,
        jobs,
        filtering,
        filterText,
        setFilterText,
        nextToken,
        loading,
        loadingMore,
        loaded,
        loadError,
        pollFailures,
        pollError,
        disabled,
        notice,
        setNotice,
        busyId,
        load,
        loadMore,
        download,
        rowActions,
        confirm,
        setConfirm,
        confirming,
        confirmJob,
        finishedWhileOpen,
        runConfirm,
    } = zip;

    if (!permissionsLoading && permissionsFailed) {
        return (
            <NoticeBanner tone="error" title="Your permissions could not be checked" announce>
                <p className="m-0">
                    The check for what your role may do did not complete, so the Processed Download
                    Queue is not shown.
                </p>
                <button
                    type="button"
                    className={`${RETRY} mt-2`}
                    onClick={() => retryPermissions()}
                >
                    Retry
                </button>
            </NoticeBanner>
        );
    }
    if (!permissionsLoading && !canList) {
        return (
            <NoticeBanner tone="info" title="The Processed Download Queue is not available">
                Your role does not allow listing download jobs.
            </NoticeBanner>
        );
    }
    if (disabled) {
        return (
            <NoticeBanner tone="info" title="The Processed Download Queue is not available">
                {`${ZIP_DISABLED_MESSAGE}.`}
            </NoticeBanner>
        );
    }

    const waiting = loading || permissionsLoading || (!loaded && !loadError && isActive);

    let body: React.ReactNode;
    if (waiting && jobs.length === 0) {
        body = <EmptyState kind="loading" title="Loading download jobs" />;
    } else if (shownJobs.length === 0 && filtering && jobs.length > 0) {
        body = (
            <EmptyState
                kind="empty"
                title="No matching download jobs"
                action={
                    <button type="button" className={RETRY} onClick={() => setFilterText("")}>
                        Clear search
                    </button>
                }
            >
                {`No loaded job matches "${filterText.trim()}".`}
            </EmptyState>
        );
    } else if (shownJobs.length === 0 && nextToken) {
        body = (
            <EmptyState kind="empty" title="No download jobs on the pages loaded so far">
                Choose Load more to keep looking.
            </EmptyState>
        );
    } else if (shownJobs.length === 0) {
        body = loadError ? null : (
            <EmptyState kind="empty" title="No download jobs">
                Select files or folders in the File Manager and choose Export, then Download as Zip.
            </EmptyState>
        );
    } else {
        body = (
            <>
                <div
                    aria-hidden="true"
                    data-testid="archive-columns"
                    className={`hidden px-4 py-2 border-b border-border-default orch-outline text-xs font-bold uppercase tracking-wide text-text-secondary ${ARCHIVE_WIDE_COLUMNS}`}
                >
                    {HEADERS.map((header) => (
                        <span key={header}>{header}</span>
                    ))}
                    <span className="justify-self-end">Actions</span>
                </div>
                <ul className="m-0 p-0" aria-label="Download jobs">
                    {shownJobs.map((job) => (
                        <ArchiveRow
                            key={job.requestId}
                            job={job}
                            actions={rowActions(job)}
                            busy={busyId === job.requestId}
                            onDownload={() => download(job)}
                            onRemove={(kind) => setConfirm({ job, kind })}
                        />
                    ))}
                </ul>
            </>
        );
    }

    const description =
        `Archive jobs you requested across all ${Synonyms.assets}.` +
        (nextToken ? " The search covers the jobs loaded so far; Load more adds older jobs." : "");

    return (
        <div className="flex flex-col gap-3" data-testid="archive-view">
            <div className="flex flex-wrap items-center gap-2">
                <SearchInput
                    value={filterText}
                    onChange={(event) => setFilterText(event.target.value)}
                    ariaLabel="Search download jobs"
                    placeholder={`Find by ${Synonyms.asset} ID, request ID or archive name`}
                    className="w-72 max-w-full shrink-0"
                />
                <RefreshButton
                    onClick={() => load(false)}
                    busy={loading}
                    ariaLabel="Refresh download queue"
                />
                <p className="m-0 text-xs text-text-secondary" aria-live="polite">
                    {loaded
                        ? filtering
                            ? `${shownJobs.length} of ${jobs.length}${nextToken ? "+" : ""} jobs`
                            : `${jobs.length}${nextToken ? "+" : ""} ${
                                  jobs.length === 1 ? "job" : "jobs"
                              }`
                        : ""}
                </p>
            </div>
            <p className="m-0 text-xs text-text-secondary">{description}</p>
            {notice && (
                <NoticeBanner
                    tone={notice.type === "error" ? "error" : notice.type}
                    announce
                    onDismiss={() => setNotice(null)}
                    dismissLabel="Dismiss message"
                >
                    {notice.text}
                </NoticeBanner>
            )}
            {pollFailures >= 2 && !loadError && (
                <NoticeBanner
                    tone="warning"
                    title="Could not refresh the Processed Download Queue"
                    announce
                >
                    <p className="m-0">
                        {`${
                            pollError ? `${pollError.replace(/\.$/, "")}. ` : ""
                        }The list shows the last answer and keeps trying.`}
                    </p>
                    <button type="button" className={`${RETRY} mt-2`} onClick={() => load(true)}>
                        Retry
                    </button>
                </NoticeBanner>
            )}
            {loadError && (
                <NoticeBanner
                    tone="error"
                    title="The Processed Download Queue could not be loaded"
                    announce
                >
                    <p className="m-0">{loadError}</p>
                    <button type="button" className={`${RETRY} mt-2`} onClick={() => load(false)}>
                        Retry
                    </button>
                </NoticeBanner>
            )}
            {body && (
                <div className="orch-outline overflow-hidden rounded-lg border border-border-default bg-surface-container">
                    {body}
                </div>
            )}
            {nextToken && (
                <div className="flex justify-center">
                    <LoadMoreButton
                        onClick={loadMore}
                        busy={loadingMore}
                        className={RETRY}
                        data-testid="archive-load-more"
                    />
                </div>
            )}
            <Dialog
                open={!!confirm}
                onOpenChange={(open) => {
                    if (!open && !confirming) setConfirm(null);
                }}
                title={confirm?.kind === "cancel" ? "Cancel archive job" : "Delete archive job"}
                busy={confirming}
                footer={
                    <>
                        <BusyButton
                            busy={confirming}
                            onClick={() => setConfirm(null)}
                            className="px-4 py-2 bg-gray-200 text-gray-800 rounded hover:bg-gray-300 dark:bg-gray-700 dark:text-gray-200 dark:hover:bg-gray-600"
                        >
                            {finishedWhileOpen
                                ? "Close"
                                : confirm?.kind === "cancel"
                                ? "Keep it"
                                : "Keep"}
                        </BusyButton>
                        <BusyButton
                            busy={confirming}
                            busyLabel={confirm?.kind === "cancel" ? "Cancelling..." : "Deleting..."}
                            disabled={finishedWhileOpen}
                            onClick={runConfirm}
                            className="px-4 py-2 bg-red-600 text-white rounded hover:bg-red-700 disabled:opacity-50 dark:bg-red-700 dark:hover:bg-red-600"
                        >
                            {confirm?.kind === "cancel" ? "Cancel download" : "Delete"}
                        </BusyButton>
                    </>
                }
            >
                {confirm?.kind === "cancel" ? (
                    <div className="flex flex-col gap-3">
                        {!finishedWhileOpen && (
                            <p className="m-0">{`Stop preparing ${confirm.job.archiveFileName}? The partial archive is discarded.`}</p>
                        )}
                        <div role="status" aria-live="polite">
                            {finishedWhileOpen && confirmJob && (
                                <NoticeBanner tone="info" title="This archive job has finished">
                                    {`${confirmJob.archiveFileName} finished (${
                                        STATUS_LABELS[confirmJob.status] ?? confirmJob.status
                                    }) before it was cancelled. Nothing was cancelled or deleted.`}
                                </NoticeBanner>
                            )}
                        </div>
                    </div>
                ) : confirm ? (
                    <p className="m-0">{`Delete ${confirm.job.archiveFileName}? The archive is removed and cannot be recovered.`}</p>
                ) : null}
            </Dialog>
        </div>
    );
};

export default ArchiveView;
