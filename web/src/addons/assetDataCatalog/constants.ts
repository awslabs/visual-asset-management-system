/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { appCache } from "../../services/appCache";
import { normalizeFeaturesEnabled } from "../../common/constants/featuresEnabled";
import Synonyms from "../../synonyms";
import { addonFeaturesEnabled } from "../addonFeatures";

/** Whether this deployment publishes the Asset Data Catalog switch (read from the cached config). */
export function isAssetDataCatalogFeatureEnabled(): boolean {
    return normalizeFeaturesEnabled(appCache.getItem("config")?.featuresEnabled).includes(
        addonFeaturesEnabled.ASSET_DATA_CATALOG_ADDON
    );
}

/**
 * The plain-words text of each catalog pipeline code the status route reports in `failureReason`.
 * The keys are the thirteen PascalCase codes of catalogConstants.py (a test reads that file).
 */
export const FAILURE_REASON_TEXT: Record<string, string> = {
    AssetNotSetForDataCatalog: `This ${Synonyms.asset} is not set for Data Catalog.`,
    DataCatalogFolderConflict: `The ${Synonyms.asset} has a catalog/ folder without a valid catalog/schema.json.`,
    DataCatalogSchemaIncompatible: `The ${Synonyms.asset}'s data does not match its catalog schema.`,
    DataCatalogBucketKeyNotConfigured: `The ${Synonyms.asset}'s bucket is not configured for Data Catalog. Contact your administrator.`,
    DataCatalogAssetLocationNotSupported: `This ${Synonyms.asset}'s storage location is not supported by Data Catalog.`,
    DataCatalogCommitConflict: `The catalog changed while this build was committing. Reprocess the ${Synonyms.asset}.`,
    DataCatalogCommitFailed: `The catalog build failed while committing. Reprocess the ${Synonyms.asset}.`,
    DataCatalogAssetBucketCrossRegion: `This ${Synonyms.asset}'s bucket is in another AWS Region, which Data Catalog does not support.`,
    DataCatalogAssetBucketNotVersioned: `This ${Synonyms.asset}'s bucket does not have S3 versioning enabled, which Data Catalog requires. Contact your administrator.`,
    DataCatalogTemplateValueInvalid:
        "The Data Catalog system template holds an invalid value. Contact your administrator.",
    DataCatalogTableRegistrationFailed: `Some of this ${Synonyms.asset}'s tables could not be registered. The latest catalog report names them.`,
    DataCatalogGlueCatalogAccessDenied:
        "Data Catalog cannot use this account's AWS Glue Data Catalog. Contact your administrator.",
    DataCatalogAssetLocationShared: `Another ${Synonyms.asset} is stored at this ${Synonyms.asset}'s location, which Data Catalog does not support.`,
};

/** Shown for a `failureReason` this web app has no text for. */
export const UNKNOWN_FAILURE_REASON_TEXT = "The last catalog build failed.";

/** How long the tab polls a building catalog before it offers Refresh. */
export const DATA_CATALOG_POLL_WINDOW_MS = 120_000;

/** The delay before poll `attempt` (0-based): 1, 2, 4, 8 s, then 10 s. */
export function nextPollDelayMs(attempt: number): number {
    return Math.min(1000 * 2 ** attempt, 10_000);
}

/** The API route templates the web gates on, in the form GET /auth/routes/api/allowed lists them. */
export const DATA_CATALOG_API_ROUTES = {
    assetStatus: "/addon/data-catalog/database/{databaseId}/assets/{assetId}/status",
    reprocess: "/addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess",
    assetQueries: "/addon/data-catalog/database/{databaseId}/assets/{assetId}/queries",
    databaseSchema: "/addon/data-catalog/database/{databaseId}/schema",
    databaseQueries: "/addon/data-catalog/database/{databaseId}/queries",
    query: "/addon/data-catalog/queries/{queryId}",
    queryResolve: "/addon/data-catalog/queries/{queryId}/resolve",
} as const;

/** The web route of the database page (the route addonRoutes.tsx registers). */
export const DATABASE_ANALYSIS_WEB_ROUTE = "/databases/:databaseId/data-catalog";

/** The href of the database page for a database id. */
export const databasePageHref = (databaseId: string): string =>
    `#/databases/${encodeURIComponent(databaseId)}/data-catalog`;

export const REPROCESS_OUTCOME_UNKNOWN_MESSAGE =
    "The reprocess request got no reply, so a reprocess may have been queued. Refresh the status before trying again.";

export const REPROCESS_DENIED_MESSAGE = `You do not have permission to reprocess this ${Synonyms.asset}`;
export const DATABASE_QUERY_DENIED_MESSAGE = `You do not have permission to query this ${Synonyms.database}.`;
