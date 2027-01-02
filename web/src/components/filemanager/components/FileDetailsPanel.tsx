import React, { useContext, useState, useEffect, useRef, useMemo } from "react";
import { FileUsageDetails } from "../../usageMetrics/FileUsage";
import { AssetRootUsageRow } from "../../usageMetrics/AssetRootUsageRow";
import { usageMetricsEnabled } from "../../usageMetrics/usageMetricsView";
import {
    Alert,
    Box,
    Button,
    Header,
    Icon,
    SpaceBetween,
    Link,
    Modal,
    ButtonDropdown,
} from "@cloudscape-design/components";
import { archiveFile, deleteAssetPreview } from "../../../services/FileOperationsService";
import { useLocation, useNavigate, useParams } from "react-router";
import { AssetDetailContext, AssetDetailContextType } from "../../../context/AssetDetailContext";
import {
    ARCHIVED_TRANSFER_REASON,
    ARCHIVED_WRITE_REASON,
    useAssetArchived,
} from "../../../context/ArchivedAssetContext";
import { createFolder, fetchAsset, fetchFileInfo } from "../../../services/APIService";
import { FileInfoPanelProps, FileManagerContextType } from "../types/FileManagerTypes";
import {
    formatFileSize,
    formatDate,
    hasFolderContent,
    downloadFile,
} from "../utils/FileManagerUtils";
import { getProvenanceLabel } from "../utils/changeSourceLabels";
import { EXECUTION_DETAILS_API_ROUTE, linkedExecutionId } from "../utils/executionLinks";
import { useAllowedRoutes } from "../../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../../features/orchestration/permissions/routeDisabledReason";
import { CreateFolderModal } from "../modals/CreateFolderModal";
import AssetDeleteModal from "../../modals/AssetDeleteModal";
import UnarchiveFileModal from "../../modals/UnarchiveFileModal";
import { MoveFilesModal } from "../modals/MoveFilesModal";
import { FileVersionsModal } from "../modals/FileVersionsModal";
import { AssetHistoryModal } from "../modals/AssetHistoryModal";
import { SetPrimaryTypeModal } from "../modals/SetPrimaryTypeModal";
import { ShareUrlsModal } from "../modals/ShareUrlsModal";
import { RenameFileModal } from "../modals/RenameFileModal";
import AssetPreviewThumbnail from "./AssetPreviewThumbnail";
import FilePreviewThumbnail from "./FilePreviewThumbnail";
import PreviewModal from "./PreviewModal";
import FileViewerModal from "../modals/FileViewerModal";
import FileMetadata from "../../metadata/FileMetadata";
import "./FileDetailsPanel.css";
import { isSelfPreviewable, previewFileFormats } from "../../../common/constants/fileFormats";
import { FileInfo } from "../../../visualizerPlugin/core/types";
import { ViewerMode } from "../../../visualizerPlugin/core/PluginRegistry";
import Synonyms from "../../../synonyms";
import { EYE_ICON_SVG } from "../../../visualizerPlugin/components/EyeIconSvg";
import {
    isViewableFilename,
    areFilenamesViewableTogether,
    areFilesComparableTogether,
} from "../../../visualizerPlugin/core/viewableExtensions";
import { useViewerRegistryReady } from "../../../visualizerPlugin/core/useViewerRegistryReady";
import AutomationActions from "./AutomationActions";
import { deriveAutomationInputFiles, automationDisabledReason } from "../utils/automationSelection";
import CreateZipDownloadModal from "../../zipDownloads/CreateZipDownloadModal";
import {
    assetDownloadQueueLink,
    buildZipSelection,
    DOWNLOAD_QUEUE_TAB_LABEL,
    isZipDownloadsEnabled,
    ZIP_ROUTES,
    ZipSelectableItem,
    ZipSelectionResult,
} from "../../zipDownloads/zipDownloads";

// Import the context from FileTreeView
import { FileManagerContext } from "./FileTreeView";

const FILE_PERMANENT_DELETE_ROUTE = "/database/{databaseId}/assets/{assetId}/deleteFile";
const FOLDER_CREATE_ROUTE = "/database/{databaseId}/assets/{assetId}/createFolder";
const FILE_UNARCHIVE_ROUTE = "/database/{databaseId}/assets/{assetId}/unarchiveFile";
// Deleting a file's preview archives the preview file; the asset's preview has its own route.
const FILE_ARCHIVE_ROUTE = "/database/{databaseId}/assets/{assetId}/archiveFile";
const ASSET_PREVIEW_DELETE_ROUTE = "/database/{databaseId}/assets/{assetId}/deleteAssetPreview";
// Rename File and a move call moveFile; a copy calls copyFile.
const FILE_MOVE_ROUTE = "/database/{databaseId}/assets/{assetId}/moveFile";
const FILE_COPY_ROUTE = "/database/{databaseId}/assets/{assetId}/copyFile";

// File Info Panel Component
export function FileDetailsPanel({}: FileInfoPanelProps) {
    const { state, dispatch, onViewExecution } = useContext(FileManagerContext)!;
    const navigate = useNavigate();
    const location = useLocation();
    const { databaseId, assetId } = useParams();
    const { state: assetDetailState } = useContext(AssetDetailContext) as AssetDetailContextType;
    const [asset, setAsset] = useState<any>(null);
    const [fetchingFileInfo, setFetchingFileInfo] = useState(false);
    const fetchedFilePathsRef = useRef<Set<string>>(new Set());
    const selectedItem = state.selectedItem;
    const selectedItems = state.selectedItems;
    const isMultiSelect = state.multiSelectMode && selectedItems.length > 1;
    // A non-distributable asset is refused by the download, stream, and preview APIs, so the
    // affordances that call them (Export, View File, the viewer popup) are hidden rather than left to
    // fail. A fetched record without the flag is not distributable, as the API treats it; the null
    // held before the fetch resolves is not.
    const isNotDistributable = !!asset?.assetId && asset.isDistributable !== true;
    // An archived asset's files carry delete markers, so the same affordances are hidden for it,
    // and its writes are hidden through the read-only state the file manager sets for it.
    const assetArchived = useAssetArchived();
    // The record could not be read, so whether the asset is distributable is not known: the
    // affordances that need it stay hidden and the panel says why.
    const [assetLoadError, setAssetLoadError] = useState<string | null>(null);
    const transfersUnavailable = isNotDistributable || assetArchived || !!assetLoadError;
    const loadErrorAlert = assetLoadError ? (
        <Alert type="error" header={`${Synonyms.Asset} details could not be loaded`}>
            {assetLoadError}
        </Alert>
    ) : null;
    // The viewer registry is initialized lazily. Without this the eye icons below would never
    // appear on this page: nothing else initializes the registry before they render, so every
    // viewability check reported "no viewer" (only the search page's container initializes it).
    const viewerRegistryReady = useViewerRegistryReady();
    // The "View execution" provenance link is hidden when the caller may not read execution
    // details, the same Tier-1 gate the orchestration pages apply. Fail-closed while loading.
    const {
        loading: permissionsLoading,
        failed: permissionsFailed,
        can: canCallRoute,
    } = useAllowedRoutes({ databaseId, assetId });
    const canViewExecution = canCallRoute("GET", EXECUTION_DETAILS_API_ROUTE);
    const uploadDisabledReason = routeDisabledReason(
        permissionsLoading,
        permissionsFailed,
        canCallRoute("POST", "/uploads"),
        `Your role does not allow uploading files to this ${Synonyms.asset}.`
    );
    // Permanent file delete is its own route: a role may archive files without it, so the delete
    // dialog offers only archiving and the archived files' delete buttons are greyed.
    const canPermanentlyDeleteFiles = canCallRoute("DELETE", FILE_PERMANENT_DELETE_ROUTE);
    const permanentDeleteDisabledReason = routeDisabledReason(
        permissionsLoading,
        !!permissionsFailed,
        canPermanentlyDeleteFiles,
        `Your role does not allow permanently deleting files of this ${Synonyms.asset}.`
    );
    // Create Sub-Folder, Delete Folder and Unarchive are each greyed with their reason unless the
    // role may call the route their own dialog calls. The delete dialog has two modes, archive
    // (DELETE archiveFile) and permanent delete (DELETE deleteFile, gated above): Delete Folder,
    // Delete File and Delete Files are offered while either is allowed, and the dialog opens on
    // permanent delete when archiving is not.
    const canArchiveFiles = canCallRoute("DELETE", FILE_ARCHIVE_ROUTE);
    const canDeleteFiles = canArchiveFiles || canPermanentlyDeleteFiles;
    const createFolderDisabledReason = routeDisabledReason(
        permissionsLoading,
        !!permissionsFailed,
        canCallRoute("POST", FOLDER_CREATE_ROUTE),
        `Your role does not allow creating folders in this ${Synonyms.asset}.`
    );
    // An archived folder can only be permanently deleted (the dialog opens on that mode alone), so its
    // Delete Folder needs the permanent-delete route, as an archived file's delete button does (#2473).
    const deleteFolderDisabledReason = routeDisabledReason(
        permissionsLoading,
        !!permissionsFailed,
        selectedItem?.isArchived ? canPermanentlyDeleteFiles : canDeleteFiles,
        selectedItem?.isArchived
            ? `Your role does not allow permanently deleting files of this ${Synonyms.asset}.`
            : `Your role does not allow deleting folders of this ${Synonyms.asset}.`
    );
    const unarchiveDisabledReason = routeDisabledReason(
        permissionsLoading,
        !!permissionsFailed,
        canCallRoute("POST", FILE_UNARCHIVE_ROUTE),
        `Your role does not allow unarchiving files of this ${Synonyms.asset}.`
    );
    // "Delete preview file" is offered only to a role that may call the route its delete calls
    // (archiveFile for a file's preview). It is a link button, which cannot show a disabled reason,
    // so it stays hidden while the check loads or after it failed, as the "View execution" link does.
    const canDeleteAssetPreview = canCallRoute("DELETE", ASSET_PREVIEW_DELETE_ROUTE);

    // File Operations menu: Rename, Move/Copy and Delete are greyed with their reason unless the role
    // may call a route its dialog calls (Delete archives or permanently deletes, see above).
    // Set Primary Type calls PUT .../setPrimaryFile, which the database-user template grants only for
    // its own database; the listing does not report such a grant, so that item is not gated.
    const canMoveFiles = canCallRoute("POST", FILE_MOVE_ROUTE);
    const canCopyFiles = canCallRoute("POST", FILE_COPY_ROUTE);
    const fileOperationReason = (allowed: boolean, action: string) =>
        routeDisabledReason(
            permissionsLoading,
            !!permissionsFailed,
            allowed,
            `Your role does not allow ${action} files of this ${Synonyms.asset}.`
        );
    const renameDisabledReason = fileOperationReason(canMoveFiles, "renaming");
    const moveCopyDisabledReason = fileOperationReason(
        canMoveFiles || canCopyFiles,
        "moving or copying"
    );
    const archiveDisabledReason = fileOperationReason(canDeleteFiles, "deleting");

    // Download as Zip: offered in every Export menu when the deployment has the feature and the
    // asset can be transferred at all (the API refuses a non-distributable or archived asset), and
    // greyed with its reason while the role may not create a zip download.
    const [zipDownloadsEnabled] = useState(() => isZipDownloadsEnabled());
    const offerZipDownload = zipDownloadsEnabled && !transfersUnavailable;
    const zipDisabledReason = routeDisabledReason(
        permissionsLoading,
        !!permissionsFailed,
        canCallRoute("POST", ZIP_ROUTES.asset),
        `Your role does not allow creating zip downloads for this ${Synonyms.asset}.`
    );
    const zipMenuItem = (emptyReason?: string) => ({
        id: "download-zip",
        text: "Download as Zip",
        iconName: "download" as const,
        disabled: !!(zipDisabledReason || emptyReason),
        disabledReason: zipDisabledReason || emptyReason,
    });
    const [zipSelection, setZipSelection] = useState<ZipSelectionResult | null>(null);
    const [zipCreatedName, setZipCreatedName] = useState<string | null>(null);
    const openZipDownload = (items: ZipSelectableItem[]) => {
        setZipCreatedName(null);
        setZipSelection(buildZipSelection(items));
    };
    const zipModal =
        offerZipDownload && zipSelection ? (
            <CreateZipDownloadModal
                visible={!!zipSelection}
                onDismiss={() => setZipSelection(null)}
                databaseId={databaseId || ""}
                assetId={assetId || ""}
                assetName={asset?.assetName}
                selection={zipSelection}
                initialAssetVersionId={state.assetVersionId}
                onCreated={(job) => {
                    setZipSelection(null);
                    setZipCreatedName(job?.archiveFileName || "Your archive");
                }}
            />
        ) : null;
    const zipCreatedAlert = zipCreatedName ? (
        <Alert
            type="success"
            dismissible
            dismissAriaLabel="Dismiss zip download message"
            onDismiss={() => setZipCreatedName(null)}
            statusIconAriaLabel="Success"
            action={
                // The asset's own Download Queue tab. The panel sits on that asset's page, so the
                // link only changes `?tab=` (keeping the file selection and version) and the page
                // switches tabs without remounting. My Download Queue stays in the profile menu.
                <Button
                    onClick={() =>
                        navigate(
                            assetDownloadQueueLink(
                                databaseId || "",
                                assetId || "",
                                location.search
                            ),
                            { state: location.state }
                        )
                    }
                >
                    {`View ${DOWNLOAD_QUEUE_TAB_LABEL}`}
                </Button>
            }
        >
            {`${zipCreatedName} is being prepared.`}
        </Alert>
    ) : null;

    // Clear fetched files cache when refresh happens
    useEffect(() => {
        if (state.refreshTrigger > 0) {
            console.log("Clearing fetched files cache due to refresh");
            fetchedFilePathsRef.current = new Set();
        }
    }, [state.refreshTrigger]);

    // Fetch asset data directly
    useEffect(() => {
        const fetchAssetData = async () => {
            if (!databaseId || !assetId) return;

            try {
                const item = await fetchAsset({
                    databaseId,
                    assetId,
                    showArchived: true,
                });

                // A failed read answers with its message (or false), which is not the asset record.
                if (item && typeof item === "object") {
                    setAsset(item);
                    setAssetLoadError(null);
                } else {
                    setAsset(null);
                    setAssetLoadError(
                        typeof item === "string" && item ? item : "The request failed."
                    );
                }
            } catch (error) {
                console.error("Error fetching asset in FileDetailsPanel:", error);
                setAsset(null);
                setAssetLoadError("The request failed.");
            }
        };

        fetchAssetData();
    }, [databaseId, assetId]);

    // On-demand file info fetching when user selects a file without detailed data
    useEffect(() => {
        const fetchDetailedFileInfo = async () => {
            if (!databaseId || !assetId) return;
            if (!selectedItem) return;
            if (fetchingFileInfo) return;

            // Check if this is a folder or root
            const isFolder =
                selectedItem.isFolder !== undefined
                    ? selectedItem.isFolder
                    : selectedItem.subTree.length > 0 || selectedItem.keyPrefix.endsWith("/");

            if (isFolder) return;
            if (selectedItem.relativePath === "/") return;

            // Check if file lacks detailed data
            // Basic mode returns versionId as None/null which may be serialized as empty string, "null", null, or undefined
            const needsDetailedData =
                !selectedItem.versionId ||
                selectedItem.versionId === null ||
                selectedItem.versionId === undefined ||
                selectedItem.versionId === "null" ||
                selectedItem.versionId === "" ||
                selectedItem.versionId.trim() === "";

            if (!needsDetailedData) {
                return;
            }

            // Check if we've already fetched this file
            if (fetchedFilePathsRef.current.has(selectedItem.relativePath)) {
                console.log("Already attempted to fetch file info for:", selectedItem.relativePath);
                return;
            }

            console.log("🔄 Fetching detailed file info for:", selectedItem.relativePath);
            setFetchingFileInfo(true);

            try {
                const [success, fileInfo] = await fetchFileInfo({
                    databaseId,
                    assetId,
                    fileKey: selectedItem.relativePath,
                    includeVersions: false,
                    showArchived: assetArchived,
                });

                if (success && fileInfo) {
                    console.log("✅ Received file info:", fileInfo);

                    // Mark this file as fetched AFTER successful fetch
                    fetchedFilePathsRef.current.add(selectedItem.relativePath);

                    // Update the tree with the detailed file info
                    // Set preserveSelection flag to keep current selection
                    dispatch({
                        type: "MERGE_FILES",
                        payload: {
                            files: [
                                {
                                    fileName: fileInfo.fileName,
                                    key: fileInfo.key,
                                    relativePath: fileInfo.relativePath,
                                    isFolder: fileInfo.isFolder,
                                    size: fileInfo.size,
                                    dateCreatedCurrentVersion:
                                        fileInfo.dateCreatedCurrentVersion || fileInfo.lastModified,
                                    versionId: fileInfo.versionId,
                                    storageClass: fileInfo.storageClass,
                                    isArchived: fileInfo.isArchived,
                                    primaryType: fileInfo.primaryType,
                                    previewFile: fileInfo.previewFile,
                                    changeSource: fileInfo.changeSource,
                                    changeUserId: fileInfo.changeUserId,
                                    changeWorkflowId: fileInfo.changeWorkflowId,
                                    changeWorkflowExecutionId: fileInfo.changeWorkflowExecutionId,
                                    relocatedBy: fileInfo.relocatedBy,
                                },
                            ],
                            loadingPhase: state.loadingPhase,
                            loadingProgress: state.loadingProgress,
                            paginationTokens: state.paginationTokens,
                            preserveSelection: true, // Keep current selection during on-demand fetch
                        },
                    });
                    console.log("✅ Dispatched MERGE_FILES for on-demand fetch");
                } else {
                    console.error("❌ Failed to fetch file info:", fileInfo);
                }
            } catch (error) {
                console.error("❌ Error fetching file info:", error);
            } finally {
                setFetchingFileInfo(false);
            }
        };

        fetchDetailedFileInfo();
    }, [selectedItem?.relativePath, databaseId, assetId, state.loadingPhase]);

    const isFolder =
        selectedItem?.isFolder !== undefined
            ? selectedItem.isFolder
            : selectedItem?.subTree.length! > 0 || selectedItem?.keyPrefix.endsWith("/");

    // The current selection expressed as workflow input files (extracted so the four selection
    // shapes — whole asset, folder, one file, many files — are verifiable on their own).
    const automationSelection = useMemo(
        () => ({
            databaseId,
            assetId,
            isMultiSelect,
            selectedItems: selectedItems as any[],
            selectedItem: selectedItem as any,
            isFolder: !!isFolder,
            assetVersionId: state.assetVersionId,
        }),
        [
            databaseId,
            assetId,
            isMultiSelect,
            selectedItems,
            selectedItem,
            isFolder,
            state.assetVersionId,
        ]
    );
    const automationInputFiles = useMemo(
        () => deriveAutomationInputFiles(automationSelection),
        [automationSelection]
    );
    const automationDisabled = useMemo(
        () => automationDisabledReason(automationSelection, automationInputFiles),
        [automationSelection, automationInputFiles]
    );

    // Determine if metadata should be shown
    const shouldShowMetadata =
        selectedItem &&
        !isFolder &&
        !isMultiSelect &&
        selectedItem.keyPrefix !== "/" &&
        selectedItem.relativePath !== "/" &&
        selectedItem.level > 0 &&
        (!selectedItem.isArchived || assetArchived);

    // State for modals
    const [createFolderModalVisible, setCreateFolderModalVisible] = useState(false);
    const [isCreatingFolder, setIsCreatingFolder] = useState(false);
    const [createFolderError, setCreateFolderError] = useState("");
    const [downloadError, setDownloadError] = useState<string | null>(null);
    // A download error belongs to the file it was raised for
    useEffect(() => {
        setDownloadError(null);
    }, [selectedItem?.keyPrefix]);
    const [showDeleteModal, setShowDeleteModal] = useState(false);
    const [showMoveFilesModal, setShowMoveFilesModal] = useState(false);
    const [showFileVersionsModal, setShowFileVersionsModal] = useState(false);
    const [showAssetHistoryModal, setShowAssetHistoryModal] = useState(false);
    const [showPreviewModal, setShowPreviewModal] = useState(false);
    const [showFilePreviewModal, setShowFilePreviewModal] = useState(false);
    const [preloadedAssetUrl, setPreloadedAssetUrl] = useState<string | undefined>(undefined);
    const [preloadedFileUrl, setPreloadedFileUrl] = useState<string | undefined>(undefined);
    const [showUnarchiveModal, setShowUnarchiveModal] = useState(false);
    const [showSetPrimaryTypeModal, setShowSetPrimaryTypeModal] = useState(false);
    const [showDeletePreviewModal, setShowDeletePreviewModal] = useState(false);
    const [isPreviewDeleting, setIsPreviewDeleting] = useState(false);
    // A refused or failed preview delete, shown in its dialog with the API's reason.
    const [previewDeleteError, setPreviewDeleteError] = useState<string | null>(null);
    const openDeletePreview = () => {
        setPreviewDeleteError(null);
        setShowDeletePreviewModal(true);
    };
    const [showShareUrlsModal, setShowShareUrlsModal] = useState(false);
    const [showFileViewerModal, setShowFileViewerModal] = useState(false);
    const [modalFiles, setModalFiles] = useState<FileInfo[]>([]);
    // Which surface the viewer modal opens on: the eye opens Visualize, the compare icon Compare.
    const [modalInitialMode, setModalInitialMode] = useState<ViewerMode>("visualize");
    const [showRenameFileModal, setShowRenameFileModal] = useState(false);

    // Helper function to get files for the modal
    const getModalFiles = (): FileInfo[] => {
        console.log(
            "getModalFiles called - isMultiSelect:",
            isMultiSelect,
            "selectedItems:",
            selectedItems,
            "selectedItem:",
            selectedItem
        );

        if (isMultiSelect) {
            // Multi-file mode: transform selected items to FileInfo array
            const files = selectedItems
                .filter((item) => {
                    // Only include files, not folders
                    const itemIsFolder =
                        item.isFolder !== undefined
                            ? item.isFolder
                            : item.subTree.length > 0 || item.keyPrefix.endsWith("/");
                    return !itemIsFolder;
                })
                .map(
                    (item): FileInfo => ({
                        filename: item.name,
                        key: item.relativePath,
                        isDirectory: false,
                        versionId: item.versionId,
                        size: item.size,
                        dateCreatedCurrentVersion: item.dateCreatedCurrentVersion,
                        isArchived: item.isArchived,
                        primaryType: item.primaryType,
                        previewFile: item.previewFile,
                    })
                );
            console.log("Multi-file mode files:", files);
            return files;
        } else {
            // Single file mode: transform selected item to FileInfo array
            if (selectedItem && !isFolder) {
                const files = [
                    {
                        filename: selectedItem.name,
                        key: selectedItem.relativePath,
                        isDirectory: false,
                        versionId: selectedItem.versionId,
                        size: selectedItem.size,
                        dateCreatedCurrentVersion: selectedItem.dateCreatedCurrentVersion,
                        isArchived: selectedItem.isArchived,
                        primaryType: selectedItem.primaryType,
                        previewFile: selectedItem.previewFile,
                    },
                ];
                console.log("Single file mode files:", files);
                return files;
            }
            console.log("No files to return");
            return [];
        }
    };

    // Add handler for file viewer modal with debugging
    const handleFileViewerModal = (initialMode: ViewerMode = "visualize") => {
        console.log("handleFileViewerModal called - current state:", {
            isMultiSelect,
            selectedItems: selectedItems.length,
            selectedItem: selectedItem?.name,
            showFileViewerModal,
            initialMode,
        });

        // Capture the files at the moment the button is clicked
        const files = getModalFiles();
        console.log("Captured files for modal:", files);
        setModalFiles(files);
        setModalInitialMode(initialMode);
        setShowFileViewerModal(true);
    };

    if (!selectedItem) {
        return (
            <>
                {/* File Viewer Modal - Available for both single and multi-select modes */}
                <FileViewerModal
                    visible={showFileViewerModal}
                    onDismiss={() => {
                        setShowFileViewerModal(false);
                        setModalFiles([]); // Clear modal files when dismissed
                    }}
                    files={modalFiles}
                    databaseId={databaseId!}
                    assetId={assetId!}
                    assetVersionId={state.assetVersionId}
                />
                <Box textAlign="center" padding="xl">
                    <div>Select a file or folder to view details</div>
                </Box>
            </>
        );
    }

    // Helper function for multi-file view
    const handleMultiFileView = () => {
        // Filter selected items to only include viewable files (not folders)
        const viewableFiles = selectedItems.filter((item) => {
            const itemIsFolder =
                item.isFolder !== undefined
                    ? item.isFolder
                    : item.subTree.length > 0 || item.keyPrefix.endsWith("/");
            return !itemIsFolder;
        });

        navigate(`/databases/${databaseId}/assets/${encodeURIComponent(String(assetId))}/file`, {
            state: {
                assetVersionId: state.assetVersionId,
                files: viewableFiles.map((file) => ({
                    filename: file.name,
                    key: file.relativePath,
                    isDirectory: false,
                    versionId: state.assetVersionId ? undefined : file.versionId,
                    assetVersionId: state.assetVersionId,
                    size: file.size,
                    dateCreatedCurrentVersion: file.dateCreatedCurrentVersion,
                    isArchived: file.isArchived,
                    primaryType: file.primaryType,
                    previewFile: file.previewFile,
                })),
            },
        });
    };

    // Helper function for multi-file download
    const handleMultiFileDownload = () => {
        // Filter selected items to only include files (not folders)
        const downloadableFiles = selectedItems.filter((item) => {
            const itemIsFolder =
                item.isFolder !== undefined
                    ? item.isFolder
                    : item.subTree.length > 0 || item.keyPrefix.endsWith("/");
            return !itemIsFolder;
        });

        // Navigate to download page with selected files
        navigate(
            `/databases/${databaseId}/assets/${encodeURIComponent(String(assetId))}/download`,
            {
                state: {
                    fileTree: {
                        name: "Selected Files",
                        displayName: "Selected Files",
                        relativePath: "/",
                        keyPrefix: "/",
                        level: 0,
                        expanded: true,
                        subTree: downloadableFiles,
                    },
                    assetVersionId: state.assetVersionId,
                },
            }
        );
    };

    // Multi-selection display
    if (isMultiSelect) {
        // Check if any selected items are folders
        const hasSelectedFolders = selectedItems.some((item) => {
            const itemIsFolder =
                item.isFolder !== undefined
                    ? item.isFolder
                    : item.subTree.length > 0 || item.keyPrefix.endsWith("/");
            return itemIsFolder;
        });

        // Only show delete button if no folders are selected
        const canDelete = !hasSelectedFolders;

        return (
            <>
                {/* File Viewer Modal - Available for both single and multi-select modes */}
                <FileViewerModal
                    visible={showFileViewerModal}
                    onDismiss={() => {
                        setShowFileViewerModal(false);
                        setModalFiles([]); // Clear modal files when dismissed
                    }}
                    files={modalFiles}
                    databaseId={databaseId!}
                    assetId={assetId!}
                    assetVersionId={state.assetVersionId}
                    initialMode={modalInitialMode}
                />
                {zipModal}

                <div className="file-info-panel">
                    {loadErrorAlert}
                    <AssetDeleteModal
                        visible={showDeleteModal}
                        onDismiss={() => setShowDeleteModal(false)}
                        mode="file"
                        selectedFiles={selectedItems}
                        databaseId={databaseId}
                        assetId={assetId}
                        forceDeleteMode={
                            selectedItems.every((item) => item.isArchived) || !canArchiveFiles
                        }
                        canPermanentlyDelete={canPermanentlyDeleteFiles}
                        onSuccess={(operation) => {
                            setShowDeleteModal(false);
                            // Clear selection first, then refresh file list
                            dispatch({ type: "CLEAR_SELECTION", payload: null });
                            dispatch({ type: "REFRESH_FILES", payload: null });
                        }}
                    />

                    <UnarchiveFileModal
                        visible={showUnarchiveModal}
                        onDismiss={() => setShowUnarchiveModal(false)}
                        selectedFiles={selectedItems}
                        databaseId={databaseId}
                        assetId={assetId}
                        onSuccess={() => {
                            setShowUnarchiveModal(false);
                            // Clear selection first, then refresh file list
                            dispatch({ type: "CLEAR_SELECTION", payload: null });
                            dispatch({ type: "REFRESH_FILES", payload: null });
                        }}
                    />

                    <MoveFilesModal
                        visible={showMoveFilesModal}
                        onDismiss={() => setShowMoveFilesModal(false)}
                        canMove={canMoveFiles}
                        canCopy={canCopyFiles}
                        selectedFiles={selectedItems.filter((item) => {
                            // Only include files, not folders
                            const itemIsFolder =
                                item.isFolder !== undefined
                                    ? item.isFolder
                                    : item.subTree.length > 0 || item.keyPrefix.endsWith("/");
                            return !itemIsFolder;
                        })}
                        currentAssetId={assetId!}
                        databaseId={databaseId!}
                        fileTreeData={state.fileTree}
                        onSuccess={(operation, results) => {
                            setShowMoveFilesModal(false);
                            // Clear selection first, then refresh file list
                            dispatch({ type: "CLEAR_SELECTION", payload: null });
                            dispatch({ type: "REFRESH_FILES", payload: null });
                        }}
                    />

                    <SetPrimaryTypeModal
                        visible={showSetPrimaryTypeModal}
                        onDismiss={() => setShowSetPrimaryTypeModal(false)}
                        selectedFiles={selectedItems.filter((item) => !item.isFolder)}
                        databaseId={databaseId!}
                        assetId={assetId!}
                        onSuccess={() => {
                            setShowSetPrimaryTypeModal(false);
                            // Refresh file list (keep selection for Set Primary Type)
                            dispatch({ type: "REFRESH_FILES", payload: null });
                        }}
                    />

                    <ShareUrlsModal
                        visible={showShareUrlsModal}
                        onDismiss={() => setShowShareUrlsModal(false)}
                        selectedFiles={selectedItems.filter((item) => !item.isFolder)}
                        databaseId={databaseId!}
                        assetId={assetId!}
                        assetVersionId={state.assetVersionId}
                    />

                    <div className="file-info-header">
                        <div className="file-info-title">
                            <Header variant="h3">{selectedItems.length} files selected</Header>
                        </div>
                        <div className="file-actions">
                            <SpaceBetween direction="horizontal" size="xs">
                                {/* A selection with folders has no per-file actions, but it can
                                    still be archived as one zip download. */}
                                {hasSelectedFolders && offerZipDownload && (
                                    <ButtonDropdown
                                        items={[zipMenuItem()]}
                                        onItemClick={({ detail }) => {
                                            if (detail.id === "download-zip") {
                                                openZipDownload(selectedItems);
                                            }
                                        }}
                                    >
                                        Export
                                    </ButtonDropdown>
                                )}
                                {!hasSelectedFolders && (
                                    <>
                                        {/* Check if all files are archived */}
                                        {selectedItems.every((item) => item.isArchived) ? (
                                            !state.readOnly ? (
                                                <>
                                                    <Button
                                                        iconName="refresh"
                                                        onClick={() => setShowUnarchiveModal(true)}
                                                        disabled={!!unarchiveDisabledReason}
                                                        disabledReason={unarchiveDisabledReason}
                                                    >
                                                        Unarchive Files
                                                    </Button>
                                                    <Button
                                                        iconName="remove"
                                                        onClick={() => setShowDeleteModal(true)}
                                                        disabled={!!permanentDeleteDisabledReason}
                                                        disabledReason={
                                                            permanentDeleteDisabledReason
                                                        }
                                                    >
                                                        Permanently Delete Files
                                                    </Button>
                                                </>
                                            ) : null
                                        ) : selectedItems.some((item) => item.isArchived) ? (
                                            // Mix of archived and non-archived files - don't show any buttons
                                            <Box padding="s">
                                                <div>
                                                    Selection contains both archived and
                                                    non-archived files
                                                </div>
                                            </Box>
                                        ) : (
                                            // All files are non-archived
                                            <>
                                                {!state.readOnly && (
                                                    <ButtonDropdown
                                                        items={[
                                                            {
                                                                id: "set-primary",
                                                                text: "Set Primary Type",
                                                                iconName: "settings",
                                                            },
                                                            {
                                                                id: "move-copy",
                                                                text: "Move/Copy Files",
                                                                iconName: "copy",
                                                                disabled: !!moveCopyDisabledReason,
                                                                disabledReason:
                                                                    moveCopyDisabledReason,
                                                            },
                                                            {
                                                                id: "delete",
                                                                text: "Delete Files",
                                                                iconName: "remove",
                                                                disabled:
                                                                    !canDelete ||
                                                                    !!archiveDisabledReason,
                                                                disabledReason:
                                                                    archiveDisabledReason,
                                                            },
                                                        ]}
                                                        onItemClick={({ detail }) => {
                                                            switch (detail.id) {
                                                                case "delete":
                                                                    setShowDeleteModal(true);
                                                                    break;
                                                                case "move-copy":
                                                                    setShowMoveFilesModal(true);
                                                                    break;
                                                                case "set-primary":
                                                                    setShowSetPrimaryTypeModal(
                                                                        true
                                                                    );
                                                                    break;
                                                            }
                                                        }}
                                                    >
                                                        File Operations
                                                    </ButtonDropdown>
                                                )}

                                                {/* Automation sits immediately LEFT of Export (multi-file selection). */}
                                                <AutomationActions
                                                    databaseId={databaseId!}
                                                    assetId={assetId!}
                                                    inputFiles={automationInputFiles}
                                                    disabledReason={
                                                        assetArchived
                                                            ? ARCHIVED_WRITE_REASON
                                                            : automationDisabled
                                                    }
                                                />

                                                {!transfersUnavailable && (
                                                    <ButtonDropdown
                                                        items={[
                                                            {
                                                                id: "download",
                                                                text: "Download Files",
                                                                iconName: "download",
                                                            },
                                                            ...(offerZipDownload
                                                                ? [zipMenuItem()]
                                                                : []),
                                                            {
                                                                id: "share",
                                                                text: "Share File(s) URL",
                                                                iconName: "share",
                                                            },
                                                        ]}
                                                        onItemClick={({ detail }) => {
                                                            switch (detail.id) {
                                                                case "download":
                                                                    handleMultiFileDownload();
                                                                    break;
                                                                case "download-zip":
                                                                    openZipDownload(selectedItems);
                                                                    break;
                                                                case "share":
                                                                    setShowShareUrlsModal(true);
                                                                    break;
                                                            }
                                                        }}
                                                    >
                                                        Export
                                                    </ButtonDropdown>
                                                )}

                                                {/* Offered only when a visualize viewer renders every selected file together,
                                                    the rule the eye icon below follows. The multi-file page has that viewer
                                                    as its one tab's whole content, so without one it opens on "No compatible
                                                    multi-file viewers found" (#2232). It waits for the registry, which reports
                                                    nothing as viewable until it has initialized. */}
                                                {!transfersUnavailable &&
                                                    viewerRegistryReady &&
                                                    areFilenamesViewableTogether(
                                                        selectedItems.map((item) => item.name)
                                                    ) && (
                                                        <Button
                                                            iconName="external"
                                                            variant={"primary"}
                                                            onClick={handleMultiFileView}
                                                        >
                                                            {`View ${Synonyms.Asset} Files`}
                                                        </Button>
                                                    )}
                                            </>
                                        )}
                                    </>
                                )}
                            </SpaceBetween>
                        </div>
                    </div>

                    <div className="multi-select-info">
                        {zipCreatedAlert}
                        {/* Viewer entry points for the multi-file selection. Each is gated by ITS OWN
                            path: the eye needs ONE visualize viewer that renders every selected file
                            (never a compare-only one), the compare icon needs ONE compare viewer that
                            admits the selection's count, shape and types. A viewer covering only part
                            of a mixed selection would open and then fail on the files it cannot read. */}
                        {!hasSelectedFolders &&
                            !transfersUnavailable &&
                            viewerRegistryReady &&
                            (() => {
                                const names = selectedItems.map((i: any) => i.name);
                                const canVisualize = areFilenamesViewableTogether(names);
                                const canCompare = areFilesComparableTogether(
                                    selectedItems.map((i: any) => ({
                                        filename: i.name,
                                        key: i.relativePath,
                                        assetId: assetId || undefined,
                                        databaseId: databaseId || undefined,
                                    }))
                                );
                                if (!canVisualize && !canCompare) return null;
                                return (
                                    <div className="file-info-item">
                                        <div className="file-info-label">File Viewer:</div>
                                        <div className="file-info-value">
                                            {canVisualize && (
                                                <span title="Visualize Selected Files">
                                                    <Button
                                                        variant="icon"
                                                        iconSvg={EYE_ICON_SVG}
                                                        ariaLabel="Visualize Selected Files"
                                                        onClick={() =>
                                                            handleFileViewerModal("visualize")
                                                        }
                                                    />
                                                </span>
                                            )}
                                            {canCompare && (
                                                <span title="Compare Selected Files">
                                                    <Button
                                                        variant="icon"
                                                        iconName="copy"
                                                        ariaLabel="Compare Selected Files"
                                                        onClick={() =>
                                                            handleFileViewerModal("compare")
                                                        }
                                                    />
                                                </span>
                                            )}
                                        </div>
                                    </div>
                                );
                            })()}

                        <div className="selected-files-list">
                            {selectedItems.map((item) => (
                                <div key={item.keyPrefix} className="selected-file-item">
                                    <span className="selected-file-icon">
                                        {item.isFolder !== undefined ? (
                                            item.isFolder
                                        ) : item.subTree.length > 0 ||
                                          item.keyPrefix.endsWith("/") ? (
                                            <Icon name="folder" />
                                        ) : (
                                            <Icon name="file" />
                                        )}
                                    </span>
                                    <span className="selected-file-path">{item.relativePath}</span>
                                </div>
                            ))}
                        </div>
                    </div>
                </div>
            </>
        );
    }

    // Single selection display (existing functionality)
    const handleDownload = async () => {
        setDownloadError(null);
        const result = await downloadFile(
            state.assetId,
            state.databaseId,
            selectedItem.relativePath,
            selectedItem.versionId || "",
            state.assetVersionId
        );
        if (!result.ok) {
            setDownloadError(
                result.status
                    ? `Download failed (${result.status}): ${result.message}`
                    : `Download failed: ${result.message}`
            );
        }
    };

    const handleUpload = () => {
        navigate(`/databases/${databaseId}/assets/${encodeURIComponent(String(assetId))}/uploads`, {
            state: {
                fileTree: selectedItem,
                isNewFiles: true,
                assetDetailState: assetDetailState,
            },
        });
    };

    // Get folder name for upload button
    const folderName = selectedItem.name;

    const handleView = () => {
        // Encode the file's path in the asset for the URL (for bookmarking/sharing). It keeps its
        // leading "/", so the API reads it as a path in the asset, never as one of the asset's keys:
        // "/A1/cloud.las" in an asset stored at "A1/" is the file in the subfolder "A1/" (#1943)
        const encodedPath = encodeURIComponent(selectedItem.relativePath);

        // Build URL with version query parameter — assetVersionId takes priority
        let url = `/databases/${databaseId}/assets/${encodeURIComponent(
            String(assetId)
        )}/file/${encodedPath}`;
        if (state.assetVersionId) {
            url += `?assetVersion=${encodeURIComponent(state.assetVersionId)}`;
        } else if (selectedItem.versionId) {
            url += `?version=${encodeURIComponent(selectedItem.versionId)}`;
        }

        navigate(url, {
            state: {
                filename: selectedItem.name,
                key: selectedItem.relativePath,
                isDirectory: isFolder,
                size: selectedItem.size,
                dateCreatedCurrentVersion: selectedItem.dateCreatedCurrentVersion,
                versionId: state.assetVersionId ? undefined : selectedItem.versionId,
                assetVersionId: state.assetVersionId,
                isArchived: selectedItem.isArchived,
                primaryType: selectedItem.primaryType,
                previewFile: selectedItem.previewFile,
            },
        });
    };

    // Handle create folder
    const handleCreateFolder = async (newFolderName: string) => {
        setIsCreatingFolder(true);
        setCreateFolderError("");

        try {
            // Construct the relative path for the new folder
            let relativeKey;

            // If we're at the root level. The path keeps its leading "/", so the API reads it as a
            // path in the asset: a folder named like the asset's location ("A1/" in an asset stored
            // at "A1/") is the new folder "A1/A1/", never the asset's own folder (#1943)
            if (selectedItem.relativePath === "/") {
                relativeKey = `/${newFolderName}/`;
            } else {
                // If we're in a subfolder, use the selected item's relativePath
                // Make sure it ends with a slash
                const basePath = selectedItem.relativePath.endsWith("/")
                    ? selectedItem.relativePath
                    : `${selectedItem.relativePath}/`;

                relativeKey = `${basePath}${newFolderName}/`;
            }

            // Call the API to create the folder. It resolves [true, message] on success,
            // [false, message] for a rejected request and false for an empty reply.
            const result = await createFolder({
                databaseId,
                assetId,
                relativeKey,
            });

            if (Array.isArray(result) && result[0] === true) {
                // Refresh the file list
                dispatch({
                    type: "REFRESH_FILES",
                    payload: null,
                });

                // Close the modal
                setCreateFolderModalVisible(false);
            } else {
                const reason = (Array.isArray(result) && result[1]) || "Unknown error";
                console.error("Failed to create folder:", reason);
                setCreateFolderError(`Failed to create folder: ${reason}`);
            }
        } catch (error: any) {
            console.error("Error creating folder:", error);
            setCreateFolderError(`Failed to create folder: ${error?.message || "Unknown error"}`);
        } finally {
            setIsCreatingFolder(false);
        }
    };

    return (
        <>
            {/* File Viewer Modal - Available for both single and multi-select modes */}
            <FileViewerModal
                visible={showFileViewerModal}
                onDismiss={() => {
                    setShowFileViewerModal(false);
                    setModalFiles([]); // Clear modal files when dismissed
                }}
                files={modalFiles}
                databaseId={databaseId!}
                assetId={assetId!}
                assetVersionId={state.assetVersionId}
                initialMode={modalInitialMode}
            />
            {zipModal}

            <div className="file-info-panel">
                {loadErrorAlert}
                <CreateFolderModal
                    visible={createFolderModalVisible}
                    onDismiss={() => setCreateFolderModalVisible(false)}
                    onSubmit={handleCreateFolder}
                    parentFolder={folderName}
                    isLoading={isCreatingFolder}
                    submitError={createFolderError}
                />

                <AssetDeleteModal
                    visible={showDeleteModal}
                    onDismiss={() => setShowDeleteModal(false)}
                    mode="file"
                    selectedFiles={selectedItem ? [selectedItem] : []}
                    databaseId={databaseId}
                    assetId={assetId}
                    forceDeleteMode={selectedItem?.isArchived || !canArchiveFiles}
                    canPermanentlyDelete={canPermanentlyDeleteFiles}
                    onSuccess={(operation) => {
                        setShowDeleteModal(false);
                        // Clear selection first, then refresh file list
                        dispatch({ type: "CLEAR_SELECTION", payload: null });
                        dispatch({ type: "REFRESH_FILES", payload: null });
                    }}
                />

                <MoveFilesModal
                    visible={showMoveFilesModal}
                    onDismiss={() => setShowMoveFilesModal(false)}
                    canMove={canMoveFiles}
                    canCopy={canCopyFiles}
                    selectedFiles={selectedItem && !isFolder ? [selectedItem] : []}
                    currentAssetId={assetId!}
                    databaseId={databaseId!}
                    fileTreeData={state.fileTree}
                    onSuccess={(operation, results) => {
                        setShowMoveFilesModal(false);
                        // Clear selection first, then refresh file list
                        dispatch({ type: "CLEAR_SELECTION", payload: null });
                        dispatch({ type: "REFRESH_FILES", payload: null });
                    }}
                />

                <UnarchiveFileModal
                    visible={showUnarchiveModal}
                    onDismiss={() => setShowUnarchiveModal(false)}
                    selectedFiles={selectedItem ? [selectedItem] : []}
                    databaseId={databaseId}
                    assetId={assetId}
                    onSuccess={() => {
                        setShowUnarchiveModal(false);
                        // Clear selection first, then refresh file list
                        dispatch({ type: "CLEAR_SELECTION", payload: null });
                        dispatch({ type: "REFRESH_FILES", payload: null });
                    }}
                />

                <RenameFileModal
                    visible={showRenameFileModal}
                    onDismiss={() => setShowRenameFileModal(false)}
                    selectedFile={selectedItem}
                    databaseId={databaseId!}
                    assetId={assetId!}
                    onSuccess={() => {
                        setShowRenameFileModal(false);
                        // Clear selection first, then refresh file list
                        dispatch({ type: "CLEAR_SELECTION", payload: null });
                        dispatch({ type: "REFRESH_FILES", payload: null });
                    }}
                />

                <ShareUrlsModal
                    visible={showShareUrlsModal}
                    onDismiss={() => setShowShareUrlsModal(false)}
                    selectedFiles={selectedItem ? [selectedItem] : []}
                    databaseId={databaseId!}
                    assetId={assetId!}
                    assetVersionId={state.assetVersionId}
                />

                {/* Delete Preview Modal */}
                <Modal
                    visible={showDeletePreviewModal}
                    onDismiss={() => setShowDeletePreviewModal(false)}
                    header="Delete Preview File"
                    footer={
                        <Box float="right">
                            <SpaceBetween direction="horizontal" size="xs">
                                <Button
                                    variant="link"
                                    onClick={() => setShowDeletePreviewModal(false)}
                                    disabled={isPreviewDeleting}
                                >
                                    Cancel
                                </Button>
                                <Button
                                    variant="primary"
                                    onClick={async () => {
                                        setIsPreviewDeleting(true);
                                        try {
                                            if (
                                                selectedItem.relativePath === "/" &&
                                                selectedItem.level === 0
                                            ) {
                                                // Asset preview deletion
                                                await deleteAssetPreview(databaseId!, assetId!);

                                                // Refresh the whole ViewAsset page for asset preview deletion
                                                window.location.reload();
                                            } else {
                                                // File preview deletion
                                                await archiveFile(databaseId!, assetId!, {
                                                    filePath: selectedItem.previewFile!,
                                                });

                                                // Refresh file list
                                                dispatch({ type: "REFRESH_FILES", payload: null });
                                            }
                                            setShowDeletePreviewModal(false);
                                        } catch (error: any) {
                                            console.log("Error deleting preview:", error);
                                            setPreviewDeleteError(
                                                `Delete failed: ${
                                                    error?.message || "Unknown error"
                                                }`
                                            );
                                        } finally {
                                            setIsPreviewDeleting(false);
                                        }
                                    }}
                                    loading={isPreviewDeleting}
                                >
                                    Delete
                                </Button>
                            </SpaceBetween>
                        </Box>
                    }
                >
                    <SpaceBetween size="s">
                        {previewDeleteError && (
                            <Alert
                                type="error"
                                dismissible
                                dismissAriaLabel="Dismiss delete error"
                                onDismiss={() => setPreviewDeleteError(null)}
                                statusIconAriaLabel="Error"
                            >
                                {previewDeleteError}
                            </Alert>
                        )}
                        <p>
                            {selectedItem.relativePath === "/" && selectedItem.level === 0
                                ? `Are you sure you want to delete the ${Synonyms.asset}'s preview? This action cannot be undone.`
                                : "Are you sure you want to delete this preview file? The preview file is archived and can be restored."}
                        </p>
                    </SpaceBetween>
                </Modal>

                {/* Asset Preview Modal */}
                <PreviewModal
                    visible={showPreviewModal}
                    onDismiss={() => setShowPreviewModal(false)}
                    assetId={assetId || ""}
                    databaseId={databaseId || ""}
                    previewKey={asset?.previewLocation?.Key}
                    preloadedUrl={preloadedAssetUrl}
                />

                {/* File Preview Modal */}
                <PreviewModal
                    visible={showFilePreviewModal}
                    onDismiss={() => setShowFilePreviewModal(false)}
                    assetId={assetId || ""}
                    databaseId={databaseId || ""}
                    previewKey={selectedItem?.previewFile || selectedItem?.relativePath}
                    isFilePreview={true}
                    preloadedUrl={preloadedFileUrl}
                />

                {/* File Versions Modal - only show for files, not folders */}
                {!isFolder && selectedItem.versionId && (
                    <FileVersionsModal
                        visible={showFileVersionsModal}
                        onDismiss={() => setShowFileVersionsModal(false)}
                        databaseId={databaseId!}
                        assetId={assetId!}
                        filePath={selectedItem.relativePath}
                        linkFilePath={selectedItem.relativePath}
                        fileName={selectedItem.name}
                        currentVersionId={selectedItem.versionId}
                        isDistributable={asset?.assetId ? !isNotDistributable : undefined}
                        onVersionRevert={() => {
                            // Refresh file list after successful revert
                            dispatch({ type: "REFRESH_FILES", payload: null });
                        }}
                        assetVersionId={state.assetVersionId}
                    />
                )}

                {/* Asset History Modal - asset root node only */}
                <AssetHistoryModal
                    visible={showAssetHistoryModal}
                    onDismiss={() => setShowAssetHistoryModal(false)}
                    databaseId={databaseId!}
                    assetId={assetId!}
                    assetName={asset?.assetName}
                />

                {/* Set Primary Type Modal */}
                <SetPrimaryTypeModal
                    visible={showSetPrimaryTypeModal}
                    onDismiss={() => setShowSetPrimaryTypeModal(false)}
                    selectedFiles={
                        isMultiSelect
                            ? selectedItems.filter((item) => !item.isFolder)
                            : selectedItem && !isFolder
                            ? [selectedItem]
                            : []
                    }
                    databaseId={databaseId!}
                    assetId={assetId!}
                    onSuccess={() => {
                        setShowSetPrimaryTypeModal(false);
                        // Refresh file list (keep selection for Set Primary Type)
                        dispatch({ type: "REFRESH_FILES", payload: null });
                    }}
                />

                <div className="file-info-header">
                    <div className="file-info-title">
                        {selectedItem.isArchived && (
                            <div className="archived-file-label">ARCHIVED</div>
                        )}
                        <Header variant="h3">{selectedItem.displayName}</Header>
                    </div>
                    <div className="file-actions">
                        {isFolder ? (
                            <SpaceBetween direction="horizontal" size="xs">
                                {/* Show operations dropdown for all folders, with different options based on level */}
                                {!state.readOnly && (
                                    <ButtonDropdown
                                        items={
                                            selectedItem.relativePath === "/" &&
                                            selectedItem.level === 0
                                                ? [
                                                      {
                                                          id: "create-subfolder",
                                                          text: "Create Sub-Folder",
                                                          iconName: "folder",
                                                          disabled: !!createFolderDisabledReason,
                                                          disabledReason:
                                                              createFolderDisabledReason,
                                                      },
                                                  ]
                                                : [
                                                      {
                                                          id: "create-subfolder",
                                                          text: "Create Sub-Folder",
                                                          iconName: "folder",
                                                          disabled: !!createFolderDisabledReason,
                                                          disabledReason:
                                                              createFolderDisabledReason,
                                                      },
                                                      {
                                                          id: "delete-folder",
                                                          text: "Delete Folder",
                                                          iconName: "remove",
                                                          disabled: !!deleteFolderDisabledReason,
                                                          disabledReason:
                                                              deleteFolderDisabledReason,
                                                      },
                                                  ]
                                        }
                                        onItemClick={({ detail }) => {
                                            switch (detail.id) {
                                                case "delete-folder":
                                                    setShowDeleteModal(true);
                                                    break;
                                                case "create-subfolder":
                                                    setCreateFolderError("");
                                                    setCreateFolderModalVisible(true);
                                                    break;
                                            }
                                        }}
                                    >
                                        {selectedItem.relativePath === "/" &&
                                        selectedItem.level === 0
                                            ? `${Synonyms.Asset} Operations`
                                            : "Folder Operations"}
                                    </ButtonDropdown>
                                )}

                                {/* Automation sits immediately LEFT of Export (folder selection). */}
                                <AutomationActions
                                    databaseId={databaseId!}
                                    assetId={assetId!}
                                    inputFiles={automationInputFiles}
                                    disabledReason={
                                        assetArchived ? ARCHIVED_WRITE_REASON : automationDisabled
                                    }
                                />

                                {!transfersUnavailable && (
                                    <ButtonDropdown
                                        items={[
                                            {
                                                id: "download-folder",
                                                text: "Download Folder",
                                                iconName: "download",
                                                disabled: !hasFolderContent(selectedItem),
                                            },
                                            ...(offerZipDownload
                                                ? [
                                                      zipMenuItem(
                                                          hasFolderContent(selectedItem)
                                                              ? undefined
                                                              : "This folder has no files."
                                                      ),
                                                  ]
                                                : []),
                                            {
                                                id: "share-folder",
                                                text: "Share Files URL",
                                                iconName: "share",
                                                disabled: !hasFolderContent(selectedItem),
                                            },
                                        ]}
                                        onItemClick={({ detail }) => {
                                            if (detail.id === "download-zip") {
                                                openZipDownload([selectedItem]);
                                            } else if (detail.id === "download-folder") {
                                                navigate(
                                                    `/databases/${databaseId}/assets/${encodeURIComponent(
                                                        String(assetId)
                                                    )}/download`,
                                                    {
                                                        state: {
                                                            fileTree: selectedItem,
                                                            assetVersionId: state.assetVersionId,
                                                        },
                                                    }
                                                );
                                            } else if (detail.id === "share-folder") {
                                                setShowShareUrlsModal(true);
                                            }
                                        }}
                                    >
                                        Export
                                    </ButtonDropdown>
                                )}

                                {!state.readOnly && (
                                    <Button
                                        iconName="upload"
                                        variant={"primary"}
                                        onClick={handleUpload}
                                        disabled={!!uploadDisabledReason}
                                        disabledReason={uploadDisabledReason}
                                    >
                                        Upload Files
                                    </Button>
                                )}
                            </SpaceBetween>
                        ) : (
                            <SpaceBetween direction="horizontal" size="xs">
                                {selectedItem.isPermanentlyDeleted ? null : selectedItem.isArchived ? (
                                    !state.readOnly ? (
                                        <>
                                            <Button
                                                iconName="refresh"
                                                onClick={() => setShowUnarchiveModal(true)}
                                                disabled={!!unarchiveDisabledReason}
                                                disabledReason={unarchiveDisabledReason}
                                            >
                                                Unarchive File
                                            </Button>
                                            <Button
                                                iconName="remove"
                                                onClick={() => setShowDeleteModal(true)}
                                                disabled={!!permanentDeleteDisabledReason}
                                                disabledReason={permanentDeleteDisabledReason}
                                            >
                                                Permanently Delete File
                                            </Button>
                                        </>
                                    ) : null
                                ) : (
                                    <>
                                        {!state.readOnly && (
                                            <ButtonDropdown
                                                items={[
                                                    {
                                                        id: "set-primary",
                                                        text: "Set Primary Type",
                                                        iconName: "settings",
                                                    },
                                                    {
                                                        id: "rename",
                                                        text: "Rename File",
                                                        iconName: "edit",
                                                        disabled: !!renameDisabledReason,
                                                        disabledReason: renameDisabledReason,
                                                    },
                                                    {
                                                        id: "move-copy",
                                                        text: "Move/Copy File",
                                                        iconName: "copy",
                                                        disabled: !!moveCopyDisabledReason,
                                                        disabledReason: moveCopyDisabledReason,
                                                    },
                                                    {
                                                        id: "delete",
                                                        text: "Delete File",
                                                        iconName: "remove",
                                                        disabled: !!archiveDisabledReason,
                                                        disabledReason: archiveDisabledReason,
                                                    },
                                                ]}
                                                onItemClick={({ detail }) => {
                                                    switch (detail.id) {
                                                        case "delete":
                                                            setShowDeleteModal(true);
                                                            break;
                                                        case "move-copy":
                                                            setShowMoveFilesModal(true);
                                                            break;
                                                        case "set-primary":
                                                            setShowSetPrimaryTypeModal(true);
                                                            break;
                                                        case "rename":
                                                            setShowRenameFileModal(true);
                                                            break;
                                                    }
                                                }}
                                            >
                                                File Operations
                                            </ButtonDropdown>
                                        )}

                                        {/* Automation sits immediately LEFT of Export (single-file selection). */}
                                        <AutomationActions
                                            databaseId={databaseId!}
                                            assetId={assetId!}
                                            inputFiles={automationInputFiles}
                                            disabledReason={
                                                assetArchived
                                                    ? ARCHIVED_WRITE_REASON
                                                    : automationDisabled
                                            }
                                        />

                                        {!transfersUnavailable && (
                                            <ButtonDropdown
                                                items={[
                                                    {
                                                        id: "download",
                                                        text: "Download File",
                                                        iconName: "download",
                                                    },
                                                    ...(offerZipDownload ? [zipMenuItem()] : []),
                                                    {
                                                        id: "share",
                                                        text: "Share File URL",
                                                        iconName: "share",
                                                    },
                                                ]}
                                                onItemClick={({ detail }) => {
                                                    switch (detail.id) {
                                                        case "download":
                                                            handleDownload();
                                                            break;
                                                        case "download-zip":
                                                            openZipDownload([selectedItem]);
                                                            break;
                                                        case "share":
                                                            setShowShareUrlsModal(true);
                                                            break;
                                                    }
                                                }}
                                            >
                                                Export
                                            </ButtonDropdown>
                                        )}

                                        {!transfersUnavailable && (
                                            <Button
                                                iconName="external"
                                                variant={"primary"}
                                                onClick={handleView}
                                            >
                                                View File
                                            </Button>
                                        )}
                                    </>
                                )}
                            </SpaceBetween>
                        )}
                    </div>
                </div>

                <div
                    className={`file-info-body${
                        shouldShowMetadata ? " file-info-body--with-metadata" : ""
                    }`}
                >
                    <div className="file-info-content">
                        {zipCreatedAlert}
                        {downloadError && (
                            <Alert
                                type="error"
                                dismissible
                                dismissAriaLabel="Dismiss download error"
                                onDismiss={() => setDownloadError(null)}
                                statusIconAriaLabel="Error"
                            >
                                {downloadError}
                            </Alert>
                        )}

                        {/* A gap below the notice, so it does not abut the Name row. */}
                        {assetArchived && !selectedItem.isPermanentlyDeleted && (
                            <Box margin={{ bottom: "s" }}>
                                <Alert type="info" statusIconAriaLabel="Info">
                                    {ARCHIVED_TRANSFER_REASON}
                                </Alert>
                            </Box>
                        )}

                        {selectedItem.isPermanentlyDeleted && (
                            <Alert type="error" statusIconAriaLabel="Error">
                                This file has been permanently deleted. All S3 versions have been
                                removed and the file is no longer available for download, viewing,
                                or recovery.
                            </Alert>
                        )}

                        <div className="file-info-item">
                            <div className="file-info-label">Name:</div>
                            <div className="file-info-value">
                                {selectedItem.name}
                                {/* Eye icon rather than a "(Viewer Popup)" text link, matching the
                                    file-search table, and hidden when no enabled viewer can render
                                    this extension — the control previously appeared for every file
                                    and opened a viewer that had nothing to show. */}
                                {!isFolder &&
                                    selectedItem.level > 0 &&
                                    !selectedItem.isPermanentlyDeleted &&
                                    !transfersUnavailable &&
                                    viewerRegistryReady &&
                                    isViewableFilename(selectedItem.name) && (
                                        <span
                                            style={{ marginLeft: "8px" }}
                                            title={`Visualize File ${selectedItem.name}`}
                                        >
                                            <Button
                                                variant="icon"
                                                iconSvg={EYE_ICON_SVG}
                                                ariaLabel={`Visualize File ${selectedItem.name}`}
                                                onClick={() => handleFileViewerModal("visualize")}
                                            />
                                        </span>
                                    )}
                            </div>
                        </div>

                        <div className="file-info-item">
                            <div className="file-info-label">Path:</div>
                            <div className="file-info-value">{selectedItem.relativePath}</div>
                        </div>

                        <div className="file-info-item">
                            <div className="file-info-label">Type:</div>
                            <div className="file-info-value">
                                {selectedItem.relativePath === "/" && selectedItem.level === 0
                                    ? Synonyms.Asset
                                    : isFolder
                                    ? "Folder"
                                    : "File"}
                                {selectedItem.relativePath === "/" && selectedItem.level === 0 && (
                                    <span style={{ marginLeft: "8px" }}>
                                        <Link
                                            onFollow={() => setShowAssetHistoryModal(true)}
                                            fontSize="body-s"
                                        >
                                            (history)
                                        </Link>
                                    </span>
                                )}
                            </div>
                        </div>

                        {/* Show S3 Bucket only for the top-level Asset Node */}
                        {selectedItem.relativePath === "/" &&
                            selectedItem.level === 0 &&
                            asset?.bucketName && (
                                <div className="file-info-item">
                                    <div className="file-info-label">S3 Bucket:</div>
                                    <div className="file-info-value">{asset.bucketName}</div>
                                </div>
                            )}

                        {/* Show Total Asset Size for the top-level Asset Node */}
                        {selectedItem.relativePath === "/" && selectedItem.level === 0 && (
                            <div className="file-info-item">
                                <div className="file-info-label">{`Total ${Synonyms.Asset} Size:`}</div>
                                <div className="file-info-value">
                                    {formatFileSize(state.totalAssetSize)}
                                </div>
                            </div>
                        )}

                        {/* Show preview thumbnail for the top-level Asset Node */}
                        {selectedItem.relativePath === "/" &&
                            selectedItem.level === 0 &&
                            !transfersUnavailable && (
                                <div className="file-info-item">
                                    <div className="file-info-label">Preview:</div>
                                    <AssetPreviewThumbnail
                                        assetId={assetId || ""}
                                        databaseId={databaseId || ""}
                                        previewKey={
                                            // Try to get previewKey from direct asset first, then fall back to assetDetailState
                                            asset?.previewLocation?.Key ||
                                            (asset?.previewLocation as any)?.key ||
                                            assetDetailState?.previewLocation?.Key ||
                                            (assetDetailState?.previewLocation as any)?.key ||
                                            (typeof assetDetailState?.previewLocation === "string"
                                                ? assetDetailState?.previewLocation
                                                : undefined)
                                        }
                                        onOpenFullPreview={(url) => {
                                            setPreloadedAssetUrl(url);
                                            setShowPreviewModal(true);
                                        }}
                                        onDeletePreview={
                                            state.assetVersionId || !canDeleteAssetPreview
                                                ? undefined
                                                : asset?.previewLocation?.Key ||
                                                  (asset?.previewLocation as any)?.key ||
                                                  assetDetailState?.previewLocation?.Key ||
                                                  (assetDetailState?.previewLocation as any)?.key ||
                                                  (typeof assetDetailState?.previewLocation ===
                                                      "string" &&
                                                      assetDetailState?.previewLocation)
                                                ? openDeletePreview
                                                : undefined
                                        }
                                    />
                                </div>
                            )}

                        {!isFolder && selectedItem.size !== undefined && (
                            <div className="file-info-item">
                                <div className="file-info-label">Size:</div>
                                <div className="file-info-value">
                                    {formatFileSize(selectedItem.size)}
                                </div>
                            </div>
                        )}

                        {/* Asset-level usage on the asset's root node: one icon with a popover,
                            like a file's row. Absent with the switch off or for an archived asset. */}
                        {selectedItem.relativePath === "/" && usageMetricsEnabled() && (
                            <AssetRootUsageRow
                                databaseId={databaseId || ""}
                                assetId={assetId || ""}
                            />
                        )}

                        {/* Usage counters: shown only with the USAGEMETRICS switch on and a file
                            the API returned counters for (none for a folder or an archived asset). */}
                        {!isFolder &&
                            usageMetricsEnabled() &&
                            selectedItem.metrics !== undefined && (
                                <div className="file-info-item">
                                    <div className="file-info-label">Usage:</div>
                                    <div className="file-info-value">
                                        <FileUsageDetails
                                            metrics={selectedItem.metrics}
                                            fileName={selectedItem.displayName}
                                        />
                                    </div>
                                </div>
                            )}

                        {selectedItem.dateCreatedCurrentVersion && (
                            <div className="file-info-item">
                                <div className="file-info-label">Version Date:</div>
                                <div className="file-info-value">
                                    {formatDate(selectedItem.dateCreatedCurrentVersion)}
                                    {!isFolder && !selectedItem.isPermanentlyDeleted && (
                                        <span style={{ marginLeft: "8px" }}>
                                            <Link
                                                onFollow={() => setShowFileVersionsModal(true)}
                                                fontSize="body-s"
                                            >
                                                (versions)
                                            </Link>
                                        </span>
                                    )}
                                </div>
                            </div>
                        )}

                        {selectedItem.versionId && (
                            <div className="file-info-item">
                                <div className="file-info-label">
                                    {state.assetVersionId ? "Version:" : "Latest Version:"}
                                </div>
                                <div className="file-info-value">
                                    <div>{selectedItem.versionId}</div>
                                    {/* Only show label for files (not folders or top node) */}
                                    {selectedItem.currentAssetVersionFileVersionMismatch &&
                                        !isFolder &&
                                        selectedItem.relativePath !== "/" && (
                                            <div className="not-included-label">
                                                {`Not Included in Current ${Synonyms.Asset} Version`}
                                            </div>
                                        )}
                                </div>
                            </div>
                        )}

                        {/* Show Primary Type for files only */}
                        {!isFolder && selectedItem.level > 0 && (
                            <div className="file-info-item">
                                <div className="file-info-label">Primary Type:</div>
                                <div className="file-info-value">
                                    {selectedItem.primaryType || "None"}
                                </div>
                            </div>
                        )}

                        {/* Show Change Source (with modifying user in parentheses) for files only.
                            A version written by a workflow execution links to that run's quick view. */}
                        {!isFolder && selectedItem.level > 0 && (
                            <div className="file-info-item">
                                <div className="file-info-label">Change Source:</div>
                                <div className="file-info-value">
                                    {(() => {
                                        const source = getProvenanceLabel(
                                            selectedItem.changeSource,
                                            selectedItem.relocatedBy
                                        );
                                        const user = selectedItem.changeUserId;
                                        if (source && user) return `${source} (${user})`;
                                        if (source) return source;
                                        if (user) return `(${user})`;
                                        return "—";
                                    })()}
                                    {(() => {
                                        const executionId = linkedExecutionId(selectedItem);
                                        if (!executionId || !canViewExecution || !onViewExecution) {
                                            return null;
                                        }
                                        return (
                                            <span style={{ marginLeft: "8px" }}>
                                                <Link
                                                    onFollow={() => onViewExecution(executionId)}
                                                    fontSize="body-s"
                                                >
                                                    View execution
                                                </Link>
                                            </span>
                                        );
                                    })()}
                                </div>
                            </div>
                        )}

                        {/* Show preview thumbnail or message for previewable file nodes - at the bottom of the panel */}
                        {!isFolder && selectedItem.level > 0 && !transfersUnavailable && (
                            <>
                                {/* Check if file has a preview file or is a previewable format */}
                                {(() => {
                                    // Debug the selectedItem to see if previewFile is available
                                    console.log("Selected item in FileDetailsPanel:", selectedItem);
                                    console.log(
                                        "Selected item previewFile:",
                                        selectedItem.previewFile
                                    );

                                    // First check if the file has a previewFile
                                    if (
                                        selectedItem.previewFile &&
                                        selectedItem.previewFile.trim() !== ""
                                    ) {
                                        return (
                                            <div className="file-info-item">
                                                <div className="file-info-label">Preview:</div>
                                                <FilePreviewThumbnail
                                                    assetId={assetId || ""}
                                                    databaseId={databaseId || ""}
                                                    fileKey={selectedItem.previewFile}
                                                    assetVersionId={state.assetVersionId}
                                                    onOpenFullPreview={(url) => {
                                                        setPreloadedFileUrl(url);
                                                        setShowFilePreviewModal(true);
                                                    }}
                                                    onDeletePreview={
                                                        state.assetVersionId || !canArchiveFiles
                                                            ? undefined
                                                            : openDeletePreview
                                                    }
                                                />
                                            </div>
                                        );
                                    }

                                    // If no previewFile, check if the file itself is previewable
                                    const fileName = selectedItem.name;
                                    const fileExt = fileName
                                        .substring(fileName.lastIndexOf("."))
                                        .toLowerCase();

                                    // Check if file extension is in previewFileFormats
                                    const isPreviewFormat = previewFileFormats.includes(fileExt);

                                    // If file format is previewable, show preview section
                                    if (isPreviewFormat) {
                                        // A file is shown as its own preview only when it is strictly under 5 MiB
                                        const isSizeOk = isSelfPreviewable(
                                            fileName,
                                            selectedItem.size
                                        );

                                        return (
                                            <div className="file-info-item">
                                                <div className="file-info-label">Preview:</div>
                                                {isSizeOk ? (
                                                    // Show preview if size is ok
                                                    <FilePreviewThumbnail
                                                        assetId={assetId || ""}
                                                        databaseId={databaseId || ""}
                                                        fileKey={selectedItem.relativePath}
                                                        assetVersionId={state.assetVersionId}
                                                        onOpenFullPreview={(url) => {
                                                            setPreloadedFileUrl(url);
                                                            setShowFilePreviewModal(true);
                                                        }}
                                                    />
                                                ) : (
                                                    // Show message if file is too large
                                                    <Box padding="s" textAlign="center">
                                                        <div>
                                                            This image is 5 MiB or larger, so it is
                                                            not shown as its own preview. A
                                                            generated preview appears here when
                                                            media previews are enabled.
                                                        </div>
                                                    </Box>
                                                )}
                                            </div>
                                        );
                                    }
                                    return null;
                                })()}
                            </>
                        )}
                    </div>

                    {/* Metadata section - shown as side panel when available */}
                    {shouldShowMetadata && (
                        <div className="file-metadata-side-panel">
                            <FileMetadata
                                key={`${selectedItem.keyPrefix}-${
                                    state.assetVersionId || "latest"
                                }`}
                                databaseId={databaseId!}
                                assetId={assetId!}
                                prefix={selectedItem.relativePath}
                                showHeader={false}
                                className="file-details-metadata"
                                assetVersionId={state.assetVersionId}
                                readOnly={state.readOnly}
                            />
                        </div>
                    )}
                </div>
            </div>
        </>
    );
}
