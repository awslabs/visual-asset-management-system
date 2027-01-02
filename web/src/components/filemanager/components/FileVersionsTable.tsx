/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useEffect } from "react";
import {
    Box,
    SpaceBetween,
    Header,
    Table,
    Button,
    Link,
    Pagination,
    StatusIndicator,
    Alert,
    Spinner,
} from "@cloudscape-design/components";
import Popover from "@cloudscape-design/components/popover";
import { downloadAsset, revertFileVersion } from "../../../services/APIService";
import { downloadRefusalReason } from "../../../visualizerPlugin/core/streamFailure";
import { fetchFileVersions } from "../../../services/AssetVersionService";
import { getProvenanceLabel } from "../utils/changeSourceLabels";
import {
    EXECUTION_DETAILS_API_ROUTE,
    executionDetailPath,
    linkedExecutionId,
} from "../utils/executionLinks";
import { useAllowedRoutes } from "../../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../../features/orchestration/permissions/routeDisabledReason";
import { useNavigate } from "react-router";
import Synonyms from "../../../synonyms";
import { useAssetArchived } from "../../../context/ArchivedAssetContext";

// TypeScript interfaces
interface FileVersion {
    versionId: string;
    lastModified: string;
    size: number;
    isLatest: boolean;
    storageClass: string;
    etag?: string;
    isArchived: boolean;
    currentAssetVersionFileVersionMismatch?: boolean;
    assetVersionIds?: { id: string; label: string }[];
    changeSource?: string;
    changeUserId?: string;
    changeWorkflowId?: string;
    changeWorkflowExecutionId?: string;
    changeAssetIdFrom?: string;
    changeDatabaseIdFrom?: string;
    changeAssetFilePathFrom?: string;
    changeAssetFileVersionFrom?: string;
    relocatedBy?: string;
}

const DOWNLOAD_API_ROUTE = "/database/{databaseId}/assets/{assetId}/download";
const REVERT_API_ROUTE = "/database/{databaseId}/assets/{assetId}/revertFileVersion/{versionId}";
// A row listed as archived is the delete marker that archived the file. It holds no content, so
// its Download and View are disabled with these reasons; a role or distribution reason comes first.
const ARCHIVE_MARKER_DOWNLOAD_REASON =
    "This row marks the file as archived and has no content to download.";
const ARCHIVE_MARKER_VIEW_REASON =
    "This row marks the file as archived and has no content to view.";

// A version id is 32 characters with no spaces. It and its badges may break between any two
// characters, so the Version column leaves the Actions column room for its icons
// (WEB_FRONTEND.md, "Table width"; components/zipDownloads/ZipDownloadsTable.tsx).
const BREAK_ANYWHERE: React.CSSProperties = { overflowWrap: "anywhere" };

interface FileVersionsTableProps {
    databaseId: string;
    assetId: string;
    // The file's path in the asset with its leading "/", as every request of the table names it
    filePath: string;
    // How a file page link names the file: its path in the asset with its leading "/", or the form the
    // hosting page's own link uses. Defaults to filePath. The API decides what either form names.
    linkFilePath?: string;
    fileName: string;
    currentVersionId?: string; // For ViewFile context
    onVersionRevert?: () => void; // Refresh callback
    displayMode?: "modal" | "container"; // Display context
    visible?: boolean; // For modal context
    assetVersionId?: string; // Current asset version context for highlighting
    previewFile?: string; // The file's preview file, when the hosting page holds it; carried to the page a version opens
    onNavigateAway?: () => void; // Called before a row link leaves the page (closes a hosting modal)
    // False when the hosting page knows the asset is not distributable: the download API refuses it,
    // so Download is shown disabled. Left unset, nothing is known and Download follows the route only.
    isDistributable?: boolean;
}

interface RevertConfirmationModalProps {
    visible: boolean;
    onDismiss: () => void;
    onConfirm: () => void;
    versionId: string;
    fileName: string;
    isLoading: boolean;
}

// Helper function to format file size
const formatFileSize = (size: number): string => {
    if (size === 0) return "0 B";

    const units = ["B", "KB", "MB", "GB", "TB"];
    const i = Math.floor(Math.log(size) / Math.log(1024));
    return `${(size / Math.pow(1024, i)).toFixed(2)} ${units[i]}`;
};

// Helper function to format date
const formatDate = (dateString: string): string => {
    try {
        const date = new Date(dateString);
        return date.toLocaleString();
    } catch (e) {
        return dateString;
    }
};

// Revert Confirmation Modal Component (imported from the original modal)
const RevertConfirmationModal: React.FC<RevertConfirmationModalProps> = ({
    visible,
    onDismiss,
    onConfirm,
    versionId,
    fileName,
    isLoading,
}) => {
    return (
        <div className="revert-confirmation-modal" style={{ paddingTop: "20px" }}>
            {visible && (
                <Box>
                    <SpaceBetween direction="vertical" size="m">
                        <Alert type="warning">
                            This will create a new current version with the contents of version{" "}
                            <strong>{versionId}</strong>.
                        </Alert>
                        <Box>
                            <p>
                                Are you sure you want to revert <strong>{fileName}</strong> to
                                version <strong>{versionId}</strong>?
                            </p>
                            <p>
                                This action will create a new version that becomes the current
                                version, containing the same content as the selected version.
                            </p>
                        </Box>
                        <Box float="right">
                            <SpaceBetween direction="horizontal" size="xs">
                                <Button variant="link" onClick={onDismiss} disabled={isLoading}>
                                    Cancel
                                </Button>
                                <Button variant="primary" onClick={onConfirm} loading={isLoading}>
                                    Revert
                                </Button>
                            </SpaceBetween>
                        </Box>
                    </SpaceBetween>
                </Box>
            )}
        </div>
    );
};

// Main FileVersionsTable Component
export const FileVersionsTable: React.FC<FileVersionsTableProps> = ({
    databaseId,
    assetId,
    filePath,
    linkFilePath,
    fileName,
    currentVersionId,
    onVersionRevert,
    displayMode = "container",
    visible = true,
    assetVersionId,
    previewFile,
    onNavigateAway,
    isDistributable,
}) => {
    const navigate = useNavigate();
    // The "View execution" row link is hidden when the caller may not read execution details,
    // the same Tier-1 gate the orchestration pages apply. Fail-closed while loading.
    const {
        loading: routesLoading,
        failed: routesFailed,
        can: canCallRoute,
    } = useAllowedRoutes({ databaseId, assetId });
    const canViewExecution = canCallRoute("GET", EXECUTION_DETAILS_API_ROUTE);
    // Download and Revert To are offered only when the API listed their routes for the role (the
    // API still authorizes each call); Download is also held back for a non-distributable asset.
    const downloadDisabledReason =
        isDistributable === false
            ? `This ${Synonyms.asset} is not distributable.`
            : routeDisabledReason(
                  routesLoading,
                  routesFailed,
                  canCallRoute("POST", DOWNLOAD_API_ROUTE),
                  `Your role does not allow downloading from this ${Synonyms.asset}.`
              );
    // Cloudscape shows a disabled button's reason on the normal, primary and icon variants. The row
    // actions are icon buttons, so a control refused for a reason shows it on hover or focus.
    const revertDisabledReason = routeDisabledReason(
        routesLoading,
        routesFailed,
        canCallRoute("POST", REVERT_API_ROUTE),
        `Your role does not allow reverting files of this ${Synonyms.asset}.`
    );
    // An archived asset's file versions are listed read-only: downloading, viewing and reverting
    // all need it unarchived
    const assetArchived = useAssetArchived();

    // State management
    const [versions, setVersions] = useState<FileVersion[]>([]);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [currentPage, setCurrentPage] = useState(1);
    const [showRevertModal, setShowRevertModal] = useState(false);
    const [selectedVersionForRevert, setSelectedVersionForRevert] = useState<string>("");
    const [revertLoading, setRevertLoading] = useState(false);

    const itemsPerPage = 20;
    const totalPages = Math.ceil(versions.length / itemsPerPage);
    const startIndex = (currentPage - 1) * itemsPerPage;
    const endIndex = startIndex + itemsPerPage;
    const currentVersions = versions.slice(startIndex, endIndex);

    // Load file versions when component mounts or props change
    useEffect(() => {
        if (visible && databaseId && assetId && filePath) {
            loadFileVersions();
        }
    }, [visible, databaseId, assetId, filePath, assetArchived]);

    const loadFileVersions = async () => {
        setLoading(true);
        setError(null);

        try {
            const [success, response] = await fetchFileVersions({
                databaseId,
                assetId,
                filePath,
                showArchived: assetArchived,
            });

            if (success && response?.versions) {
                setVersions(response.versions);
                setCurrentPage(1); // Reset to first page
            } else {
                setError(response || "Failed to load file versions");
                setVersions([]);
            }
        } catch (err: any) {
            setError(err.message || "An error occurred while loading file versions");
            setVersions([]);
        } finally {
            setLoading(false);
        }
    };

    // Handle download version
    const handleDownloadVersion = async (versionId: string) => {
        try {
            const response = await downloadAsset({
                downloadContext: "standard",
                databaseId,
                assetId,
                key: filePath,
                versionId: versionId,
                downloadType: "assetFile",
            });
            const [success, downloadUrl] = (Array.isArray(response) ? response : [false]) as [
                boolean,
                any
            ];

            if (success && downloadUrl) {
                const link = document.createElement("a");
                link.href = downloadUrl;
                link.click();
            } else {
                // A download the API refused shows the API's reason (D166).
                setError(downloadRefusalReason(response) ?? "Failed to download file version");
            }
        } catch (err: any) {
            setError(err.message || "An error occurred while downloading the file");
        }
    };

    // Handle view version
    const handleViewVersion = (versionId: string) => {
        // Find the version to get its isArchived status
        const version = versions.find((v) => v.versionId === versionId);

        // The link names the file as the hosting page does (its path in the asset with its leading
        // "/", or its key). No path is derived from the key here: the API reads either form (#1943)
        const encodedPath = encodeURIComponent(linkFilePath || filePath);

        // Build URL with version query parameter
        const url = `/databases/${databaseId}/assets/${encodeURIComponent(
            assetId
        )}/file/${encodedPath}?version=${encodeURIComponent(versionId)}`;

        // Navigate with state for fast loading, URL for bookmarking/sharing
        navigate(url, {
            state: {
                filename: fileName,
                key: filePath,
                isDirectory: false,
                versionId: versionId,
                isArchived: version?.isArchived,
                ...(previewFile ? { previewFile } : {}),
            },
        });
    };

    // Handle view execution: leaves the page for the execution detail route, so a hosting
    // modal is dismissed first rather than left open behind the new page.
    const handleViewExecution = (executionId: string) => {
        if (onNavigateAway) {
            onNavigateAway();
        }
        navigate(executionDetailPath(executionId));
    };

    // Handle revert version
    const handleRevertVersion = (versionId: string) => {
        setSelectedVersionForRevert(versionId);
        setShowRevertModal(true);
    };

    // Confirm revert
    const confirmRevert = async () => {
        if (!selectedVersionForRevert) return;

        setRevertLoading(true);

        try {
            const [success, response] = await revertFileVersion({
                databaseId,
                assetId,
                filePath,
                versionId: selectedVersionForRevert,
            });

            if (success) {
                setShowRevertModal(false);
                setSelectedVersionForRevert("");

                // Refresh versions list
                await loadFileVersions();

                // Call parent refresh callback if provided
                if (onVersionRevert) {
                    onVersionRevert();
                }

                setError(null);
            } else {
                setError(response || "Failed to revert file version");
            }
        } catch (err: any) {
            setError(err.message || "An error occurred while reverting the file");
        } finally {
            setRevertLoading(false);
        }
    };

    // Table column definitions
    const columnDefinitions = [
        {
            id: "version",
            header: "Version",
            cell: (item: FileVersion) => (
                <div className="version-cell" style={BREAK_ANYWHERE}>
                    <span className="version-id">{item.versionId}</span>
                    {item.isLatest && (
                        <span style={{ marginLeft: "12px" }}>
                            <StatusIndicator type="success">Latest</StatusIndicator>
                        </span>
                    )}
                    {currentVersionId === item.versionId && (
                        <span style={{ marginLeft: "12px" }}>
                            <StatusIndicator type="info">Viewing</StatusIndicator>
                        </span>
                    )}
                    {item.isArchived && (
                        <span style={{ marginLeft: "12px" }}>
                            <StatusIndicator type="error">Archived</StatusIndicator>
                        </span>
                    )}
                    {item.currentAssetVersionFileVersionMismatch && (
                        <span style={{ marginLeft: "12px" }}>
                            <StatusIndicator type="warning">
                                {`Not Included in Current ${Synonyms.Asset} Version`}
                            </StatusIndicator>
                        </span>
                    )}
                </div>
            ),
        },
        {
            id: "assetVersions",
            header: `${Synonyms.Asset} Versions`,
            cell: (item: FileVersion) => {
                if (!item.assetVersionIds || item.assetVersionIds.length === 0) {
                    return <Box color="text-status-inactive">--</Box>;
                }
                return (
                    <SpaceBetween direction="horizontal" size="xxs">
                        {item.assetVersionIds.map((av) => (
                            <span
                                key={av.id}
                                title={av.label}
                                style={{
                                    display: "inline-block",
                                    padding: "1px 6px",
                                    fontSize: "12px",
                                    borderRadius: "3px",
                                    backgroundColor:
                                        av.id === assetVersionId ? "#0972d3" : "#e9ebed",
                                    color: av.id === assetVersionId ? "#fff" : "#414d5c",
                                    cursor: "default",
                                }}
                            >
                                {av.label}
                            </span>
                        ))}
                    </SpaceBetween>
                );
            },
            width: 150,
        },
        {
            id: "date",
            header: "Date Created",
            cell: (item: FileVersion) => formatDate(item.lastModified),
        },
        {
            id: "change",
            header: "Change Source",
            cell: (item: FileVersion) => {
                const changeSourceLabel = getProvenanceLabel(item.changeSource, item.relocatedBy);

                // Build the list of populated provenance detail rows. Each field is
                // independent — any one of them may be present without the others.
                const details: { label: string; value: string }[] = [];
                if (changeSourceLabel) {
                    details.push({ label: "Source", value: changeSourceLabel });
                }
                if (item.changeUserId) {
                    details.push({ label: "User", value: item.changeUserId });
                }
                if (item.changeWorkflowId) {
                    details.push({ label: "Workflow", value: item.changeWorkflowId });
                }
                if (item.changeWorkflowExecutionId) {
                    details.push({
                        label: "Workflow Execution",
                        value: item.changeWorkflowExecutionId,
                    });
                }

                // "Changed From" grouping for asset-copy provenance
                const changedFrom: string[] = [];
                if (item.changeDatabaseIdFrom) {
                    changedFrom.push(`${Synonyms.Database}: ${item.changeDatabaseIdFrom}`);
                }
                if (item.changeAssetIdFrom) {
                    changedFrom.push(`${Synonyms.Asset}: ${item.changeAssetIdFrom}`);
                }
                if (item.changeAssetFilePathFrom) {
                    changedFrom.push(`Path: ${item.changeAssetFilePathFrom}`);
                }
                if (item.changeAssetFileVersionFrom) {
                    changedFrom.push(`Version: ${item.changeAssetFileVersionFrom}`);
                }

                // No provenance recorded at all (e.g. a legacy version).
                if (details.length === 0 && changedFrom.length === 0) {
                    return <Box color="text-status-inactive">--</Box>;
                }

                // Primary inline text is the change source when known; otherwise fall
                // back to the acting user so the cell still surfaces who changed the
                // file, and finally to a neutral placeholder.
                const primaryText = changeSourceLabel || item.changeUserId || "Unknown";

                // The richer provenance (workflow / changed-from) is revealed in a
                // Popover so the row height stays consistent. Source and user are shown
                // inline directly.
                const hasExtraDetail =
                    Boolean(item.changeWorkflowId) ||
                    Boolean(item.changeWorkflowExecutionId) ||
                    changedFrom.length > 0;

                // The user is shown as a secondary muted line only when it is not
                // already the primary text (avoids duplicating it when the source is
                // unknown and the user became the primary text).
                const showUserSecondary =
                    Boolean(item.changeUserId) && primaryText !== item.changeUserId;

                // A version written by a workflow execution links to that run's detail page.
                const executionId = canViewExecution ? linkedExecutionId(item) : undefined;

                const primaryContent = hasExtraDetail ? (
                    <Popover
                        dismissButton={false}
                        position="top"
                        size="medium"
                        triggerType="custom"
                        content={
                            <SpaceBetween direction="vertical" size="xs">
                                {details.map((d) => (
                                    <div key={d.label}>
                                        <Box variant="awsui-key-label">{d.label}</Box>
                                        <Box>{d.value}</Box>
                                    </div>
                                ))}
                                {changedFrom.length > 0 && (
                                    <div>
                                        <Box variant="awsui-key-label">From</Box>
                                        {changedFrom.map((cf) => (
                                            <Box key={cf}>{cf}</Box>
                                        ))}
                                    </div>
                                )}
                            </SpaceBetween>
                        }
                    >
                        <Button variant="inline-link" iconName="status-info" iconAlign="right">
                            {primaryText}
                        </Button>
                    </Popover>
                ) : (
                    <Box>{primaryText}</Box>
                );

                return (
                    <SpaceBetween direction="vertical" size="xxxs">
                        {primaryContent}
                        {showUserSecondary && (
                            <Box fontSize="body-s" color="text-status-inactive">
                                {item.changeUserId}
                            </Box>
                        )}
                        {executionId && (
                            <Link
                                onFollow={() => handleViewExecution(executionId)}
                                fontSize="body-s"
                            >
                                View execution
                            </Link>
                        )}
                    </SpaceBetween>
                );
            },
        },
        {
            id: "size",
            header: "File Size",
            cell: (item: FileVersion) => formatFileSize(item.size),
        },
        {
            id: "actions",
            header: "Actions",
            // Several row actions are icon buttons (WEB_FRONTEND.md, "Table width"), so the column
            // fits a laptop width without a minimum width. An icon button's name is its ariaLabel,
            // and it shows a disabled action's reason as a text button does.
            cell: (item: FileVersion) => (
                <SpaceBetween direction="horizontal" size="xxs">
                    <Button
                        variant="icon"
                        iconName="download"
                        ariaLabel={`Download version ${item.versionId}`}
                        disabled={item.isArchived || !!downloadDisabledReason}
                        disabledReason={
                            downloadDisabledReason ||
                            (item.isArchived ? ARCHIVE_MARKER_DOWNLOAD_REASON : undefined)
                        }
                        onClick={() => handleDownloadVersion(item.versionId)}
                    />
                    {/* View is for a version other than the current one. */}
                    {currentVersionId !== item.versionId && (
                        <Button
                            variant="icon"
                            iconName="external"
                            ariaLabel={`View version ${item.versionId}`}
                            disabled={item.isArchived}
                            disabledReason={
                                item.isArchived ? ARCHIVE_MARKER_VIEW_REASON : undefined
                            }
                            onClick={() => handleViewVersion(item.versionId)}
                        />
                    )}
                    {/* Revert To is for a version that is not the latest and is not archived. */}
                    {!item.isLatest && !item.isArchived && (
                        <Button
                            variant="icon"
                            iconName="undo"
                            ariaLabel={`Revert to version ${item.versionId}`}
                            disabled={!!revertDisabledReason}
                            disabledReason={revertDisabledReason}
                            onClick={() => handleRevertVersion(item.versionId)}
                        />
                    )}
                </SpaceBetween>
            ),
        },
    ];

    if (!visible) {
        return null;
    }

    return (
        <>
            <SpaceBetween direction="vertical" size="l">
                {error && (
                    <Alert type="error" dismissible onDismiss={() => setError(null)}>
                        {error}
                    </Alert>
                )}

                {loading ? (
                    <Box textAlign="center" padding="l">
                        <Spinner size="large" />
                        <div>Loading file versions...</div>
                    </Box>
                ) : versions.length === 0 ? (
                    <Box textAlign="center" padding="l">
                        <div>No version history available for this file.</div>
                    </Box>
                ) : (
                    <>
                        <Table
                            columnDefinitions={
                                assetArchived
                                    ? columnDefinitions.filter((column) => column.id !== "actions")
                                    : columnDefinitions
                            }
                            items={currentVersions}
                            loadingText="Loading versions"
                            sortingDisabled
                            wrapLines
                            empty={
                                <Box textAlign="center" color="inherit">
                                    <div>No versions found</div>
                                </Box>
                            }
                            header={
                                <Header
                                    counter={`(${versions.length})`}
                                    description="File version history sorted by date (newest first)"
                                >
                                    Versions
                                </Header>
                            }
                        />

                        <Box textAlign="center">
                            <Pagination
                                currentPageIndex={currentPage}
                                pagesCount={totalPages}
                                onChange={({ detail }) => setCurrentPage(detail.currentPageIndex)}
                            />
                        </Box>
                    </>
                )}
            </SpaceBetween>

            <RevertConfirmationModal
                visible={showRevertModal}
                onDismiss={() => {
                    setShowRevertModal(false);
                    setSelectedVersionForRevert("");
                }}
                onConfirm={confirmRevert}
                versionId={selectedVersionForRevert}
                fileName={fileName}
                isLoading={revertLoading}
            />
        </>
    );
};

export default FileVersionsTable;
