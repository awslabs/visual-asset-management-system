/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

// Viewer manifest for the add-on viewers: the optional add-ons' viewers (Physna, Miris Spatial
// Streaming, offered with MIRIS_ADDON and ALLOWUNSAFEEVAL, and the Asset Data Catalog viewers:
// the Parquet Table, Time-Series Chart and Image Set viewers) and the licensed viewers (VNTANA,
// VEERUM), which ship disabled.
// Same shape as manifest.ts; PluginRegistry merges both, and config/addonViewerConfig.json holds
// the matching viewer entries.

export const ADDON_VIEWER_COMPONENTS = {
    "./viewers/VntanaViewerPlugin/VntanaViewerComponent":
        "VntanaViewerPlugin/VntanaViewerComponent",
    "./viewers/VeerumViewerPlugin/VeerumViewerComponent":
        "VeerumViewerPlugin/VeerumViewerComponent",
    "./viewers/PhysnaViewerPlugin/PhysnaViewerComponent":
        "PhysnaViewerPlugin/PhysnaViewerComponent",
    "./viewers/MirisStreamViewerPlugin/MirisStreamViewerComponent":
        "MirisStreamViewerPlugin/MirisStreamViewerComponent",
    "./viewers/ParquetTableViewerPlugin/ParquetTableViewerComponent":
        "ParquetTableViewerPlugin/ParquetTableViewerComponent",
    "./viewers/TimeseriesChartViewerPlugin/TimeseriesChartViewerComponent":
        "TimeseriesChartViewerPlugin/TimeseriesChartViewerComponent",
    "./viewers/ImageSetViewerPlugin/ImageSetViewerComponent":
        "ImageSetViewerPlugin/ImageSetViewerComponent",
} as const;

export const ADDON_DEPENDENCY_MANAGERS = {
    "./viewers/VntanaViewerPlugin/dependencies": "VntanaViewerPlugin/dependencies",
    "./viewers/VeerumViewerPlugin/dependencies": "VeerumViewerPlugin/dependencies",
    "./viewers/MirisStreamViewerPlugin/dependencies": "MirisStreamViewerPlugin/dependencies",
} as const;
