/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import Header from "@cloudscape-design/components/header";
import Link from "@cloudscape-design/components/link";
import Modal from "@cloudscape-design/components/modal";
import ProgressBar from "@cloudscape-design/components/progress-bar";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Table, { TableProps } from "@cloudscape-design/components/table";
import SegmentedControl from "@cloudscape-design/components/segmented-control";
import TextFilter from "@cloudscape-design/components/text-filter";
import { useNavigate } from "react-router-dom";
import ListToolbar from "../list/ListToolbar";
import Synonyms from "../../synonyms";
import {
    describeSelection,
    expiresIn,
    formatBytes,
    formatTimestamp,
    progressPercent,
    STATUS_INDICATOR,
    STATUS_LABELS,
    ZIP_DISABLED_MESSAGE,
    ZipDownloadJob,
} from "./zipDownloads";
import { useZipDownloads } from "./useZipDownloads";

export interface ZipDownloadsTableProps {
    /** Scope the list to one asset; omitted, the table lists the caller's jobs across assets. */
    databaseId?: string;
    assetId?: string;
    /** False while the surface is hidden (an inactive tab): nothing loads or polls. */
    isActive?: boolean;
    /** Header variant of the table's own header (the global page carries the page's h1). */
    headerVariant?: "h1" | "h2";
    /** Bumped by the parent to force a reload (a job was just created). */
    refreshToken?: number;
}

/**
 * Column sizing (#1125 D28, D30). The status label and the action buttons never wrap, and no column
 * has a minimum width, so the table fits its container (no sideways scroll at 1280 px) on the asset
 * tab and on Processed Download Queue. The width comes from the text columns instead: identifiers and
 * names with no spaces (archive and asset names, request IDs, e-mail addresses) may break anywhere,
 * and the row actions are icon buttons (download, close for cancel, remove for delete) named by their
 * ariaLabel, the compact Cloudscape form that still carries a disabled reason.
 */
const BREAK_ANYWHERE: React.CSSProperties = { overflowWrap: "anywhere" };

/** Text that may break between any two characters rather than widen its column. */
const Breakable: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <span style={BREAK_ANYWHERE}>{children}</span>
);

const StatusCell: React.FC<{ job: ZipDownloadJob }> = ({ job }) => {
    const percent = job.status === "RUNNING" ? progressPercent(job) : null;
    return (
        <SpaceBetween size="xxs">
            <StatusIndicator type={STATUS_INDICATOR[job.status] ?? "info"} wrapText={false}>
                {STATUS_LABELS[job.status] ?? job.status}
            </StatusIndicator>
            {job.status === "RUNNING" && percent !== null && (
                <ProgressBar
                    value={percent}
                    ariaLabel={`Progress of ${job.archiveFileName}`}
                    additionalInfo={
                        job.progress?.filesTotal
                            ? `${job.progress?.filesDone ?? 0} of ${job.progress.filesTotal} files`
                            : undefined
                    }
                />
            )}
            {job.status === "FAILED" && job.errorMessage && (
                <Box variant="small" color="text-status-error">
                    {job.errorMessage}
                </Box>
            )}
            {job.status === "CANCELLED" && job.cancelledBy === "execution" && (
                <Box variant="small" color="text-body-secondary">
                    Cancelled from workflow executions
                </Box>
            )}
        </SpaceBetween>
    );
};

const SelectionCell: React.FC<{ job: ZipDownloadJob }> = ({ job }) => {
    const summary = describeSelection(job.selectionSummary, `Whole ${Synonyms.asset}`);
    const preview = job.selectionPreview ?? [];
    const pinned = job.assetVersionId ? ` (version ${job.assetVersionId})` : "";
    if (job.selectionSummary?.wholeAsset || preview.length === 0) {
        return <Breakable>{`${summary}${pinned}`}</Breakable>;
    }
    return (
        <ExpandableSection headerText={`${summary}${pinned}`} variant="footer">
            <ul style={{ margin: 0, paddingLeft: "20px" }}>
                {preview.map((entry) => (
                    <li key={`${entry.type}:${entry.relativePath}:${entry.versionId ?? ""}`}>
                        {entry.relativePath}
                    </li>
                ))}
            </ul>
        </ExpandableSection>
    );
};

export const ZipDownloadsTable: React.FC<ZipDownloadsTableProps> = ({
    databaseId,
    assetId,
    isActive = true,
    headerVariant = "h2",
    refreshToken = 0,
}) => {
    const navigate = useNavigate();
    // The data, polling, route decisions and actions are shared with the Transfers page's Archive view.
    const {
        assetScoped,
        permissionsLoading,
        permissionsFailed,
        retryPermissions,
        canList,
        canListAllUsers,
        scope,
        setScope,
        showAllUsers,
        jobs,
        shownJobs,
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
    } = useZipDownloads({ databaseId, assetId, isActive, refreshToken });

    const columns: TableProps.ColumnDefinition<ZipDownloadJob>[] = [
        {
            id: "createdAt",
            header: "Requested",
            cell: (job) => formatTimestamp(job.createdAt),
        },
        ...(assetScoped
            ? []
            : [
                  {
                      id: "asset",
                      header: Synonyms.Asset,
                      cell: (job: ZipDownloadJob) => (
                          <Link
                              href={`#/databases/${job.databaseId}/assets/${encodeURIComponent(
                                  job.assetId
                              )}`}
                              onFollow={(event) => {
                                  event.preventDefault();
                                  navigate(
                                      `/databases/${job.databaseId}/assets/${encodeURIComponent(
                                          job.assetId
                                      )}`
                                  );
                              }}
                          >
                              <Breakable>{job.assetName || job.assetId}</Breakable>
                          </Link>
                      ),
                  },
              ]),
        {
            id: "archive",
            header: "Archive",
            cell: (job) => (
                <SpaceBetween size="xxs">
                    <Breakable>{job.archiveFileName}</Breakable>
                    <Box variant="small" color="text-body-secondary">
                        <Breakable>{`Request ID: ${job.requestId}`}</Breakable>
                    </Box>
                </SpaceBetween>
            ),
        },
        ...(showAllUsers
            ? [
                  {
                      id: "requestedBy",
                      header: "Requested by",
                      cell: (job: ZipDownloadJob) => (
                          <Breakable>
                              {job.isOwn ? `${job.requestedBy || ""} (you)` : job.requestedBy || ""}
                          </Breakable>
                      ),
                  },
              ]
            : []),
        {
            id: "selection",
            header: "Selection",
            cell: (job) => <SelectionCell job={job} />,
        },
        {
            id: "format",
            header: "Format",
            // The compression goes on a second, smaller line, so the column stays narrow (#1125 D30).
            cell: (job) =>
                job.archiveFormat === "zip" && job.compression === "deflate" ? (
                    <SpaceBetween size="xxxs">
                        <span>zip</span>
                        <Box variant="small" color="text-body-secondary">
                            compressed
                        </Box>
                    </SpaceBetween>
                ) : (
                    job.archiveFormat
                ),
        },
        {
            id: "size",
            header: "Size",
            cell: (job) =>
                job.status === "SUCCEEDED"
                    ? formatBytes(job.archiveSizeBytes)
                    : formatBytes(job.progress?.bytesTotal || null),
        },
        {
            id: "status",
            header: "Status",
            cell: (job) => <StatusCell job={job} />,
        },
        {
            id: "expires",
            header: "Expires",
            cell: (job) => expiresIn(job.expiresAt),
        },
        {
            id: "actions",
            header: "Actions",
            cell: (job) => {
                // Every view follows the API's own decision for this row; see useZipDownloads.
                const row = rowActions(job);
                const shared = showAllUsers;
                return (
                    <SpaceBetween direction="horizontal" size="xxs">
                        {row.offerDownload && (
                            <Button
                                variant="icon"
                                iconName="download"
                                onClick={() => download(job)}
                                loading={busyId === job.requestId}
                                disabled={!shared && !!row.downloadDisabledReason}
                                disabledReason={row.downloadDisabledReason}
                                ariaLabel={`Download ${job.archiveFileName}`}
                            />
                        )}
                        {row.offerRemove && (
                            <Button
                                variant="icon"
                                iconName={row.terminal ? "remove" : "close"}
                                onClick={() =>
                                    setConfirm({ job, kind: row.terminal ? "delete" : "cancel" })
                                }
                                disabled={!shared && !!row.removeDisabledReason}
                                disabledReason={row.removeDisabledReason}
                                ariaLabel={`${row.terminal ? "Delete" : "Cancel"} ${
                                    job.archiveFileName
                                }`}
                            />
                        )}
                    </SpaceBetween>
                );
            },
        },
    ];

    // A failed check leaves the role's routes unknown: nothing is listed, so say so and offer the
    // check again rather than show the list as loading.
    if (!permissionsLoading && permissionsFailed) {
        return (
            <Alert
                type="error"
                statusIconAriaLabel="Error"
                header="Your permissions could not be checked"
                action={<Button onClick={() => retryPermissions()}>Retry</Button>}
            >
                The check for what your role may do did not complete, so the Processed Download
                Queue is not shown.
            </Alert>
        );
    }

    if (!permissionsLoading && !canList) {
        return (
            <Alert
                type="info"
                statusIconAriaLabel="Info"
                header="The Processed Download Queue is not available"
            >
                Your role does not allow listing download jobs.
            </Alert>
        );
    }

    if (disabled) {
        return (
            <Alert
                type="info"
                statusIconAriaLabel="Info"
                header="The Processed Download Queue is not available"
            >
                {ZIP_DISABLED_MESSAGE}.
            </Alert>
        );
    }

    const more = nextToken ? "+" : "";

    return (
        <SpaceBetween size="m">
            {notice && (
                <Alert
                    type={notice.type}
                    dismissible
                    onDismiss={() => setNotice(null)}
                    dismissAriaLabel="Dismiss message"
                    statusIconAriaLabel={notice.type}
                >
                    {notice.text}
                </Alert>
            )}
            {pollFailures >= 2 && !loadError && (
                <Alert
                    type="warning"
                    statusIconAriaLabel="Warning"
                    header="Could not refresh the Processed Download Queue"
                    action={<Button onClick={() => load(true)}>Retry</Button>}
                >
                    {`${
                        pollError ? `${pollError.replace(/\.$/, "")}. ` : ""
                    }The list shows the last answer and keeps trying.`}
                </Alert>
            )}
            {loadError && (
                <Alert
                    type="error"
                    statusIconAriaLabel="Error"
                    header="The Processed Download Queue could not be loaded"
                    action={<Button onClick={() => load(false)}>Retry</Button>}
                >
                    {loadError}
                </Alert>
            )}
            <Table
                trackBy="requestId"
                items={shownJobs}
                columnDefinitions={columns}
                loading={loading || permissionsLoading || (!loaded && !loadError && isActive)}
                loadingText="Loading download jobs"
                wrapLines
                variant={assetScoped ? "embedded" : "container"}
                // The list toolbar (web/CLAUDE.md "List Toolbar"): the search with the refresh beside
                // it on the left, and the whose-jobs toggle in the filters group on the right.
                filter={
                    <ListToolbar
                        search={
                            <TextFilter
                                filteringText={filterText}
                                filteringPlaceholder="Find by asset ID, request ID or archive name"
                                filteringAriaLabel="Search download jobs"
                                filteringClearAriaLabel="Clear search text"
                                onChange={({ detail }) => setFilterText(detail.filteringText)}
                                countText={
                                    filtering
                                        ? `${shownJobs.length} ${
                                              shownJobs.length === 1 ? "match" : "matches"
                                          }`
                                        : undefined
                                }
                            />
                        }
                        onRefresh={() => load(false)}
                        refreshing={loading}
                        refreshLabel="Refresh download queue"
                        filters={
                            canListAllUsers ? (
                                <SegmentedControl
                                    selectedId={scope}
                                    label="Whose download jobs to show"
                                    onChange={({ detail }) =>
                                        setScope(detail.selectedId === "all" ? "all" : "mine")
                                    }
                                    options={[
                                        { id: "mine", text: "My jobs" },
                                        { id: "all", text: "Show all users" },
                                    ]}
                                />
                            ) : undefined
                        }
                    />
                }
                header={
                    <Header
                        variant={headerVariant}
                        counter={
                            !loaded
                                ? undefined
                                : filtering
                                ? `(${shownJobs.length}/${jobs.length}${more})`
                                : `(${jobs.length}${more})`
                        }
                        description={
                            (showAllUsers
                                ? `Archive jobs every user requested for this ${Synonyms.asset}. Only the requester can cancel or delete a job.`
                                : assetScoped
                                ? `Archive jobs you requested for this ${Synonyms.asset}.`
                                : `Archive jobs you requested across all ${Synonyms.assets}.`) +
                            (nextToken
                                ? " The search covers the jobs loaded so far; Load more adds older jobs."
                                : "")
                        }
                    >
                        Download jobs
                    </Header>
                }
                empty={
                    filtering && jobs.length > 0 ? (
                        <Box textAlign="center" color="inherit" padding="m">
                            <b>No matching download jobs</b>
                            <Box variant="p" color="inherit">
                                {`No loaded job matches "${filterText.trim()}".`}
                            </Box>
                            <Button onClick={() => setFilterText("")}>Clear search</Button>
                        </Box>
                    ) : nextToken ? (
                        // The API's page held only jobs it does not list (expired, or on an asset
                        // the caller can no longer read); older pages may still hold some.
                        <Box textAlign="center" color="inherit" padding="m">
                            <b>No download jobs on the pages loaded so far</b>
                            <Box variant="p" color="inherit">
                                Choose Load more to keep looking.
                            </Box>
                        </Box>
                    ) : (
                        <Box textAlign="center" color="inherit" padding="m">
                            <b>No download jobs</b>
                            <Box variant="p" color="inherit">
                                {`Select files or folders in the File Manager and choose Export, then Download as Zip.`}
                            </Box>
                        </Box>
                    )
                }
                footer={
                    nextToken ? (
                        <Box textAlign="center">
                            <Button onClick={loadMore} loading={loadingMore}>
                                Load more
                            </Button>
                        </Box>
                    ) : undefined
                }
            />
            <Modal
                visible={!!confirm}
                onDismiss={() => {
                    if (!confirming) setConfirm(null);
                }}
                closeAriaLabel="Close modal"
                header={confirm?.kind === "cancel" ? "Cancel archive job" : "Delete archive job"}
                footer={
                    <Box float="right">
                        <SpaceBetween direction="horizontal" size="xs">
                            <Button
                                variant="link"
                                onClick={() => setConfirm(null)}
                                disabled={confirming}
                            >
                                {finishedWhileOpen
                                    ? "Close"
                                    : confirm?.kind === "cancel"
                                    ? "Keep it"
                                    : "Keep"}
                            </Button>
                            <Button
                                variant="primary"
                                onClick={runConfirm}
                                loading={confirming}
                                disabled={finishedWhileOpen}
                            >
                                {confirm?.kind === "cancel" ? "Cancel download" : "Delete"}
                            </Button>
                        </SpaceBetween>
                    </Box>
                }
            >
                {confirm?.kind === "cancel" ? (
                    <SpaceBetween size="s">
                        {!finishedWhileOpen && (
                            <Box variant="p">
                                {`Stop preparing ${confirm.job.archiveFileName}? The partial archive is discarded.`}
                            </Box>
                        )}
                        {/* Announced when the job finishes while the dialog is open. */}
                        <div role="status" aria-live="polite">
                            {finishedWhileOpen && confirmJob && (
                                <Alert
                                    type="info"
                                    statusIconAriaLabel="Info"
                                    header="This archive job has finished"
                                >
                                    {`${confirmJob.archiveFileName} finished (${
                                        STATUS_LABELS[confirmJob.status] ?? confirmJob.status
                                    }) before it was cancelled. Nothing was cancelled or deleted.`}
                                </Alert>
                            )}
                        </div>
                    </SpaceBetween>
                ) : confirm ? (
                    `Delete ${confirm.job.archiveFileName}? The archive is removed and cannot be recovered.`
                ) : null}
            </Modal>
        </SpaceBetween>
    );
};

export default ZipDownloadsTable;
