/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Synonyms from "../../../synonyms";
import {
    describeSelection,
    expiresIn,
    formatBytes,
    formatTimestamp,
    progressPercent,
    STATUS_LABELS,
    ZipDownloadJob,
    ZipStatus,
} from "../../../components/zipDownloads/zipDownloads";
import type { ZipRowActions } from "../../../components/zipDownloads/useZipDownloads";
import type { TransferState } from "../../../transfers/types";
import type { ContextMenuItem } from "../../orchestration/components/ContextMenu";
import ProgressBar from "./ProgressBar";
import StatePill from "./StatePill";
import TransferActions, { TransferAction } from "./TransferActions";

/** The pill state each zip job status is drawn as. */
export const ARCHIVE_PILL_STATE: Record<ZipStatus, TransferState> = {
    QUEUED: "queued",
    RUNNING: "active",
    SUCCEEDED: "succeeded",
    FAILED: "failed",
    CANCELLED: "cancelled",
};

/** The grid of a wide archive row and of its column header (shared so they line up). */
export const ARCHIVE_WIDE_COLUMNS =
    "xl:grid xl:grid-cols-[150px_minmax(90px,1fr)_minmax(150px,1.5fr)_minmax(110px,1fr)_84px_84px_116px_96px_88px] xl:items-start xl:gap-x-4";

const BREAK: React.CSSProperties = { overflowWrap: "anywhere" };

const Selection: React.FC<{ job: ZipDownloadJob }> = ({ job }) => {
    const summary = describeSelection(job.selectionSummary, `Whole ${Synonyms.asset}`);
    const preview = job.selectionPreview ?? [];
    const pinned = job.assetVersionId ? ` (version ${job.assetVersionId})` : "";
    if (job.selectionSummary?.wholeAsset || preview.length === 0) {
        return <span style={BREAK}>{`${summary}${pinned}`}</span>;
    }
    return (
        <details className="text-sm">
            <summary className="cursor-pointer rounded focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500">
                {`${summary}${pinned}`}
            </summary>
            <ul className="m-0 mt-1 list-disc pl-5 text-xs text-text-secondary">
                {preview.map((entry) => (
                    <li
                        key={`${entry.type}:${entry.relativePath}:${entry.versionId ?? ""}`}
                        style={BREAK}
                    >
                        {entry.relativePath}
                    </li>
                ))}
            </ul>
        </details>
    );
};

/** A labelled value: the label shows below `xl`, where the columns are stacked, and not in the grid. */
const Cell: React.FC<{ label: string; className?: string; children: React.ReactNode }> = ({
    label,
    className = "",
    children,
}) => (
    <div className={`min-w-0 text-sm text-text-primary ${className}`}>
        <span className="mr-1 text-xs text-text-secondary xl:hidden">{label}</span>
        {children}
    </div>
);

interface ArchiveRowProps {
    job: ZipDownloadJob;
    actions: ZipRowActions;
    busy: boolean;
    onDownload: () => void;
    onRemove: (kind: "cancel" | "delete") => void;
}

/**
 * One archive (zip download) job: Requested, the asset, the archive, its selection, format, size, a
 * status pill, expiry and actions. Below 1280 px the cells stack in a compact row; from there they
 * sit in the columns of `ARCHIVE_WIDE_COLUMNS`. The API's own row decisions decide which actions show.
 */
const ArchiveRow: React.FC<ArchiveRowProps> = ({ job, actions, busy, onDownload, onRemove }) => {
    const percent = job.status === "RUNNING" ? progressPercent(job) : null;
    const label = STATUS_LABELS[job.status] ?? job.status;
    const icons: TransferAction[] = [];
    const menu: ContextMenuItem[] = [];
    if (actions.offerDownload) {
        icons.push({
            key: "download",
            label: "Download",
            ariaLabel: `Download ${job.archiveFileName}`,
            icon: "download",
            tone: "primary",
            onClick: onDownload,
            disabled: busy || !!actions.downloadDisabledReason,
            disabledReason: actions.downloadDisabledReason,
        });
    }
    if (actions.offerRemove) {
        if (actions.terminal) {
            icons.push({
                key: "delete",
                label: "Delete",
                ariaLabel: `Delete ${job.archiveFileName}`,
                icon: "dismiss",
                tone: "danger",
                onClick: () => onRemove("delete"),
                disabled: !!actions.removeDisabledReason,
                disabledReason: actions.removeDisabledReason,
            });
        } else {
            menu.push({
                label: "Cancel",
                danger: true,
                disabled: !!actions.removeDisabledReason,
                disabledReason: actions.removeDisabledReason,
                onSelect: () => onRemove("cancel"),
            });
        }
    }
    return (
        <li
            data-testid="archive-row"
            data-status={job.status}
            data-request-id={job.requestId}
            className={`orch-outline list-none flex flex-col gap-1 px-4 py-2 border-b border-border-default last:border-b-0 ${ARCHIVE_WIDE_COLUMNS}`}
        >
            <div className="min-w-0 text-sm text-text-secondary xl:text-text-primary">
                <span className="mr-1 text-xs xl:hidden">Requested</span>
                {formatTimestamp(job.createdAt)}
            </div>
            <Cell label={Synonyms.Asset} className="xl:truncate">
                <a
                    href={`#/databases/${job.databaseId}/assets/${encodeURIComponent(job.assetId)}`}
                    className="text-blue-700 underline dark:text-blue-300 rounded focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
                    style={BREAK}
                >
                    {job.assetName || job.assetId}
                </a>
            </Cell>
            <div className="min-w-0">
                <p className="m-0 text-sm font-semibold text-text-primary" style={BREAK}>
                    {job.archiveFileName}
                </p>
                <p className="m-0 text-xs text-text-secondary" style={BREAK}>
                    {`Request ID: ${job.requestId}`}
                </p>
            </div>
            <Cell label="Selection">
                <Selection job={job} />
            </Cell>
            <Cell label="Format">
                {job.archiveFormat === "zip" && job.compression === "deflate" ? (
                    <span className="xl:block">
                        zip
                        <span className="ml-1 text-xs text-text-secondary xl:ml-0 xl:block">
                            compressed
                        </span>
                    </span>
                ) : (
                    job.archiveFormat
                )}
            </Cell>
            <Cell label="Size">
                {job.status === "SUCCEEDED"
                    ? formatBytes(job.archiveSizeBytes)
                    : formatBytes(job.progress?.bytesTotal || null)}
            </Cell>
            <div className="min-w-0 flex flex-col gap-1">
                <div className="flex items-center">
                    <StatePill state={ARCHIVE_PILL_STATE[job.status] ?? "queued"} label={label} />
                </div>
                {percent !== null && (
                    <>
                        <ProgressBar
                            size="sm"
                            value={percent}
                            label={`Progress of ${job.archiveFileName}`}
                            valueText={`${percent} percent`}
                        />
                        {!!job.progress?.filesTotal && (
                            <p className="m-0 text-xs text-text-secondary">
                                {`${job.progress?.filesDone ?? 0} of ${
                                    job.progress.filesTotal
                                } files`}
                            </p>
                        )}
                    </>
                )}
                {job.status === "FAILED" && job.errorMessage && (
                    <p className="m-0 text-xs text-vams-error" style={BREAK}>
                        {job.errorMessage}
                    </p>
                )}
                {job.status === "CANCELLED" && job.cancelledBy === "execution" && (
                    <p className="m-0 text-xs text-text-secondary">
                        Cancelled from workflow executions
                    </p>
                )}
            </div>
            <Cell label="Expires">{expiresIn(job.expiresAt)}</Cell>
            <div className="flex items-center xl:justify-self-end">
                <TransferActions
                    actions={icons}
                    menu={menu}
                    menuLabel={`More actions for ${job.archiveFileName}`}
                />
            </div>
        </li>
    );
};

export default ArchiveRow;
