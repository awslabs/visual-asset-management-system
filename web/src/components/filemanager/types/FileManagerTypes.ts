// Types and interfaces for the File Manager components

import type { MetricsById } from "../../../services/UsageMetricsService";

export interface FileKey {
    fileName: string;
    key: string;
    relativePath: string;
    isFolder: boolean;
    size?: number;
    dateCreatedCurrentVersion: string;
    versionId: string;
    storageClass?: string;
    isArchived: boolean;
    currentAssetVersionFileVersionMismatch?: boolean;
    isPermanentlyDeleted?: boolean;
    primaryType?: string | null;
    previewFile?: string;
    changeSource?: string;
    changeUserId?: string;
    changeWorkflowId?: string;
    changeWorkflowExecutionId?: string;
    relocatedBy?: string;
    /** Usage counters (includeMetrics); null when the API could not read them. */
    metrics?: MetricsById | null;
}

export interface FileTree {
    name: string;
    displayName: string;
    relativePath: string;
    keyPrefix: string;
    level: number;
    expanded: boolean;
    subTree: FileTree[];
    isFolder?: boolean;
    size?: number;
    dateCreatedCurrentVersion?: string;
    versionId?: string;
    isArchived?: boolean;
    currentAssetVersionFileVersionMismatch?: boolean;
    isPermanentlyDeleted?: boolean;
    primaryType?: string | null;
    previewFile?: string;
    changeSource?: string;
    changeUserId?: string;
    changeWorkflowId?: string;
    changeWorkflowExecutionId?: string;
    relocatedBy?: string;
    metrics?: MetricsById | null;
}

export type LoadingPhase =
    | "initial"
    | "basic-loading"
    | "basic-complete"
    | "detailed-loading"
    | "complete";

export interface FileManagerStateValues {
    fileTree: FileTree; // Displayed tree (may be filtered)
    unfilteredFileTree: FileTree; // Unfiltered tree (always contains all data)
    selectedItem: FileTree | null;
    selectedItems: FileTree[]; // Array of selected items for multi-selection
    selectedItemPath: string | null; // Path of selected item for preservation during updates
    selectedItemPaths: string[]; // Paths of selected items for preservation during updates
    multiSelectMode: boolean; // Track if we're in multi-select mode
    lastSelectedIndex: number; // For shift-click range selection
    assetId: string;
    databaseId: string;
    loading: boolean;
    loadingPhase: LoadingPhase; // Track which phase of loading we're in
    loadingProgress: { current: number; total: number | null }; // Track loading progress
    error: string | null;
    searchTerm: string;
    searchResults: FileTree[];
    isSearching: boolean;
    refreshTrigger: number; // Used to trigger a refresh of the file list
    showArchived: boolean; // Toggle to show/hide archived files
    showNonIncluded: boolean; // Toggle to show/hide non-included files
    flattenedItems: FileTree[]; // Flattened array of all items for shift-selection
    totalAssetSize: number; // Total size of all files in the asset (excluding folders)
    paginationTokens: { basic: string | null; detailed: string | null }; // Track pagination tokens
    expandedFolders: Set<string>; // Set of relativePath strings for expanded folders
    readOnly: boolean; // When true, hide mutating actions (version browsing mode)
    assetVersionId?: string; // The asset version ID being viewed (undefined = latest)
}

export type FileManagerState = FileManagerStateValues;

export interface FileManagerAction {
    type: string;
    payload: any;
}

export type FileManagerContextType = {
    state: FileManagerState;
    dispatch: React.Dispatch<FileManagerAction>;
    // Opens the execution quick view for the workflow execution that wrote a file version.
    // Provided by EnhancedFileManager, which hosts the panel; absent in hosts that do not.
    onViewExecution?: (executionId: string) => void;
};

// Props interfaces for components
export interface TreeItemProps {
    item: FileTree;
}

export interface SearchResultsProps {
    // No additional props needed - uses context
}

export interface DirectoryTreeProps {
    // No additional props needed - uses context
}

export interface FileInfoPanelProps {
    // No additional props needed - uses context
}

export interface CreateFolderModalProps {
    visible: boolean;
    onDismiss: () => void;
    onSubmit: (folderName: string) => void;
    parentFolder: string;
    isLoading: boolean;
    // Error from the last create request, shown until the name is edited.
    submitError?: string;
}

export interface EnhancedFileManagerProps {
    assetName: string;
    assetFiles?: FileKey[];
    filePathToNavigate?: string; // Optional file path to navigate to and select
    assetVersionId?: string; // Optional version ID to filter files by a specific asset version
    /**
     * Notifies the parent every time the user-selected file/folder path
     * changes (including transitioning to/from the asset root "/").
     * Receives `null` when nothing is selected. The asset detail page uses
     * this to keep the URL `?filePath=` query param in sync so the page
     * is refresh- and share-safe.
     */
    onSelectedPathChange?: (path: string | null) => void;
}

export interface SetPrimaryTypeModalProps {
    visible: boolean;
    onDismiss: () => void;
    selectedFiles: FileTree[];
    databaseId: string;
    assetId: string;
    onSuccess: () => void;
}
