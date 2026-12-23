import { useLocation, useNavigate } from "react-router";
import { downloadAsset, fetchAsset } from "../services/APIService";
import {
    RangeDownloadUnsupportedError,
    isRangeDownloadSupported,
    rangeDownload,
} from "../utils/rangeDownload";
import { getDownloadQueue } from "../transfers/downloads";
import { generateBulkDownloadUrlMap } from "../services/FileOperationsService";
import { FileTree } from "../components/filemanager/types/FileManagerTypes";
import { FileUploadTable, FileUploadTableItem } from "./AssetUpload/FileUploadTable";
import { useReducer, useState, useEffect } from "react";
import { useParams } from "react-router";
import axios from "axios";
import {
    Box,
    BreadcrumbGroup,
    Button,
    Container,
    Header,
    SpaceBetween,
    StatusIndicator,
    Toggle,
    Alert,
} from "@cloudscape-design/components";
import { usePageTitle } from "../hooks/usePageTitle";
import { toastErrorMessage, useToast } from "../features/orchestration/components/ToastProvider";
import Synonyms from "../synonyms";
import {
    fileFolderCollision,
    localPathOwners,
    SAME_LOCAL_PATH_REASON,
} from "../utils/localPathCollision";

// Utility class for managing concurrent downloads
class DownloadQueue {
    private queue: Array<() => Promise<any>> = [];
    private activeDownloads = 0;
    private concurrencyLimit: number;

    constructor(concurrencyLimit = 5) {
        this.concurrencyLimit = concurrencyLimit;
    }

    add(downloadFn: () => Promise<any>): Promise<any> {
        return new Promise((resolve, reject) => {
            // Add the download function and its resolve/reject callbacks to the queue
            this.queue.push(async () => {
                try {
                    const result = await downloadFn();
                    resolve(result);
                } catch (error) {
                    reject(error);
                } finally {
                    this.activeDownloads--;
                    this.processQueue();
                }
            });

            // Process the queue immediately
            this.processQueue();
        });
    }

    private processQueue() {
        // If we can process more downloads and there are items in the queue
        if (this.activeDownloads < this.concurrencyLimit && this.queue.length > 0) {
            const downloadFn = this.queue.shift();
            if (downloadFn) {
                this.activeDownloads++;
                downloadFn();
            }
        }
    }
}

// Flatten the file tree into a list of files for easier processing
const flattenFileTree = (tree: FileTree): Array<FileTree> => {
    const files: Array<FileTree> = [];

    const processNode = (node: FileTree) => {
        // If it's a file (no subtree or empty subtree)
        if (!node.isFolder && (!node.subTree || node.subTree.length === 0)) {
            files.push(node);
        } else {
            // Process each child node
            node.subTree.forEach((child) => processNode(child));
        }
    };

    processNode(tree);
    return files;
};

// Create directory structure recursively
const createDirectoryStructure = async (directoryHandle: any, path: string): Promise<any> => {
    if (!path || path === "/") {
        return directoryHandle;
    }

    const parts = path.split("/").filter((p) => p);
    let currentHandle = directoryHandle;

    for (const part of parts) {
        currentHandle = await currentHandle.getDirectoryHandle(part, { create: true });
    }

    return currentHandle;
};

// A local file system error that the same write meets again on a retry: a file where a folder is needed,
// or a folder where a file is needed
const NON_RETRYABLE_WRITE_ERRORS = new Set(["TypeMismatchError"]);

const isNonRetryableWriteError = (error: unknown): boolean =>
    error instanceof DOMException && NON_RETRYABLE_WRITE_ERRORS.has(error.name);

// The API's refusal of a file for its type (MSG_FILE_TYPE_NOT_ALLOWED in
// backend/backend/common/downloadEligibility.py): the same request is refused again, so the
// row fails at once instead of being retried
const FILE_TYPE_REFUSAL = "Unallowed file extension or content type";

/** The API refused the file's download for a reason a retry does not change. */
class PermanentDownloadRefusal extends Error {}

/** The reason a row failed, as the page shows it with the row. */
const describeDownloadError = (error: unknown): string => {
    if (error instanceof DOMException) {
        switch (error.name) {
            case "TypeMismatchError":
                return "the target folder already has a folder where this file goes, or a file where its folder goes";
            case "NotAllowedError":
                return "the browser was not allowed to write to the selected folder";
            case "NotFoundError":
                return "the selected folder, or a folder in this file's path, was removed during the download";
            case "QuotaExceededError":
                return "there is not enough space to write the file";
        }
    }
    if (error instanceof Error && error.message) {
        return error.message;
    }
    return "the file could not be downloaded";
};

// Streaming Range download needs the File System Access API (feature detection, no UA sniffing)
const rangeDownloadAllowed = (): boolean => isRangeDownloadSupported();

// Download a single file
const downloadSingleFile = async (
    assetId: string,
    databaseId: string,
    file: FileTree,
    directoryHandle: any,
    dispatch: any,
    flattenHierarchy = false,
    assetVersionId?: string,
    maxRetries = 3,
    prefetchedUrl?: string
): Promise<boolean> => {
    let retries = 0;

    // The file is one item in the transfer queue (#2938): it shows in the panel and on the Transfers
    // page, shares the stream cap with uploads, and Retry runs this download again.
    const tracked = getDownloadQueue().begin({
        databaseId,
        assetId,
        fileName: file.relativePath.replace(/^\/+/, ""),
        sizeBytes: file.size ?? 0,
        retry: () =>
            void downloadSingleFile(
                assetId,
                databaseId,
                file,
                directoryHandle,
                dispatch,
                flattenHierarchy,
                assetVersionId,
                maxRetries
            ),
    });

    while (retries <= maxRetries) {
        try {
            // Waits for a free stream; rejects with AbortError when the item is cancelled
            await tracked.acquire();
            // Update status to "In Progress"
            dispatch({
                type: "UPDATE_STATUS",
                payload: { relativePath: file.relativePath, status: "In Progress" },
            });

            // Requests a presigned URL from the API. The streaming path calls it again when a link expires.
            const requestUrl = async (): Promise<string> => {
                const response = await downloadAsset({
                    databaseId,
                    assetId,
                    key: file.relativePath,
                    versionId: file.versionId || "",
                    assetVersionId: assetVersionId as any,
                    downloadType: "assetFile",
                });

                if (response === false || !Array.isArray(response)) {
                    throw new Error("Invalid response from downloadAsset");
                }

                if (response[0] === false) {
                    const refusal = [response[1], response[3]].some(
                        (message) =>
                            typeof message === "string" && message.includes(FILE_TYPE_REFUSAL)
                    );
                    throw refusal
                        ? new PermanentDownloadRefusal(`API Error: ${response[1]}`)
                        : new Error(`API Error: ${response[1]}`);
                }
                return response[1];
            };

            // Use the bulk-prefetched URL on the first attempt; retries (and
            // files without a prefetched URL) request a fresh one per file
            const downloadUrl: string =
                prefetchedUrl && retries === 0 ? prefetchedUrl : await requestUrl();

            // The target file handle, creating the folders of the path in keep-paths mode
            const openTargetHandle = async () => {
                let fileName: string;
                let fileDirectoryHandle: any;
                if (flattenHierarchy) {
                    fileName = file.name;
                    fileDirectoryHandle = directoryHandle;
                } else {
                    const pathParts = file.relativePath.split("/");
                    fileName = pathParts.pop() || file.name;
                    const directoryPath = pathParts.join("/");
                    fileDirectoryHandle = directoryPath
                        ? await createDirectoryStructure(directoryHandle, directoryPath)
                        : directoryHandle;
                }
                return fileDirectoryHandle.getFileHandle(fileName, { create: true });
            };
            let firstUrl: string | undefined = downloadUrl;

            // Chromium streams to the file handle with Range and If-Match and resumes a dropped
            // connection (#2938). A bucket that refuses them, or another engine, keeps the whole-file
            // download below.
            let streamedSize: number | undefined;
            if (rangeDownloadAllowed()) {
                const fileHandle = await openTargetHandle();
                const writable = await fileHandle.createWritable();
                try {
                    streamedSize = await rangeDownload({
                        getUrl: async () => {
                            if (firstUrl) {
                                const u = firstUrl;
                                firstUrl = undefined;
                                return u;
                            }
                            return requestUrl();
                        },
                        writable,
                        signal: tracked.signal,
                        onRetrying: () => tracked.retrying(),
                        onProgress: (loaded, total) => {
                            tracked.progress(loaded, total);
                            dispatch({
                                type: "UPDATE_PROGRESS",
                                payload: {
                                    status: "In Progress",
                                    relativePath: file.relativePath,
                                    progress: loaded,
                                    loaded,
                                    total,
                                },
                            });
                        },
                    });
                } catch (error) {
                    if (!(error instanceof RangeDownloadUnsupportedError)) throw error;
                    // Nothing was written; the writable was aborted. Use the whole-file download.
                    firstUrl = downloadUrl;
                }
            }
            if (streamedSize === undefined) tracked.notResumable();

            if (streamedSize === undefined) {
                const responseFile = await axios({
                    url: downloadUrl,
                    method: "GET",
                    responseType: "blob",
                    signal: tracked.signal,
                    onDownloadProgress: (progressEvent) => {
                        // Only update progress if we have valid progress data
                        if (progressEvent.total && progressEvent.loaded !== undefined) {
                            tracked.progress(progressEvent.loaded, progressEvent.total);
                            dispatch({
                                type: "UPDATE_PROGRESS",
                                payload: {
                                    status: "In Progress",
                                    relativePath: file.relativePath,
                                    progress: progressEvent.loaded,
                                    loaded: progressEvent.loaded,
                                    total: progressEvent.total,
                                },
                            });
                        }
                    },
                });
                const fileHandle = await openTargetHandle();
                const writable = await fileHandle.createWritable();
                await writable.write(responseFile.data);
                await writable.close();
                streamedSize = responseFile.data.size;
            }

            // Update status to "Completed" with 100% progress
            const fileSize = streamedSize;
            console.log(
                `File ${file.relativePath} downloaded successfully, size: ${fileSize} bytes`
            );

            // The row is Completed only now that its file is written (#2124)
            dispatch({
                type: "COMPLETE_FILE",
                payload: {
                    relativePath: file.relativePath,
                    loaded: fileSize,
                    total: fileSize,
                },
            });

            tracked.succeed();
            return true;
        } catch (error) {
            tracked.release();
            // The user cancelled the item in the transfer list: no retry, no new attempt
            if (tracked.cancelled) {
                dispatch({
                    type: "UPDATE_STATUS",
                    payload: {
                        relativePath: file.relativePath,
                        status: "Failed",
                        error: "cancelled in the transfer list",
                    },
                });
                return false;
            }
            retries++;
            console.error(
                // Console logging only: a % specifier in the interpolated value can at most garble
                // this one log line; nothing is executed, stored or returned from it.
                // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                `Error downloading ${file.relativePath} (Attempt ${retries}/${maxRetries}):`,
                error
            );

            // A write the local folder refuses for a type mismatch, and a file the API refuses for
            // its type, fail the same way every time
            if (
                retries > maxRetries ||
                isNonRetryableWriteError(error) ||
                error instanceof PermanentDownloadRefusal
            ) {
                // Update status to "Failed" after all retries, with the reason the page shows
                tracked.fail(describeDownloadError(error));
                dispatch({
                    type: "UPDATE_STATUS",
                    payload: {
                        relativePath: file.relativePath,
                        status: "Failed",
                        error: describeDownloadError(error),
                    },
                });
                return false;
            }

            // Wait before retrying (exponential backoff)
            tracked.retrying();
            await new Promise((resolve) => setTimeout(resolve, 1000 * Math.pow(2, retries)));
        }
    }

    return false;
};

// Download all files in parallel with a concurrency limit
const downloadFilesInParallel = async (
    assetId: string,
    databaseId: string,
    files: Array<FileTree>,
    directoryHandle: any,
    dispatch: any,
    flattenHierarchy = false,
    assetVersionId?: string,
    concurrencyLimit = 5
): Promise<void> => {
    const downloadQueue = new DownloadQueue(concurrencyLimit);

    // Keeping the asset's paths, "/x" and "//x" (#1977) are both written at "x": before any write, the file
    // without an empty segment is kept and every other file of that local path fails with the file kept, so
    // neither replaces the other (#2084). Flatten mode refuses repeated names before it starts.
    const takenBy = flattenHierarchy
        ? files.map(() => null)
        : localPathOwners(files.map((file) => file.relativePath));
    files.forEach((file, index) => {
        if (takenBy[index] !== null) {
            dispatch({
                type: "UPDATE_STATUS",
                payload: {
                    relativePath: file.relativePath,
                    status: "Failed",
                    error: `${SAME_LOCAL_PATH_REASON} (${takenBy[index]})`,
                },
            });
        }
    });
    const toWrite = files.filter((_, index) => takenBy[index] === null);

    // Bulk-generate presigned URLs up front (one API call per 1500 files).
    // All files resolve to their current version (or the selected asset
    // version); any key missing from the bulk result falls back to a per-file
    // URL request inside downloadSingleFile.
    let urlByKey = new Map<string, string>();
    if (toWrite.length > 1) {
        urlByKey = await generateBulkDownloadUrlMap(
            databaseId,
            assetId,
            toWrite.map((f) => f.relativePath),
            assetVersionId
        );
    }

    // Create an array of promises for all file downloads
    const downloadPromises = toWrite.map((file) =>
        downloadQueue.add(() =>
            downloadSingleFile(
                assetId,
                databaseId,
                file,
                directoryHandle,
                dispatch,
                flattenHierarchy,
                assetVersionId,
                3,
                urlByKey.get(file.relativePath)
            )
        )
    );

    // Wait for all downloads to complete
    const results = await Promise.allSettled(downloadPromises);

    console.log(`All downloads completed: ${results.length} files processed`);

    // Ensure all files written are properly marked as completed or failed; a row already Failed keeps its reason
    results.forEach((result, index) => {
        const file = toWrite[index];
        if (result.status === "fulfilled" && result.value === true) {
            // Double-check that the file is marked as completed
            dispatch({
                type: "FORCE_COMPLETE",
                payload: {
                    relativePath: file.relativePath,
                },
            });
        } else if (
            result.status === "rejected" ||
            (result.status === "fulfilled" && result.value === false)
        ) {
            // Mark as failed if rejected or returned false
            dispatch({
                type: "UPDATE_STATUS",
                payload: {
                    relativePath: file.relativePath,
                    status: "Failed",
                    error:
                        result.status === "rejected"
                            ? describeDownloadError(result.reason)
                            : undefined,
                },
            });
        }
    });
};

// Main function to download a folder
async function downloadFolder(
    assetId: string,
    databaseId: string,
    tree: FileTree,
    dispatch: any,
    flattenHierarchy = false,
    assetVersionId?: string,
    setSelectedFolderName?: (name: string) => void,
    notifyError: (title: string, description: string) => void = () => undefined
): Promise<void> {
    try {
        // Check if File System Access API is supported
        if (!("showDirectoryPicker" in window)) {
            notifyError(
                "Folder download not supported",
                "Your browser doesn't support the File System Access API. Please use a modern browser like Chrome or Edge."
            );
            return;
        }

        // Show directory picker
        // @ts-ignore
        const directoryHandle = await window.showDirectoryPicker();

        // Capture the selected folder name for display purposes
        if (setSelectedFolderName && directoryHandle.name) {
            setSelectedFolderName(directoryHandle.name);
        }

        // Flatten the file tree
        const files = flattenFileTree(tree);
        console.log(
            `Starting download of ${files.length} files in ${
                flattenHierarchy ? "flatten" : "preserve"
            } mode`
        );

        // Download all files in parallel
        await downloadFilesInParallel(
            assetId,
            databaseId,
            files,
            directoryHandle,
            dispatch,
            flattenHierarchy,
            assetVersionId
        );

        console.log("All downloads have been processed");
    } catch (error) {
        console.error("Error downloading folder:", error);

        // If the user cancelled the directory picker, don't show an error
        if (error instanceof DOMException && error.name === "AbortError") {
            return;
        }

        notifyError("Folder download failed", toastErrorMessage(error));
    }
}

// Convert file tree to table items
const convertFileTreeItemsToFileUploadTableItems = (fileTree: FileTree): FileUploadTableItem[] => {
    const allItems: FileUploadTableItem[] = [];

    const processNode = (node: FileTree) => {
        // If it's a file (no subtree or empty subtree)
        if (!node.isFolder && (!node.subTree || node.subTree.length === 0)) {
            // Ensure we have a valid size value
            const fileSize = node.size || 0;

            allItems.push({
                name: node.name,
                index: 0,
                size: fileSize,
                relativePath: node.relativePath,
                status: "Queued",
                progress: 0,
                startedAt: Date.now(),
                loaded: 0,
                total: fileSize, // Set total to the actual file size for proper progress calculation
                versionId: node.versionId || "", // Extract versionId from the node
            });
        } else {
            // Process each child node
            node.subTree.forEach((child) => processNode(child));
        }
    };

    processNode(fileTree);
    return allItems;
};

// Update indices for table items
const updateIndices = (fileUploadTableItems: FileUploadTableItem[]): FileUploadTableItem[] => {
    return fileUploadTableItems.map((item, index) => ({
        ...item,
        index,
    }));
};

// Reducer for managing download state
function assetDownloadReducer(
    state: FileUploadTableItem[],
    action: { type: string; payload: any }
): FileUploadTableItem[] {
    switch (action.type) {
        case "UPDATE_INDICES":
            return updateIndices(state);

        case "UPDATE_PROGRESS":
            return state.map((item) => {
                if (item.relativePath === action.payload.relativePath) {
                    // Prevent status regression - don't update if already completed
                    if (item.status === "Completed") {
                        console.log(
                            `Skipping progress update for completed file: ${item.relativePath}`
                        );
                        return item;
                    }

                    // Calculate progress safely. The download reaching its end is not the file
                    // written: the row stays below 100% and keeps its status until COMPLETE_FILE,
                    // so a write that fails after the download marks it Failed (#2124)
                    let progress = 0;
                    if (action.payload.total > 0) {
                        progress = Math.min(
                            Math.floor((action.payload.loaded / action.payload.total) * 100),
                            99
                        );
                    }
                    const newStatus = action.payload.status;

                    console.log(
                        `Progress update for ${item.relativePath}: ${progress}%, status: ${newStatus}`
                    );

                    return {
                        ...item,
                        status: newStatus,
                        size: action.payload.total,
                        progress: progress,
                        loaded: action.payload.loaded,
                        total: action.payload.total,
                    };
                } else {
                    return item;
                }
            });

        case "UPDATE_STATUS":
            return state.map((item) => {
                if (item.relativePath === action.payload.relativePath) {
                    // Prevent status regression from Completed to any other status
                    if (item.status === "Completed" && action.payload.status !== "Completed") {
                        console.log(
                            `Preventing status regression for completed file: ${item.relativePath}`
                        );
                        return item;
                    }

                    // If status is "Completed", ensure progress is 100%
                    const progress = action.payload.status === "Completed" ? 100 : item.progress;

                    console.log(
                        `Status update for ${item.relativePath}: ${action.payload.status}, progress: ${progress}%`
                    );

                    // A Failed row keeps a reason (the one given, else the one it has); any other status has none
                    const error =
                        action.payload.status === "Failed"
                            ? action.payload.error || item.error
                            : undefined;

                    return {
                        ...item,
                        status: action.payload.status,
                        progress: progress,
                        error,
                    };
                } else {
                    return item;
                }
            });

        case "COMPLETE_FILE":
            return state.map((item) => {
                if (item.relativePath === action.payload.relativePath) {
                    // Ensure we have valid values for loaded and total
                    const total = action.payload.total || item.total || 1;
                    const loaded = action.payload.loaded || total;

                    console.log(
                        `Completing file: ${item.relativePath}, loaded: ${loaded}, total: ${total}`
                    );

                    return {
                        ...item,
                        status: "Completed",
                        progress: 100, // Always set to 100% for completed files
                        loaded: loaded,
                        total: total,
                        error: undefined,
                    };
                } else {
                    return item;
                }
            });

        case "FORCE_COMPLETE":
            return state.map((item) => {
                if (item.relativePath === action.payload.relativePath) {
                    // Only force complete if not already completed
                    if (item.status === "Completed") {
                        console.log(
                            `File already completed, skipping force complete: ${item.relativePath}`
                        );
                        return item;
                    }

                    console.log(`Force completing file: ${item.relativePath}`);

                    // Force the item to be completed with 100% progress
                    return {
                        ...item,
                        status: "Completed",
                        progress: 100,
                        loaded: item.total || 1,
                        total: item.total || 1,
                    };
                } else {
                    return item;
                }
            });

        case "RESET_ITEMS":
            return action.payload.map((item: FileUploadTableItem) => ({
                ...item,
                status: "Queued",
                progress: 0,
                startedAt: Date.now(),
                loaded: 0,
                total: item.size || 0, // Preserve the file size information
                error: undefined,
                // versionId is preserved via the spread operator
            }));

        default:
            return state;
    }
}

// Detect duplicate file names when flattening hierarchy
const detectDuplicateFileNames = (files: FileTree[]): string[] => {
    const fileNameCounts = new Map<string, number>();
    const duplicates: string[] = [];

    files.forEach((file) => {
        const fileName = file.name;
        const count = fileNameCounts.get(fileName) || 0;
        fileNameCounts.set(fileName, count + 1);

        if (count === 1) {
            // This is the second occurrence, so it's a duplicate
            duplicates.push(fileName);
        }
    });

    return duplicates;
};

// Compute final download path based on mode and selected folder
const computeFinalDownloadPath = (
    file: FileUploadTableItem,
    selectedFolder: string,
    flattenMode: boolean
): string => {
    if (!selectedFolder) return "Select folder first";

    if (flattenMode) {
        // Flatten mode: just the filename in the selected folder
        return `${selectedFolder}/${file.name}`;
    } else {
        // Preserve mode: maintain the original path structure
        return `${selectedFolder}/${file.relativePath}`;
    }
};

// Main component
export default function AssetDownloadsPage() {
    const { state } = useLocation();
    const { databaseId, assetId } = useParams();
    const navigate = useNavigate();
    const toast = useToast();
    // `location.state` is null whenever this route is reached without an in-app navigation carrying it —
    // a bookmark, a shared link, or simply a browser refresh. Indexing it directly threw
    // "Cannot read properties of null (reading 'fileTree')" and the page died behind the error boundary,
    // whose Reload button repeats the same stateless navigation, so the user could not recover at all.
    // The next line already guarded `state?.assetName`, so the null case was anticipated one field over.
    const fileTree = (state as { fileTree?: FileTree } | null)?.fileTree;
    const [assetName, setAssetName] = useState<string>((state?.assetName as string) || "");
    usePageTitle(databaseId, assetName || assetId, "Download");
    const [resume, setResume] = useState(true);
    const [isDownloading, setIsDownloading] = useState(false);

    // Fetch asset name if not provided in navigation state
    useEffect(() => {
        if (!assetName && databaseId && assetId) {
            fetchAsset({ databaseId, assetId }).then((item: any) => {
                if (item && typeof item !== "string" && item !== false) {
                    setAssetName(item.assetName || "");
                }
            });
        }
    }, [databaseId, assetId, assetName]);

    // Toggle state for flatten hierarchy mode (default to true as requested)
    const [flattenHierarchy, setFlattenHierarchy] = useState(true);
    const [selectedFolderName, setSelectedFolderName] = useState<string>("");

    // Initialize table items. Falls back to an empty list when there is no tree, so every hook below
    // still runs unconditionally — the "no state" case is handled by an early return after the hooks,
    // which is the only placement that respects hook ordering.
    const fileUploadTableItems = fileTree
        ? convertFileTreeItemsToFileUploadTableItems(fileTree)
        : [];
    const [fileUploadTableItemsState, dispatch] = useReducer(
        assetDownloadReducer,
        fileUploadTableItems
    );

    // Check for duplicate file names when in flatten mode
    const flattenedFiles = fileTree ? flattenFileTree(fileTree) : [];
    const duplicateFileNames = flattenHierarchy ? detectDuplicateFileNames(flattenedFiles) : [];
    const hasDuplicates = duplicateFileNames.length > 0;
    // Keeping the asset's paths, a file named like another file's folder cannot be written (#2074)
    const pathCollision = flattenHierarchy
        ? null
        : fileFolderCollision(flattenedFiles.map((file) => file.relativePath));
    const downloadBlocked = flattenHierarchy ? hasDuplicates : pathCollision !== null;

    // Update final download paths when flatten mode or selected folder changes
    const updatedTableItems = fileUploadTableItemsState.map((item) => ({
        ...item,
        finalDownloadPath: computeFinalDownloadPath(item, selectedFolderName, flattenHierarchy),
    }));

    // Update indices when items change
    useEffect(() => {
        dispatch({ type: "UPDATE_INDICES", payload: null });
    }, [fileUploadTableItemsState.length]);

    // Handle download
    const handleDownload = async () => {
        // Unreachable without a tree — the early return above replaces the entire download UI, including
        // the button that calls this. Guarded rather than asserted with `!`, so the type stays honest if
        // that return is ever moved or removed.
        if (!fileTree || downloadBlocked) return;
        setIsDownloading(true);

        try {
            // Reset items if not resuming
            if (!resume) {
                dispatch({ type: "RESET_ITEMS", payload: fileUploadTableItems });
            }

            // Start download with flatten hierarchy parameter
            await downloadFolder(
                assetId!,
                databaseId!,
                fileTree,
                dispatch,
                flattenHierarchy,
                state?.assetVersionId,
                setSelectedFolderName,
                (title, description) => toast.error(title, { description })
            );

            console.log("Download process completed successfully");
        } catch (error) {
            console.error("Error during download process:", error);
        } finally {
            setIsDownloading(false);
            setResume(false);
        }
    };

    // Get download statistics
    const getDownloadStats = () => {
        const total = fileUploadTableItemsState.length;
        const completed = fileUploadTableItemsState.filter(
            (item) => item.status === "Completed"
        ).length;
        const failed = fileUploadTableItemsState.filter((item) => item.status === "Failed").length;
        const inProgress = fileUploadTableItemsState.filter(
            (item) => item.status === "In Progress"
        ).length;
        const queued = fileUploadTableItemsState.filter((item) => item.status === "Queued").length;

        return { total, completed, failed, inProgress, queued };
    };

    // Check if all downloads are complete
    const isAllComplete = () => {
        const stats = getDownloadStats();
        return stats.total > 0 && stats.completed + stats.failed === stats.total;
    };

    // Handle return to asset view
    const handleReturnToAsset = () => {
        navigate(`/databases/${databaseId}/assets/${encodeURIComponent(String(assetId))}`);
    };

    // Force completion of any stuck downloads
    const handleForceComplete = () => {
        fileUploadTableItemsState.forEach((item) => {
            if (item.status === "In Progress" || item.status === "Queued") {
                dispatch({
                    type: "FORCE_COMPLETE",
                    payload: { relativePath: item.relativePath },
                });
            }
        });
    };

    const stats = getDownloadStats();
    const allComplete = isAllComplete();
    // A failed row never shows as success: an error when nothing arrived, a warning otherwise
    const summaryStatus =
        stats.failed > 0
            ? allComplete && stats.completed === 0
                ? "error"
                : "warning"
            : allComplete
            ? "success"
            : "in-progress";

    // No router state means there is nothing to download: the folder tree is chosen in the file manager
    // and handed over on navigation, so it cannot be reconstructed from the URL alone. Placed after every
    // hook above, because an early return before them would change the hook order between renders.
    // A link back to the asset is the actionable part — telling the user the page is unusable without
    // saying where to go leaves them exactly as stuck as the crash did.
    if (!fileTree) {
        return (
            <Box padding={{ top: "xs", horizontal: "l" }}>
                <SpaceBetween direction="vertical" size="m">
                    <Header variant="h2">Nothing selected to download</Header>
                    <Box variant="p">
                        This page downloads a folder chosen in the {Synonyms.Asset} file manager, so
                        it cannot be opened directly, bookmarked, or reloaded. Open the{" "}
                        {Synonyms.asset} and start the download from its Files tab.
                    </Box>
                    <Button
                        variant="primary"
                        onClick={() =>
                            navigate(
                                `/databases/${databaseId}/assets/${encodeURIComponent(
                                    String(assetId)
                                )}`
                            )
                        }
                    >
                        Go to {Synonyms.Asset}
                    </Button>
                </SpaceBetween>
            </Box>
        );
    }

    return (
        <Box padding={{ top: "xs", horizontal: "l" }}>
            <SpaceBetween direction="vertical" size="xs">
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
                            text: assetName || assetId || "",
                            href:
                                "#/databases/" +
                                databaseId +
                                "/assets/" +
                                encodeURIComponent(String(assetId)),
                        },
                        { text: "Download", href: "" },
                    ]}
                    ariaLabel="Breadcrumbs"
                />
                <Container
                    header={<Header variant="h2">Downloading Folder ({fileTree.name})</Header>}
                >
                    <SpaceBetween size="l" direction="vertical">
                        {/* Download Mode Toggle */}
                        <Box>
                            <SpaceBetween size="m" direction="vertical">
                                <Toggle
                                    onChange={({ detail }) => setFlattenHierarchy(detail.checked)}
                                    checked={flattenHierarchy}
                                >
                                    {flattenHierarchy
                                        ? `Flatten ${Synonyms.Asset} Paths on Download`
                                        : `Keep ${Synonyms.Asset} Paths on Download`}
                                </Toggle>

                                {/* Error Alert for a file named like another file's folder */}
                                {pathCollision && (
                                    <Alert type="error" header="File and Folder With the Same Name">
                                        {`"${pathCollision.file}" is a file and "${pathCollision.other}" is in a folder of the same name, so they cannot both be downloaded with the ${Synonyms.asset}'s paths: no folder can hold a file and a folder of one name. Download the file and the folder separately, or switch to "Flatten ${Synonyms.Asset} Paths on Download".`}
                                    </Alert>
                                )}

                                {/* Error Alert for Duplicate Files */}
                                {flattenHierarchy && hasDuplicates && (
                                    <Alert type="error" header="Duplicate File Names Detected">
                                        The following files have duplicate names and cannot be
                                        downloaded in flatten mode: {duplicateFileNames.join(", ")}.{" "}
                                        {`Please switch to "Keep ${Synonyms.Asset} Paths on Download" mode or rename the conflicting files.`}
                                    </Alert>
                                )}
                            </SpaceBetween>
                        </Box>

                        <Box>
                            <SpaceBetween size="m" direction="vertical">
                                <SpaceBetween size="xs" direction="horizontal">
                                    <Button
                                        variant="primary"
                                        onClick={handleDownload}
                                        loading={isDownloading}
                                        disabled={isDownloading || downloadBlocked}
                                    >
                                        {resume ? "Start Download" : "Restart Download"}
                                    </Button>

                                    {!isDownloading && stats.inProgress > 0 && (
                                        <Button onClick={handleForceComplete}>
                                            Mark All as Complete
                                        </Button>
                                    )}

                                    {allComplete && (
                                        <Button onClick={handleReturnToAsset}>
                                            {`Return to View ${Synonyms.Asset}`}
                                        </Button>
                                    )}
                                </SpaceBetween>

                                <Box>
                                    <StatusIndicator type={summaryStatus}>
                                        {stats.completed} of {stats.total} files completed
                                        {stats.failed > 0 && `, ${stats.failed} failed`}
                                        {stats.inProgress > 0 &&
                                            `, ${stats.inProgress} in progress`}
                                    </StatusIndicator>
                                </Box>
                            </SpaceBetween>
                        </Box>

                        <FileUploadTable
                            allItems={updatedTableItems}
                            resume={resume}
                            onRetry={handleDownload}
                            mode={"Download"}
                        />
                    </SpaceBetween>
                </Container>
                <div style={{ paddingBottom: "20px" }} />
            </SpaceBetween>
        </Box>
    );
}
