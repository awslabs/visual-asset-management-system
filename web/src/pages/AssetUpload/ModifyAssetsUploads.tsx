import {
    Box,
    BreadcrumbGroup,
    Button,
    Container,
    ExpandableSection,
    Form,
    FormField,
    Grid,
    Input,
    KeyValuePairs,
    SpaceBetween,
} from "@cloudscape-design/components";
import Header from "@cloudscape-design/components/header";
import Alert from "@cloudscape-design/components/alert";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import React, { useEffect, useState, useMemo } from "react";
import { AssetDetail } from "./AssetUpload";
import { useLocation, useNavigate, useParams } from "react-router";
import { useSearchParams } from "react-router-dom";
import { FileUploadTableItem } from "./FileUploadTable";
import Synonyms from "../../synonyms";
import { Link } from "@cloudscape-design/components";
import { FileUpload } from "./components";
import DragDropFileUpload from "../../components/form/DragDropFileUpload";
import UploadActionBar from "../../features/transfers/components/UploadActionBar";
import { takeDrop } from "./pendingDrop";
import CompletionModeChoice from "../../features/transfers/components/CompletionModeChoice";
import { selectionSummary, UPLOAD_FORM_COPY } from "../../transfers/copy";
import FileSelectionLayout from "../../features/transfers/components/FileSelectionLayout";
import UploadCallouts, { UploadCallout } from "../../features/transfers/components/UploadCallouts";
import { PreviewFileGuidance } from "./AssetUpload";
import UploadPreview, {
    FolderModeChoice,
    selectionNotes,
    ViewFilter,
    formatBytes,
    ExistingCheckState,
    blockingReason,
} from "../../components/form/UploadPreview";
import {
    ExistingState,
    FolderNameMode,
    UploadRoot,
    isSingleFolderSelection,
    markExisting,
    normalizeDestination,
    planUploadPaths,
    removeFromRoots,
} from "../../components/form/uploadPaths";
import { fetchExistingPaths, plannedToUploadItems } from "./uploadSelection";
import { previewFileFormats, PREVIEW_FILE_PATTERN } from "../../common/constants/fileFormats";
import { MAX_PREVIEW_FILE_SIZE } from "../../constants/uploadLimits";
import AssetUploadWorkflow from "./AssetUploadWorkflow";
import { Metadata } from "../../components/single/Metadata";
import { CompleteUploadResponse } from "../../services/AssetUploadService";
import { fetchAsset, fetchDatabase } from "../../services/APIService";
import {
    getPreviewFileExtension,
    isPreviewExtensionAllowed,
    parseAllowedExtensions,
} from "../../utils/fileExtensionValidation";
import { usePageTitle } from "../../hooks/usePageTitle";

// Constants
const previewFileFormatsStr = previewFileFormats.join(", ");

// Helper function to determine status indicator type
const getStatusIndicator = (status?: string) => {
    switch (status) {
        case "Queued":
            return "pending";
        case "In Progress":
            return "info";
        case "Completed":
            return "success";
        case "Failed":
            return "error";
        default:
            return "info";
    }
};

export async function verifyPermission(fileHandle: any, readWrite: any) {
    const options = {};
    if (readWrite) {
        //@ts-ignore
        options.mode = "readwrite";
    }
    // Check if permission was already granted. If so, return true.
    if ((await fileHandle.queryPermission(options)) === "granted") {
        return true;
    }
    // Request permission. If the user grants permission, return true.
    if ((await fileHandle.requestPermission(options)) === "granted") {
        return true;
    }
    // The user didn't grant permission, so return false.
    return false;
}

interface FinishUploadsProps {
    assetDetailState: AssetDetail;
    keyPrefix: string;
    isNewFiles: boolean;
}

/**
 * The Destination folder field's starting value for a folder the page is opened with (?folder= or the
 * file manager's folder): its normalized form, the folder the files go to, so the field, the header and
 * the planned paths name one folder. A value the normalizer refuses is kept as given, so its error shows.
 * `emptySegmentsDropped` says the value named an empty folder ("//", the file manager's "/" folder), which
 * uploads drop.
 */
export function incomingDestination(raw: string): { input: string; emptySegmentsDropped: boolean } {
    const normalized = normalizeDestination(raw);
    if (normalized.error) return { input: raw, emptySegmentsDropped: false };
    return { input: normalized.value, emptySegmentsDropped: /\/\//.test(raw.trim()) };
}

export default function ModifyAssetsUploadsPage() {
    const location = useLocation();
    const { state } = location;
    const navigate = useNavigate();
    const { databaseId, assetId } = useParams();

    // Create a default AssetDetail if state.assetDetailState is undefined
    const defaultAssetDetail: AssetDetail = {
        assetId: assetId || "",
        databaseId: databaseId || "",
        assetName: "",
        Asset: [],
        isMultiFile: false,
    };

    const [assetDetail, setAssetDetail] = useState<AssetDetail>(
        state?.assetDetailState || defaultAssetDetail
    );
    usePageTitle(databaseId, assetDetail?.assetName || assetId, "Upload Files");
    const [showUploadWorkflow, setShowUploadWorkflow] = useState(false);
    const [previewFile, setPreviewFile] = useState<File | null>(null);
    const [previewFileError, setPreviewFileError] = useState<string | undefined>(undefined);

    // Destination folder: the ?folder= query parameter (survives a refresh or a deep link), else
    // the folder the page was opened from in the file manager, else the asset root. A folder the page
    // is opened with starts the field at its normalized form, the folder the files go to: the file
    // manager's "/" folder ("//", keys with an empty segment after the asset's folder) is the asset
    // root here, because uploads drop empty folder names (#1977).
    const [searchParams, setSearchParams] = useSearchParams();
    const [destinationInput, setDestinationInput] = useState<string>(
        () =>
            incomingDestination(searchParams.get("folder") ?? state?.fileTree?.relativePath ?? "/")
                .input
    );
    // Whether the folder the page was opened with lost empty folder names, while the field still shows it.
    const [emptySegmentsDropped, setEmptySegmentsDropped] = useState<boolean>(
        () =>
            incomingDestination(searchParams.get("folder") ?? state?.fileTree?.relativePath ?? "/")
                .emptySegmentsDropped
    );
    const { value: destination, error: destinationError } = normalizeDestination(destinationInput);

    // The selection (what the user added); the final paths are derived from it (uploadPaths.ts).
    // Files dropped on the File Manager arrive prefilled; the upload still waits for Finalize and Upload.
    const [roots, setRoots] = useState<UploadRoot[]>(() => takeDrop(state?.droppedToken) ?? []);
    const [folderNameMode, setFolderNameMode] = useState<FolderNameMode>("auto");
    const [existingPaths, setExistingPaths] = useState<Map<string, ExistingState> | null>(null);
    const [existingCheck, setExistingCheck] = useState<ExistingCheckState>("none");
    // The database's extension restriction; files it refuses are errors on their preview rows.
    const [restrictFileUploadsToExtensions, setRestrictFileUploadsToExtensions] =
        useState<string>("");

    const planned = useMemo(
        () =>
            markExisting(
                planUploadPaths(roots, {
                    flow: "addFiles",
                    destination,
                    folderNameMode,
                    restrictFileUploadsToExtensions,
                }),
                existingPaths
            ),
        [roots, destination, folderNameMode, existingPaths, restrictFileUploadsToExtensions]
    );
    const fileItems: FileUploadTableItem[] = useMemo(
        () => plannedToUploadItems(planned),
        [planned]
    );
    const pathErrorReason = blockingReason(planned);

    const applySelection = (nextRoots: UploadRoot[], nextMode: FolderNameMode) => {
        // The override only applies to a single folder; reset it once the selection changes shape.
        setRoots(nextRoots);
        setFolderNameMode(isSingleFolderSelection(nextRoots) ? nextMode : "auto");
    };

    // Follow a navigation to this page with another ?folder= (or, without one, another file-manager
    // folder): the page stays mounted, so the initial state alone would keep the old destination
    // and write it back. A typed value that already means the same folder is left as typed.
    const folderParam = searchParams.get("folder");
    useEffect(() => {
        const wanted = folderParam ?? state?.fileTree?.relativePath;
        if (wanted === undefined || wanted === null) return;
        const target = normalizeDestination(wanted);
        const current = normalizeDestination(destinationInput);
        if (!target.error && !current.error && current.value === target.value) return;
        const incoming = incomingDestination(wanted);
        setDestinationInput(incoming.input);
        setEmptySegmentsDropped(incoming.emptySegmentsDropped);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [folderParam, location.key]);

    // Keep ?folder= in the URL in step with a valid destination.
    useEffect(() => {
        if (destinationError) return;
        if (searchParams.get("folder") === destination) return;
        const next = new URLSearchParams(searchParams);
        next.set("folder", destination);
        setSearchParams(next, { replace: true, state });
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [destination, destinationError]);

    // Advisory existing-path check under the destination (debounced). The API authorizes the
    // listing; a refusal or failure only means no marks, and the API still enforces the upload.
    const hasSelection = roots.length > 0;
    useEffect(() => {
        if (!hasSelection || destinationError || !databaseId || !assetId) {
            setExistingPaths(null);
            setExistingCheck("none");
            return;
        }
        let cancelled = false;
        setExistingCheck("checking");
        const timer = setTimeout(async () => {
            const result = await fetchExistingPaths({ databaseId, assetId, destination });
            if (cancelled) return;
            setExistingPaths(result.paths);
            setExistingCheck(result.complete ? "done" : "incomplete");
        }, 400);
        return () => {
            cancelled = true;
            clearTimeout(timer);
        };
    }, [hasSelection, destination, destinationError, databaseId, assetId]);

    // Update assetDetail when fileItems change
    useEffect(() => {
        setAssetDetail((prev) => ({
            ...prev,
            Asset: fileItems,
            // Don't automatically change isMultiFile based on file count
            // Keep the user's selection mode preference
            Preview: previewFile || undefined,
        }));
    }, [fileItems, previewFile]);

    // Extract folder information and asset details from state if available
    useEffect(() => {
        console.log("ModifyAssetsUploads - Full state received:", state);
        console.log("ModifyAssetsUploads - URL params:", { databaseId, assetId });

        if (state) {
            // Extract asset detail state if available
            if (state.assetDetailState) {
                console.log(
                    "ModifyAssetsUploads - Setting asset detail from state:",
                    state.assetDetailState
                );
                setAssetDetail(state.assetDetailState);
            }
        }

        // Always ensure we have at least the URL params set
        if (assetId && databaseId) {
            setAssetDetail((prev) => ({
                ...prev,
                assetId: assetId,
                databaseId: databaseId,
                // Only update assetName if it's not already set and we don't have it from state
                assetName: prev.assetName || state?.assetDetailState?.assetName || assetId,
            }));
        }
    }, [state, assetId, databaseId]);

    // Fetch asset information directly if not available in state
    useEffect(() => {
        const fetchAssetInfo = async () => {
            // Only fetch if we don't have a proper asset name and we have the required params
            if (
                assetId &&
                databaseId &&
                (!assetDetail.assetName || assetDetail.assetName === assetId)
            ) {
                try {
                    console.log("ModifyAssetsUploads - Fetching asset info directly from API");
                    const assetInfo = await fetchAsset({
                        databaseId,
                        assetId,
                        showArchived: false,
                    });

                    // A failed read answers with its message (or false), which is not the asset record.
                    if (assetInfo && typeof assetInfo === "object") {
                        console.log("ModifyAssetsUploads - Fetched asset info:", assetInfo);
                        setAssetDetail((prev) => ({
                            ...prev,
                            assetName: assetInfo.assetName || assetInfo.assetId || prev.assetName,
                            description: assetInfo.description || prev.description,
                            isDistributable:
                                assetInfo.isDistributable !== undefined
                                    ? assetInfo.isDistributable
                                    : prev.isDistributable,
                        }));
                    }
                } catch (error) {
                    console.error("ModifyAssetsUploads - Error fetching asset info:", error);
                }
            }
        };

        fetchAssetInfo();
    }, [assetId, databaseId, assetDetail.assetName]);

    // Fetch database restrictions
    useEffect(() => {
        const fetchDatabaseRestrictions = async () => {
            if (databaseId) {
                try {
                    console.log("ModifyAssetsUploads - Fetching database restrictions");
                    const databaseInfo = await fetchDatabase({ databaseId });

                    console.log("ModifyAssetsUploads - Database response:", databaseInfo);

                    if (databaseInfo && databaseInfo !== false) {
                        console.log(
                            "ModifyAssetsUploads - restrictFileUploadsToExtensions:",
                            databaseInfo.restrictFileUploadsToExtensions
                        );

                        setRestrictFileUploadsToExtensions(
                            databaseInfo.restrictFileUploadsToExtensions || ""
                        );
                    }
                } catch (error) {
                    console.error("ModifyAssetsUploads - Error fetching database info:", error);
                }
            }
        };

        fetchDatabaseRestrictions();
    }, [databaseId]);

    // Clear preview file when not uploading to root path
    useEffect(() => {
        if (destination !== "/" && previewFile) {
            setPreviewFile(null);
        }
    }, [destination, previewFile]);

    // Check for preview files in the selected files
    const hasPreviewFiles = useMemo(() => {
        return fileItems.some((item) => item.name.includes(PREVIEW_FILE_PATTERN));
    }, [fileItems]);

    // The preview-file guidance is expanded by default and reopens when the selection gains
    // preview files; the user can still close it.
    const [listView, setListView] = useState<ViewFilter>("all");
    const [forceOpenKey, setForceOpenKey] = useState(0);

    // Handle preview file selection with size and extension validation
    const handlePreviewFileSelection = (file: File | null) => {
        if (file && file.size > MAX_PREVIEW_FILE_SIZE) {
            setPreviewFileError(
                "Preview file exceeds maximum allowed size of 5 MiB (5,242,880 bytes)"
            );
            // Don't update the state with the oversized file
            return;
        }

        if (file && !isPreviewExtensionAllowed(file.name)) {
            setPreviewFileError(
                `Extension ${getPreviewFileExtension(
                    file.name
                )} is not allowed. Preview files must be one of: ${previewFileFormatsStr}`
            );
            // Don't update the state with the unsupported file
            return;
        }

        // Clear any previous error
        setPreviewFileError(undefined);

        // Update the state with the valid file
        setPreviewFile(file);
    };

    // Handle upload completion
    const handleUploadComplete = (response: CompleteUploadResponse) => {
        console.log("Upload completed:", response);
        // Remove window beforeunload handler if it was set
        window.onbeforeunload = null;
    };

    // Handle cancel
    const handleCancel = () => {
        setShowUploadWorkflow(false);
    };

    // Handle view asset
    const handleViewAsset = () => {
        navigate(
            `/databases/${assetDetail.databaseId}/assets/${encodeURIComponent(
                String(assetDetail.assetId)
            )}`
        );
    };

    // Start upload process
    const startUpload = () => {
        // Don't proceed if there's a preview file, destination or path error
        if (previewFileError || destinationError || pathErrorReason) {
            return;
        }
        setShowUploadWorkflow(true);
    };

    // Check if we're uploading to root path
    const isRootPath = destination === "/";

    const hasRestrictions = parseAllowedExtensions(restrictFileUploadsToExtensions) !== null;

    const nothingSelected = fileItems.length === 0 && (isRootPath ? !previewFile : true);
    const uploadDisabled =
        nothingSelected ||
        !!previewFileError ||
        !!destinationError ||
        // Path and extension errors on the preview rows (D3).
        !!pathErrorReason;
    // The reason shown next to Finalize and Upload while it is disabled for one of these causes.
    const uploadBlockedReason = nothingSelected
        ? isRootPath
            ? `Please select at least one ${Synonyms.asset} file or preview file to upload.`
            : `Please select at least one ${Synonyms.asset} file to upload.`
        : destinationError || pathErrorReason;

    const assetLink = (
        <Link
            href={`#/databases/${assetDetail.databaseId}/assets/${encodeURIComponent(
                String(assetDetail.assetId)
            )}`}
        >
            {assetDetail.assetName || assetDetail.assetId || "Loading..."}
        </Link>
    );

    // The asset the files go to, in its own box like the sections of the Create form (#1528, owner UAT
    // 2026-12-31): the page title, then the details, then the destination, then the file selection.
    const pageHeader = (
        <SpaceBetween direction="vertical" size="m">
            <Header
                variant="h1"
                description={`Add files to an existing ${Synonyms.asset}. Each file's final path is shown before the upload starts.`}
            >
                {`Modify ${Synonyms.Asset} Files`}
            </Header>
            <div className="orchestration-root" data-testid="add-files-asset-details">
                <section
                    aria-label={`${Synonyms.Asset} details`}
                    className="orch-outline rounded-lg border border-border-default bg-surface-container px-4 py-4"
                >
                    <h2 className="m-0 mb-3 text-base font-bold text-text-primary">
                        {`${Synonyms.Asset} details`}
                    </h2>
                    {/* The destination is shown once: in its own box while files are chosen, and
                        here only during the upload, when that box is gone. */}
                    <KeyValuePairs
                        columns={showUploadWorkflow ? 3 : 2}
                        items={[
                            { label: Synonyms.Asset, value: assetLink },
                            { label: Synonyms.Database, value: assetDetail.databaseId || "-" },
                            ...(showUploadWorkflow
                                ? [{ label: "Destination", value: destination }]
                                : []),
                        ]}
                    />
                </section>
            </div>
        </SpaceBetween>
    );

    const destinationField = (
        <div className="orchestration-root" data-testid="add-files-destination">
            <section className="orch-outline rounded-lg border border-border-default bg-surface-container px-4 py-4">
                <FormField
                    label="Destination folder"
                    description="Folder in the asset the files are added to. Every previewed path includes it."
                    constraintText={
                        emptySegmentsDropped && !destinationError
                            ? `Empty folder names are dropped, so the files go to ${destination}.`
                            : undefined
                    }
                    errorText={destinationError}
                >
                    <Input
                        value={destinationInput}
                        onChange={({ detail }) => {
                            setEmptySegmentsDropped(false);
                            setDestinationInput(detail.value);
                        }}
                        ariaLabel="Destination folder"
                        placeholder="/"
                    />
                </FormField>
            </section>
        </div>
    );

    const callouts: UploadCallout[] = [];
    if (hasRestrictions) {
        callouts.push({
            id: "restrictions",
            kind: "warning",
            title: "File upload restrictions",
            body: (
                <>
                    {`This ${Synonyms.database} only allows these extensions: `}
                    <strong>{restrictFileUploadsToExtensions}</strong>. Preview files (containing{" "}
                    {PREVIEW_FILE_PATTERN} in the filename) are exempt, but must still be one of{" "}
                    {previewFileFormatsStr}.
                </>
            ),
        });
    }
    if (pathErrorReason) {
        callouts.push({
            id: "blocking",
            kind: "error",
            body: pathErrorReason,
            action: {
                label: UPLOAD_FORM_COPY.showErrors,
                onClick: () => {
                    setListView("errors");
                    setForceOpenKey((k) => k + 1);
                },
            },
        });
    }
    if (existingCheck === "incomplete") {
        callouts.push({
            id: "existing-incomplete",
            kind: "info",
            body: "Could not check all existing files. A file uploaded to a path that already exists gets a new version.",
        });
    }
    for (const note of selectionNotes("addFiles", roots)) {
        callouts.push({ id: note.id, kind: "info", body: note.text });
    }

    return (
        <Box padding={{ top: "xs", horizontal: "l", bottom: "l" }}>
            <SpaceBetween size="xs" direction="vertical">
                <BreadcrumbGroup
                    items={[
                        { text: Synonyms.Databases, href: "#/databases/" },
                        {
                            text: "Search",
                            href: "#/assets/",
                        },
                        {
                            text: databaseId || "",
                            href: "#/databases/" + databaseId + "/assets/",
                        },
                        {
                            text: assetDetail?.assetName || assetId || "",
                            href:
                                "#/databases/" +
                                databaseId +
                                "/assets/" +
                                encodeURIComponent(String(assetId)),
                        },
                        { text: "Upload Files", href: "" },
                    ]}
                    ariaLabel="Breadcrumbs"
                />
                {showUploadWorkflow ? (
                    <SpaceBetween size="l" direction="vertical">
                        {pageHeader}
                        <AssetUploadWorkflow
                            assetDetail={assetDetail}
                            metadata={{}} // Pass empty metadata object to ensure the step is skipped
                            fileItems={fileItems}
                            onComplete={handleUploadComplete}
                            onCancel={handleCancel}
                            isExistingAsset={true}
                            keyPrefix={destination}
                        />
                    </SpaceBetween>
                ) : (
                    <Form header={pageHeader}>
                        <SpaceBetween direction="vertical" size="l">
                            {destinationField}
                            <FileSelectionLayout
                                title={UPLOAD_FORM_COPY.selectFilesStep}
                                actionBar={
                                    <UploadActionBar
                                        summary={selectionSummary(
                                            planned.length,
                                            formatBytes(planned.reduce((n, p) => n + p.size, 0))
                                        )}
                                        onCancel={handleViewAsset}
                                        primaryLabel="Finalize and Upload"
                                        onPrimary={startUpload}
                                        primaryDisabled={uploadDisabled}
                                        blockedReason={uploadBlockedReason}
                                    />
                                }
                                callouts={<UploadCallouts items={callouts} />}
                                picker={
                                    <DragDropFileUpload
                                        label={`${Synonyms.Asset} Files`}
                                        description={
                                            planned.length > 0
                                                ? `Total Files to Upload: ${planned.length}`
                                                : "Add files, a folder, or drop several at once. A folder keeps its name under the destination."
                                        }
                                        onAdd={(added) =>
                                            applySelection([...roots, ...added], folderNameMode)
                                        }
                                    />
                                }
                                howAdded={
                                    <>
                                        <CompletionModeChoice />
                                        <FolderModeChoice
                                            flow="addFiles"
                                            destination={destination}
                                            roots={roots}
                                            folderNameMode={folderNameMode}
                                            onFolderNameModeChange={(mode) =>
                                                applySelection(roots, mode)
                                            }
                                        />
                                    </>
                                }
                                list={{
                                    count: planned.length,
                                    summary: selectionSummary(
                                        planned.length,
                                        formatBytes(planned.reduce((n, p) => n + p.size, 0))
                                    ),
                                    forceOpenKey,
                                    node: (
                                        <UploadPreview
                                            flow="addFiles"
                                            destination={destination}
                                            roots={roots}
                                            planned={planned}
                                            folderNameMode={folderNameMode}
                                            onFolderNameModeChange={(mode) =>
                                                applySelection(roots, mode)
                                            }
                                            onRemove={(ids) =>
                                                applySelection(
                                                    removeFromRoots(roots, ids),
                                                    folderNameMode
                                                )
                                            }
                                            onRemoveAll={() => applySelection([], "auto")}
                                            existingCheck={existingCheck}
                                            listOnly
                                            view={listView}
                                            onViewChange={setListView}
                                        />
                                    ),
                                }}
                                moreOptions={{
                                    summary: previewFile
                                        ? `Preview image: ${previewFile.name}`
                                        : UPLOAD_FORM_COPY.moreOptionsSummary,
                                    node: (
                                        <div className="flex flex-col gap-4">
                                            {/* The overall preview applies to the asset root only. */}
                                            {isRootPath && (
                                                <FileUpload
                                                    label={`${Synonyms.Asset} Overall Preview File (Optional)`}
                                                    disabled={false}
                                                    setFile={handlePreviewFileSelection}
                                                    fileFormats={previewFileFormatsStr}
                                                    file={previewFile || undefined}
                                                    errorText={previewFileError}
                                                    description={`File types: ${previewFileFormatsStr}. Maximum allowed size: 5 MiB.`}
                                                    data-testid="preview-file"
                                                />
                                            )}
                                            <PreviewFileGuidance
                                                hasPreviewFiles={hasPreviewFiles}
                                            />
                                        </div>
                                    ),
                                }}
                            />
                        </SpaceBetween>
                    </Form>
                )}
            </SpaceBetween>
        </Box>
    );
}
