import {
    createContext,
    useContext,
    useEffect,
    useReducer,
    useState,
    useRef,
    useCallback,
    lazy,
    Suspense,
} from "react";
import { useParams } from "react-router";
import { Alert } from "@cloudscape-design/components";
import { AssetDetailContext, AssetDetailContextType } from "../../context/AssetDetailContext";
import { useAssetArchived } from "../../context/ArchivedAssetContext";
import { fetchAssetS3FilesStreaming } from "../../services/APIService";
import { usageMetricsEnabled } from "../usageMetrics/usageMetricsView";
import { fetchFileInfo } from "../../services/APIService";
import AssetPreviewModal from "./modals/AssetPreviewModal";
import { DirectoryTree, FileManagerContext } from "./components/FileTreeView";
import { FileDetailsPanel } from "./components/FileDetailsPanel";
import { ResizableSplitter } from "./components/ResizableSplitter";
import {
    FileKey,
    FileManagerState,
    FileManagerContextType,
    EnhancedFileManagerProps,
} from "./types/FileManagerTypes";
import {
    addFiles,
    normalizeFileManagerPath,
    resolveFileManagerPath,
} from "./utils/FileManagerUtils";
import { fileManagerReducer } from "./utils/FileManagerReducer";
import "./EnhancedFileManager.css";

// The execution quick view belongs to the orchestration module (Tailwind + Radix). It is
// lazy-loaded so this Cloudscape bundle does not pull that module in until a provenance link is
// followed; its drawer portals to document.body under `.orchestration-root`, which keeps the
// module's styles scoped and paints it above the Cloudscape layout (see components/zLayers.ts).
const ExecutionQuickView = lazy(
    () => import("../../features/orchestration/executions/ExecutionQuickView")
);

// Main Component
export function EnhancedFileManager({
    assetName,
    assetFiles = [],
    filePathToNavigate,
    assetVersionId,
    onSelectedPathChange,
}: EnhancedFileManagerProps) {
    const { databaseId, assetId } = useParams();
    const { state: assetDetailState } = useContext(AssetDetailContext) as AssetDetailContextType;
    // An archived asset is listed with showArchived, shows its (all archived) files, and is
    // read-only like a version view.
    const assetArchived = useAssetArchived();

    const initialTree = {
        name: assetName || "Loading...",
        displayName: assetName || "Loading...",
        relativePath: "/",
        keyPrefix: "/",
        level: 0,
        expanded: true,
        subTree: [],
    };

    const initialState: FileManagerState = {
        fileTree: initialTree,
        unfilteredFileTree: initialTree,
        selectedItem: null,
        selectedItems: [],
        selectedItemPath: null,
        selectedItemPaths: [],
        multiSelectMode: false,
        lastSelectedIndex: -1,
        assetId: assetId!,
        databaseId: databaseId!,
        loading: false,
        loadingPhase: "initial",
        loadingProgress: { current: 0, total: null },
        error: null,
        searchTerm: "",
        searchResults: [],
        isSearching: false,
        refreshTrigger: 0,
        showArchived: assetArchived,
        showNonIncluded: false,
        flattenedItems: [],
        totalAssetSize: 0,
        paginationTokens: { basic: null, detailed: null },
        expandedFolders: new Set<string>(),
        readOnly: !!assetVersionId || assetArchived,
        assetVersionId: assetVersionId,
    };

    const [state, dispatch] = useReducer(fileManagerReducer, initialState);

    // Track if we're currently loading to prevent duplicate loads
    const loadingRef = useRef(false);
    const hasInitializedRef = useRef(false);
    // The deep-link path that was last selected. Keyed on the path rather than a one-shot flag so a
    // new `?filePath=` on an already loaded listing selects its target as well.
    const navigatedPathRef = useRef<string | null>(null);

    // Update the tree name when assetName prop changes
    useEffect(() => {
        if (assetName && assetName !== state.fileTree.name) {
            console.log("📝 Updating tree name from", state.fileTree.name, "to", assetName);
            // Rename only: the name arrives from its own fetch, often after the listing is already
            // interactive, and a FETCH_SUCCESS here would clear the selection under the user.
            dispatch({ type: "SET_TREE_NAME", payload: assetName });
        }
    }, [assetName]);

    // Handle filePathToNavigate after basic data loading is complete
    useEffect(() => {
        if (!filePathToNavigate) return;
        // Compared in tree form, so a link without the leading slash and the slash form the
        // selection callback writes back name the same target.
        const targetPath = normalizeFileManagerPath(filePathToNavigate);
        // The parent writes `?filePath=` back from our own selection callback, so a path that is
        // already selected — or any path while a multi-selection is active — counts as navigated
        // without re-dispatching SELECT_ITEM, which would collapse the user's selection.
        if (
            state.multiSelectMode ||
            (state.selectedItem &&
                normalizeFileManagerPath(state.selectedItem.relativePath) === targetPath)
        ) {
            navigatedPathRef.current = targetPath;
            return;
        }
        // Only proceed if:
        // 1. This path has not been navigated to yet
        // 2. The basic listing has landed (the tree holds every file from basic-complete on; the
        //    detailed phase only enriches it, and on a large asset it streams for many seconds, so
        //    waiting for `complete` would leave a deep link pointing at the previous selection)
        // 3. We're not in legacy mode (assetFiles is empty)
        if (
            navigatedPathRef.current !== targetPath &&
            (state.loadingPhase === "basic-complete" ||
                state.loadingPhase === "detailed-loading" ||
                state.loadingPhase === "complete") &&
            (!assetFiles || assetFiles.length === 0)
        ) {
            console.log("🎯 Attempting to navigate to:", filePathToNavigate);

            // Find the file or folder in the tree by path
            const targetFile = resolveFileManagerPath(state.fileTree, filePathToNavigate);

            if (targetFile) {
                console.log("✅ Found target file, selecting:", targetFile.relativePath);
                // First, expand all parent folders leading to this file
                dispatch({
                    type: "EXPAND_PATH_TO_ITEM",
                    payload: { path: targetFile.relativePath },
                });
                // Then select the file
                dispatch({ type: "SELECT_ITEM", payload: { item: targetFile } });
                // Mark as navigated
                navigatedPathRef.current = targetPath;
            } else {
                console.log("❌ Target file not found:", filePathToNavigate);
                // File not found - show non-blocking error
                dispatch({
                    type: "SET_ERROR",
                    payload: `File path "${filePathToNavigate}" does not exist in this asset.`,
                });

                // Clear error after 5 seconds
                setTimeout(() => {
                    dispatch({ type: "CLEAR_ERROR", payload: null });
                }, 5000);

                // Still select root so user can browse
                dispatch({ type: "SELECT_ITEM", payload: { item: state.fileTree } });
                // Mark as navigated to prevent retrying
                navigatedPathRef.current = targetPath;
            }
        }
    }, [
        filePathToNavigate,
        state.loadingPhase,
        state.fileTree,
        state.selectedItem,
        state.multiSelectMode,
        assetFiles,
    ]);

    // Auto-select the root (top) asset node once loading completes when no
    // filePathToNavigate deep-link is supplied. The filePathToNavigate effect
    // above owns selection when a path is given; this covers the plain
    // open-the-asset case (streaming mode never selects a default node on its
    // own). One-shot per asset load: MERGE_FILES re-derives selectedItem from
    // selectedItemPath on every streaming page and cannot resolve the synthetic
    // root path "/", so it cycles selectedItem back to null — without this
    // latch the effect would re-fire on every page and loop.
    const hasAutoSelectedRootRef = useRef(false);
    useEffect(() => {
        if (
            !filePathToNavigate &&
            !hasAutoSelectedRootRef.current &&
            !state.selectedItem &&
            !state.multiSelectMode &&
            state.loadingPhase === "complete"
        ) {
            hasAutoSelectedRootRef.current = true;
            dispatch({ type: "SELECT_ITEM", payload: { item: state.fileTree } });
        }
    }, [
        filePathToNavigate,
        state.selectedItem,
        state.multiSelectMode,
        state.loadingPhase,
        state.fileTree,
    ]);

    // Re-arm the one-shot root auto-select whenever the asset or version
    // changes (both reset loading and reload the tree from scratch).
    useEffect(() => {
        hasAutoSelectedRootRef.current = false;
    }, [assetId, assetVersionId]);

    // Notify the parent whenever the active selection path changes so the
    // asset detail page can keep the URL `?filePath=` query param in sync.
    // We watch `state.selectedItem` (rather than `selectedItemPath`, which
    // is only populated for legacy single-selection writes) because every
    // SELECT_ITEM / TOGGLE / RANGE_SELECT path updates `selectedItem` in
    // the reducer. A multi-selection has no single-path representation, so
    // it reports `null` (clearing the param); returning to a single
    // selection restores it. Skip while nothing has ever been selected
    // (initial load before the deep-link navigation has settled) to avoid
    // clobbering an inbound `?filePath=` query param before its target is
    // selected.
    const lastNotifiedPathRef = useRef<string | null | undefined>(undefined);
    useEffect(() => {
        if (!onSelectedPathChange) return;
        const selectedPath = state.multiSelectMode
            ? null
            : state.selectedItem?.relativePath ?? null;
        // The synthetic root node ("/") is not a file deep-link — report null so
        // it never lands in the URL as `?filePath=/` (which would feed back in as
        // a filePathToNavigate and fight the auto-select of the root).
        const path = selectedPath === "/" ? null : selectedPath;
        if (path === null && lastNotifiedPathRef.current === undefined) return;
        if (lastNotifiedPathRef.current === path) return;
        lastNotifiedPathRef.current = path;
        onSelectedPathChange(path);
    }, [state.selectedItem, state.multiSelectMode, onSelectedPathChange]);

    // Handle assetId changes - reset and reload data for new asset
    useEffect(() => {
        // Only trigger refresh if we've already initialized (not on first mount)
        // This prevents double-loading on initial render
        if (hasInitializedRef.current && assetId) {
            console.log("🔄 Asset ID changed to:", assetId, "- resetting and reloading...");

            // Reset all tracking flags
            hasInitializedRef.current = false;
            loadingRef.current = false;
            navigatedPathRef.current = null;

            // Trigger refresh to reload data for new asset
            dispatch({ type: "REFRESH_FILES", payload: null });
        }
    }, [assetId]);

    // Handle assetVersionId changes - reset and reload files for the selected version
    const prevVersionIdRef = useRef(assetVersionId);
    useEffect(() => {
        // Update readOnly state and assetVersionId based on version selection
        dispatch({
            type: "SET_READ_ONLY",
            payload: { readOnly: !!assetVersionId || assetArchived, assetVersionId },
        });

        if (prevVersionIdRef.current !== assetVersionId && hasInitializedRef.current) {
            console.log(
                "🔄 Asset version changed to:",
                assetVersionId || "LATEST (Non-Versioned)",
                "- reloading..."
            );
            prevVersionIdRef.current = assetVersionId;

            // Reset tracking flags
            hasInitializedRef.current = false;
            loadingRef.current = false;

            // Trigger refresh to reload files for the selected version
            dispatch({ type: "REFRESH_FILES", payload: null });
        } else {
            prevVersionIdRef.current = assetVersionId;
        }
    }, [assetVersionId]);

    // Set while the file manager is unmounted (the asset page navigated away, for example after a
    // permanent delete): a running load then requests no further page and starts no later phase
    const unmountedRef = useRef(false);
    useEffect(() => {
        unmountedRef.current = false;
        return () => {
            unmountedRef.current = true;
        };
    }, []);

    // Function to load files with streaming pagination
    const loadFilesStreaming = useCallback(
        async (basic: boolean, showArchived: boolean) => {
            if (!databaseId || !assetId || unmountedRef.current) return;

            const phase = basic ? "basic-loading" : "detailed-loading";

            try {
                const stream = (fetchAssetS3FilesStreaming as any)({
                    databaseId,
                    assetId,
                    includeArchived: showArchived,
                    basic,
                    assetVersionId,
                    showArchived: assetArchived,
                    // Per-file usage counters ride on the detailed pages only, and only when the
                    // USAGEMETRICS switch is on; the API still decides what each caller receives.
                    includeMetrics: !basic && usageMetricsEnabled() && !assetArchived,
                });

                for await (const page of stream) {
                    if (unmountedRef.current) {
                        break;
                    }
                    if (!page.success) {
                        // Console logging only: a % specifier in the interpolated value can at most
                        // garble this one log line; nothing is executed, stored or returned from
                        // it.
                        // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                        console.error(`Error in ${phase}:`, page.error);
                        dispatch({
                            type: "SET_ERROR",
                            payload: page.error || "Failed to load files",
                        });
                        break;
                    }

                    // Merge files into tree immediately
                    dispatch({
                        type: "MERGE_FILES",
                        payload: {
                            files: page.items,
                            loadingPhase: phase,
                            loadingProgress: {
                                current: page.pageNumber,
                                total: page.isLastPage ? page.pageNumber : null,
                            },
                            paginationTokens: {
                                basic: basic ? page.nextToken : null,
                                detailed: !basic ? page.nextToken : null,
                            },
                        },
                    });

                    if (page.isLastPage) {
                        break;
                    }
                }

                // Update phase to complete
                const nextPhase = basic ? "basic-complete" : "complete";
                console.log(`📊 Dispatching SET_LOADING_PHASE: ${nextPhase}`);
                dispatch({
                    type: "SET_LOADING_PHASE",
                    payload: {
                        phase: nextPhase,
                    },
                });
            } catch (error) {
                if (unmountedRef.current) {
                    return;
                }
                // Console logging only: a % specifier in the interpolated value can at most garble
                // this one log line; nothing is executed, stored or returned from it.
                // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                console.error(`Error in ${phase}:`, error);
                dispatch({
                    type: "SET_ERROR",
                    payload: `Failed to load files: ${error}`,
                });
            } finally {
                // CRITICAL: Always reset loadingRef when detailed loading completes
                // This ensures the flag is reset even if there are errors or state changes during tab switching
                if (!basic) {
                    loadingRef.current = false;
                }
            }
        },
        [databaseId, assetId, assetVersionId, assetArchived]
    );

    // Initial load of files with streaming
    useEffect(() => {
        // Prevent duplicate loads
        if (loadingRef.current) {
            console.log("⚠️ Skipping load - already loading (loadingRef.current = true)");
            return;
        }
        if (!databaseId || !assetId) return;

        // If assetFiles prop is provided (legacy mode), use it
        if (assetFiles && assetFiles.length > 0) {
            // Apply filters based on state
            let filteredFiles = assetFiles;

            // Filter out archived files if showArchived is false
            if (!state.showArchived) {
                filteredFiles = filteredFiles.filter((file) => !file.isArchived);
            }

            // Filter for non-included files if showNonIncluded is true
            if (state.showNonIncluded) {
                filteredFiles = filteredFiles.filter(
                    (file) => file.currentAssetVersionFileVersionMismatch
                );
            }

            const fileTree = addFiles(filteredFiles, initialState.fileTree);
            dispatch({ type: "FETCH_SUCCESS", payload: fileTree });

            // Handle file path navigation if provided
            if (filePathToNavigate) {
                // Find the file or folder in the tree by path
                const targetFile = resolveFileManagerPath(fileTree, filePathToNavigate);

                if (targetFile) {
                    // First, expand all parent folders leading to this file
                    dispatch({
                        type: "EXPAND_PATH_TO_ITEM",
                        payload: { path: targetFile.relativePath },
                    });
                    // Then select the file
                    dispatch({ type: "SELECT_ITEM", payload: { item: targetFile } });
                } else {
                    // File not found - show non-blocking error
                    dispatch({
                        type: "SET_ERROR",
                        payload: `File path "${filePathToNavigate}" does not exist in this asset.`,
                    });

                    // Clear error after 5 seconds
                    setTimeout(() => {
                        dispatch({ type: "CLEAR_ERROR", payload: null });
                    }, 5000);

                    // Still select root so user can browse
                    dispatch({ type: "SELECT_ITEM", payload: { item: fileTree } });
                }
            } else if (
                // If there's exactly 1 file, select it by default
                assetFiles.length === 1 &&
                !assetFiles[0].isFolder &&
                !assetFiles[0].key.endsWith("/")
            ) {
                // Find the file in the tree
                const singleFile = fileTree.subTree.find(
                    (item) =>
                        item.keyPrefix === assetFiles[0].key &&
                        !item.isFolder &&
                        item.subTree.length === 0
                );

                if (singleFile) {
                    dispatch({ type: "SELECT_ITEM", payload: { item: singleFile } });
                } else {
                    // If we can't find the file directly (might be in a subfolder), select the root
                    dispatch({ type: "SELECT_ITEM", payload: { item: fileTree } });
                }
            } else {
                // Select the root item by default
                dispatch({ type: "SELECT_ITEM", payload: { item: fileTree } });
            }
            return;
        }

        // New streaming mode
        loadingRef.current = true;

        const loadFiles = async () => {
            // Initialize loading state FIRST to store selection paths
            dispatch({ type: "INIT_LOADING", payload: null });

            // Phase 1: Load basic data
            await loadFilesStreaming(true, state.showArchived);
            if (unmountedRef.current) {
                loadingRef.current = false;
                return;
            }

            // Phase 2: Load detailed data
            await loadFilesStreaming(false, state.showArchived);

            // loadingRef is reset in loadFilesStreaming when detailed phase completes
            hasInitializedRef.current = true;
        };

        // Only run once on mount
        if (!hasInitializedRef.current) {
            loadFiles().catch((error) => {
                console.error("Error in initial load:", error);
                loadingRef.current = false;
                hasInitializedRef.current = false;
            });
        }
    }, [databaseId, assetId]);

    // Handle refreshing files when refreshTrigger changes
    useEffect(() => {
        // Skip the initial render
        if (state.refreshTrigger === 0) {
            return;
        }

        // IMPORTANT: Don't check loadingRef here for refresh
        // The REFRESH_FILES action is triggered by user clicking the refresh button
        // We should always honor that request and reset loadingRef
        loadingRef.current = true;

        const refreshFiles = async () => {
            try {
                // Initialize loading state FIRST
                dispatch({ type: "INIT_LOADING", payload: null });

                // Reset tree to empty state with current assetName (keeps loading active)
                dispatch({
                    type: "RESET_TREE",
                    payload: {
                        name: assetName,
                        displayName: assetName,
                        relativePath: "/",
                        keyPrefix: "/",
                        level: 0,
                        expanded: true,
                    },
                });

                // Phase 1: Load basic data
                await loadFilesStreaming(true, state.showArchived);

                // Phase 2: Load detailed data
                await loadFilesStreaming(false, state.showArchived);

                // loadingRef is reset in loadFilesStreaming when detailed phase completes
                // Mark as initialized so subsequent version/refresh changes can trigger reloads
                hasInitializedRef.current = true;
            } catch (error) {
                console.error("Error refreshing files:", error);
                dispatch({
                    type: "FETCH_ERROR",
                    payload: "Failed to refresh files. Please try again.",
                });
                // Reset on error
                loadingRef.current = false;
                hasInitializedRef.current = true;
            }
        };

        refreshFiles();
    }, [state.refreshTrigger, state.assetId, state.databaseId, state.showArchived, assetName]);

    // State for the preview modal
    const [showPreviewModal, setShowPreviewModal] = useState(false);

    // The workflow execution whose quick view is open, opened from a file's provenance link.
    const [quickViewExecutionId, setQuickViewExecutionId] = useState<string | null>(null);
    const onViewExecution = useCallback(
        (executionId: string) => setQuickViewExecutionId(executionId),
        []
    );

    return (
        <FileManagerContext.Provider value={{ state, dispatch, onViewExecution }}>
            {/* Non-blocking error alert */}
            {state.error && (
                <Alert
                    type="warning"
                    dismissible
                    onDismiss={() => dispatch({ type: "CLEAR_ERROR", payload: null })}
                    header="File Navigation"
                >
                    {state.error}
                </Alert>
            )}

            <div className="enhanced-file-manager">
                <ResizableSplitter
                    leftPanel={<DirectoryTree />}
                    rightPanel={<FileDetailsPanel />}
                    initialLeftWidth={300}
                    minLeftWidth={250}
                    maxLeftWidth={600}
                />
            </div>

            {/* Asset Preview Modal */}
            <AssetPreviewModal
                visible={showPreviewModal}
                onDismiss={() => setShowPreviewModal(false)}
                assetId={assetId || ""}
                databaseId={databaseId || ""}
                previewKey={
                    assetDetailState?.previewLocation?.Key ||
                    (assetDetailState?.previewLocation as any)?.key
                }
                assetName={assetName}
            />

            {/* Execution quick view — mounted only once a provenance link is followed, so the
                orchestration chunk is never fetched otherwise. */}
            {quickViewExecutionId && (
                <Suspense fallback={null}>
                    <ExecutionQuickView
                        open={!!quickViewExecutionId}
                        onClose={() => setQuickViewExecutionId(null)}
                        executionId={quickViewExecutionId}
                    />
                </Suspense>
            )}
        </FileManagerContext.Provider>
    );
}

// We don't need to export the context from here since it's already exported from FileTreeView
