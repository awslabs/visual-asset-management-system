/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The API routes the versions table's row buttons call, as `useAllowedRoutes().can()` names them.
 * Each button is gated on the route (and method) of its own action.
 */

/** A version's Edit: the Edit dialog's Save (PUT). */
export const EDIT_VERSION_ROUTE =
    "/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}";
/** A version's Archive: the Archive dialog (POST). */
export const ARCHIVE_VERSION_ROUTE =
    "/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/archive";
/** A version's Unarchive: the row's own request (POST). */
export const UNARCHIVE_VERSION_ROUTE =
    "/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/unarchive";
/** A version's Download, first step: the Download dialog reads the version's files (GET). */
export const GET_VERSION_ROUTE =
    "/database/{databaseId}/assets/{assetId}/getVersion/{assetVersionId}";
/** A version's Download, second step: the download page requests each file's link (POST). */
export const DOWNLOAD_ROUTE = "/database/{databaseId}/assets/{assetId}/download";
