/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";

export interface ViewerPluginConfig {
    id: string;
    name: string;
    description: string;
    componentPath: string;
    dependencyManager?: string;
    dependencyManagerClass?: string;
    dependencyManagerMethod?: string;
    dependencyCleanupMethod?: string;
    supportedExtensions: string[];
    supportsMultiFile: boolean;
    canFullscreen: boolean;
    priority: number;
    /**
     * Opens automatically in visualize mode when this viewer is the top-priority match among
     * several and no other match shares its priority. Off when absent: several matches then
     * show the viewer chooser.
     */
    autoSelect?: boolean;
    dependencies: string[];
    // Accepted but not read: every viewer loads on first use.
    loadStrategy: "lazy" | "eager";
    category: string;
    requiresPreprocessing?: boolean;
    isPreviewViewer?: boolean;
    customParameters?: Record<string, any>;
    featuresEnabledRestriction?: string[];
    enabled?: boolean;
    /**
     * Optional compare-mode capability. When present and `enabled`, this viewer is offered in
     * compare mode ("mode" === "compare" in PluginRegistry.getCompatibleViewers). A viewer without
     * this block is never surfaced in compare mode; the visualize path ignores it entirely unless
     * `compareOnly` is set, which removes the viewer from the visualize path altogether.
     */
    compareMode?: CompareModeConfig;
    /**
     * Optional dataset-mode capability. When present and `enabled`, this viewer is offered in
     * dataset mode ("mode" === "dataset" in PluginRegistry.getCompatibleViewers): it opens up to
     * `maxFiles` files of its types as one dataset. A viewer without this block is never offered
     * there; the visualize path ignores the block.
     */
    datasetMode?: DatasetModeConfig;
}

export interface DatasetModeConfig {
    /** Whether this viewer participates in dataset mode at all. */
    enabled: boolean;
    /** The most files one dataset may hold (1 to 1500, the bulk download route's key cap). */
    maxFiles: number;
}

/** What a dataset carries beyond its files: the time window and where each file starts. */
export interface DatasetContext {
    /** The window to show, in nanoseconds since the epoch, as decimal strings (exact in BigInt). */
    timeRange?: { startNs: string; endNs: string };
    /** Start time of each file in nanoseconds since the epoch, keyed by FileInfo.key. */
    fileStartNs?: Record<string, string>;
    /** An opaque id of whatever produced the dataset; core never reads it. */
    sourceId?: string;
}

export interface CompareModeConfig {
    /** Whether this viewer participates in compare mode at all. */
    enabled: boolean;
    /**
     * The viewer can ONLY compare: it reads `compareFiles` and has no single- or multi-file visualize
     * rendering. When true the visualize path never offers it (regardless of `supportsMultiFile` or
     * extension match), so a selection of N matching files does not surface a viewer that would
     * immediately fail with "needs exactly N files". Off when absent: compare capability is then
     * orthogonal to the viewer's visualize capability.
     */
    compareOnly?: boolean;
    /** Minimum number of files the compare view accepts (inclusive). */
    minFiles: number;
    /** Maximum number of files the compare view accepts (inclusive). */
    maxFiles: number;
    /** Allow comparing N versions of a SINGLE file (one asset-relative key, distinct versionIds). */
    allowSameFileDifferentVersions: boolean;
    /** Allow comparing N DISTINCT files (different asset-relative keys). */
    allowDifferentFiles: boolean;
    /**
     * Allow entries that belong to DIFFERENT assets (or databases). Off when absent: a viewer must
     * opt in because each entry is then fetched under its own asset and authorized independently
     * (Casbin, per asset), so the viewer has to render a per-entry "not authorized / unavailable"
     * state rather than a single failure for the whole comparison.
     */
    allowCrossAsset?: boolean;
}

export interface ViewerPluginProps {
    assetId: string;
    databaseId: string;
    assetKey?: string;
    multiFileKeys?: string[];
    /** Per-file context for multi-file viewing (Decision #3). When present, viewers must
     *  build each file's stream URL from that file's own assetId/databaseId rather than the
     *  shared top-level pair — this is what lets a multi-file selection span assets. Indices
     *  align with multiFileKeys. Falls back to top-level assetId/databaseId when absent. */
    multiFiles?: FileInfo[];
    /** The one file being viewed (set only for a single-file selection): its size and generated
     *  preview key, as the host listed them. Absent when the host did not have them. */
    fileInfo?: FileInfo;
    versionId?: string;
    assetVersionId?: string;
    viewerMode: string;
    onViewerModeChange: (mode: string) => void;
    onDeletePreview?: () => void;
    isPreviewFile?: boolean;
    customParameters?: Record<string, any>;
    /** True when the viewer is being rendered in compare mode. Viewers that declare
     *  `compareMode.enabled` should read `compareFiles` (ordered) instead of the single-file props. */
    compareMode?: boolean;
    /** Ordered files to compare (compare mode only). Order is significant — index 0 is the base /
     *  "left" side. Each entry is a fully resolved {databaseId, assetId, key, versionId?}: DynamicViewer
     *  fills a missing per-entry database/asset from its top-level props before handing the list over,
     *  so a viewer fetches each entry under ITS OWN asset (never the shared top-level pair) and treats a
     *  missing versionId as "latest". Entries may span assets when the viewer declares
     *  `compareMode.allowCrossAsset`; each asset is authorized independently, so a viewer must handle a
     *  per-entry 401/403/410 without collapsing the other entries. */
    compareFiles?: FileInfo[];
    /** True when the viewer is rendered in dataset mode. Viewers that declare `datasetMode.enabled`
     *  read `datasetFiles`; dataset mode leaves `fileInfo` unset. */
    datasetMode?: boolean;
    /** The ordered files of the dataset (dataset mode only), each fully resolved
     *  {databaseId, assetId, key, versionId?}. `key` is the file's path in its asset with its
     *  leading `/`, sent to the bulk download route as given. */
    datasetFiles?: FileInfo[];
    /** The dataset's time window and per-file start times (dataset mode only). */
    datasetContext?: DatasetContext;
}

export interface FileInfo {
    filename: string;
    key: string;
    isDirectory: boolean;
    /** Per-file owning asset (Decision #3). Optional: when absent, the viewer falls back to
     *  the top-level assetId/databaseId passed to FileViewerModal/DynamicViewer. */
    assetId?: string;
    /** Per-file owning database (Decision #3). See assetId note above. */
    databaseId?: string;
    versionId?: string;
    size?: number;
    dateCreatedCurrentVersion?: string;
    isArchived?: boolean;
    primaryType?: string | null;
    previewFile?: string;
}

export interface ViewerConfig {
    viewers: ViewerPluginConfig[];
}

export interface ViewerOption {
    text: string;
    id: string;
    description?: string;
}
