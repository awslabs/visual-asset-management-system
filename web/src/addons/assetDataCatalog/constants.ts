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

/** The database page's title, its breadcrumb and the link that opens it agree on this name. */
/** The id of the asset capability the add-on registers (backend `DATA_CATALOG_INDEXABLE_CAPABILITY_ID`). */
export const DATA_CATALOG_CAPABILITY_ID = "dataCatalogued";

/** One line above the database page's Query view: what a query there searches. */
export const DATABASE_QUERY_SCOPE_TEXT = `A query here searches the file index of the ${Synonyms.assets} you may read in this ${Synonyms.database}, not the data tables inside their files.`;
/** The same line when the schema route lists tables the database's assets share. */
export const DATABASE_QUERY_SCOPE_WITH_TABLES_TEXT = `A query here searches the file index of the ${Synonyms.assets} you may read in this ${Synonyms.database}, or one data table across every ${Synonyms.asset} you may read that holds it.`;
/** The scope line of the database Query view: it names what the API's table list offers. */
export const databaseQueryScopeText = (hasSharedTables: boolean): string =>
    hasSharedTables ? DATABASE_QUERY_SCOPE_WITH_TABLES_TEXT : DATABASE_QUERY_SCOPE_TEXT;

/** The API's code for a scope above what one query reads. */
export const DATA_CATALOG_SCOPE_TOO_LARGE = "DATA_CATALOG_SCOPE_TOO_LARGE";
/**
 * The most assets one statement of a query across assets reads (the backend's
 * MAX_UNION_BRANCHES_PER_STATEMENT; a test reads it from the compiler). A summary that needs more
 * than one statement is refused with DATA_CATALOG_SCOPE_TOO_LARGE.
 */
export const DATA_CATALOG_ASSETS_PER_STATEMENT = 250;
/**
 * What the page says for DATA_CATALOG_SCOPE_TOO_LARGE, instead of the code: the limit (the API's
 * `maxAssetsPerSummary` when it sends one), how many assets are in scope when the API says, and
 * how to narrow the query.
 */
export function scopeTooLargeMessage(maxAssets?: number, assetsInScope?: number): string {
    const limit = (maxAssets ?? DATA_CATALOG_ASSETS_PER_STATEMENT).toLocaleString("en-US");
    const inScope =
        assetsInScope === undefined
            ? ""
            : ` ${assetsInScope.toLocaleString("en-US")} ${
                  Synonyms.assets
              } you may read are in this range.`;
    return `A summary across ${Synonyms.assets} can combine at most ${limit} ${Synonyms.assets}.${inScope} Choose a shorter time range, pick fewer ${Synonyms.assets}, or query one ${Synonyms.asset} at a time.`;
}
export const SCOPE_TOO_LARGE_MESSAGE = scopeTooLargeMessage();

/** The database Data Catalog page, when the database's allowed capabilities (from the API) lack Data Catalog. */
export const DATABASE_NOT_ALLOWED_MESSAGE = `No ${Synonyms.asset} here can be catalogued until an administrator adds Data Catalog to the ${Synonyms.database}'s allowed capabilities (edit the ${Synonyms.database}). Then turn it on for each ${Synonyms.asset}. ${Synonyms.Assets} catalogued before it was removed stay searchable here.`;

/** The folder an asset's catalog lives in. VAMS reserves the name (backend `VAMS_OWNED_FOLDERS`). */
export const CATALOG_FOLDER_NAME = ".vams-catalog";

export const DATABASE_PAGE_TITLE = "Data Catalog";

/**
 * The plain-words text of each catalog pipeline code the status route reports in `failureReason`.
 * The keys are the fourteen PascalCase codes of catalogConstants.py (a test reads that file).
 */
export const FAILURE_REASON_TEXT: Record<string, string> = {
    AssetNotSetForDataCatalog: `This ${Synonyms.asset} is not set for Data Catalog, or lost it while the run was queued. Add the capability again. If its id cannot be used, ask an administrator.`,
    DataCatalogFolderConflict: `The ${Synonyms.asset}'s .vams-catalog/ folder holds something Data Catalog does not own: a .vams-catalog/schema.json that is not valid, other files, or another ${Synonyms.asset}. Fix or move it, then reprocess.`,
    DataCatalogSchemaIncompatible: `Every table in this run was taken out of the catalog because the ${Synonyms.asset}'s data does not match the declared schema. Fix the data or .vams-catalog/schema.json, then reprocess.`,
    DataCatalogBucketKeyNotConfigured: `The ${Synonyms.asset}'s bucket uses KMS encryption and its registration has no key. Ask an administrator to add the key, then reprocess.`,
    DataCatalogAssetLocationNotSupported: `Data Catalog needs a folder location. The ${Synonyms.asset} is a single file, its location changed after the run started, or its location is not supported. Reprocess, or ask an administrator.`,
    DataCatalogCommitConflict: `Another change to the catalog kept this run from committing, or an object this run did not write is in its catalog folder. Nothing was written. Reprocess the ${Synonyms.asset}; if it repeats, remove the foreign object.`,
    DataCatalogCommitFailed: `The catalog build failed while committing and put back what it had changed. Reprocess the ${Synonyms.asset}. If it repeats, or its file index is too large, ask an administrator.`,
    DataCatalogAssetBucketCrossRegion: `This ${Synonyms.asset}'s bucket is in another AWS Region than the deployment. Use a bucket in the deployment's Region.`,
    DataCatalogAssetBucketNotVersioned: `This ${Synonyms.asset}'s bucket does not have S3 versioning enabled. Enable versioning on the bucket, then reprocess.`,
    DataCatalogTemplateValueInvalid:
        "The Data Catalog system template holds an invalid value. Ask an administrator to fix the template.",
    DataCatalogTableRegistrationFailed:
        "At least one table was not registered in the Glue database, or was taken out of the catalog for a reason other than its schema. The other tables are committed. Fix the cause and reprocess.",
    DataCatalogGlueCatalogAccessDenied:
        "Data Catalog cannot use this account's AWS Glue Data Catalog. Ask an administrator to grant the access.",
    DataCatalogAssetLocationShared: `Another ${Synonyms.asset} is stored at this ${Synonyms.asset}'s location, which Data Catalog does not support.`,
    DataCatalogRunFailed: `The last catalog build stopped on an unexpected error and did not finish. Reprocess the ${Synonyms.asset}. If it repeats, ask an administrator to check the catalog pipeline's logs.`,
};

/**
 * Shown under "No data tables" when the status route reports `noTableReason: "dataFilesAtAssetRoot"`: a data file
 * directly at the asset root never forms a table. The text is the server's reason, not a client-side decision.
 */
export function noTableRootFilesText(count: number | null | undefined, assetWord: string): string {
    const files =
        typeof count === "number" && count > 0
            ? `${count} data file${count === 1 ? "" : "s"} sit${count === 1 ? "s" : ""}`
            : "Data files sit";
    return `${files} directly at the root of this ${assetWord}, and a file at the root never forms a table. Put the data files in a sub-folder of the ${assetWord}, then reprocess.`;
}

/**
 * Shown under "No data tables" when the status route reports `noTableReason: "dataFilesSkipped"`: data files sit in
 * the asset's folders but the last run skipped them. The text is the server's reason, not a client-side decision.
 */
export function noTableSkippedFilesText(
    count: number | null | undefined,
    assetWord: string
): string {
    const files =
        typeof count === "number" && count > 0
            ? `${count} data file${count === 1 ? "" : "s"} in the folders of this ${assetWord} ${
                  count === 1 ? "was" : "were"
              }`
            : `The data files in the folders of this ${assetWord} were`;
    return `${files} skipped by the last catalog build, for example an empty or unreadable file. The catalog report in the build's execution results lists each file and why.`;
}

/** Shown under "No data tables" when the status route reports `noTableReason: "noLiveFiles"`. */
export function noTableNoLiveFilesText(assetWord: string): string {
    return `This ${assetWord} has no live file outside its catalog folder, for example because every file is archived. Unarchive the files, then reprocess.`;
}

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
    // A query starts on these two routes (the core jobs service serves them as the query kind's create routes);
    // its job is read and cancelled with the core routes below, and its results and resolution stay here.
    assetQueries: "/addon/data-catalog/database/{databaseId}/assets/{assetId}/queries",
    databaseSchema: "/addon/data-catalog/database/{databaseId}/schema",
    databaseQueries: "/addon/data-catalog/database/{databaseId}/queries",
    queryResolve: "/addon/data-catalog/queries/{queryId}/resolve",
    // The ROS 2 jobs are job kinds of the core Jobs framework too: start (POST /jobs), read and cancel are the
    // core routes.
    jobs: "/jobs",
    jobCancel: "/jobs/{jobId}/cancel",
    jobOutputUrl: "/jobs/{jobId}/outputs/{outputId}/url",
    // The add-on's own job actions.
    jobOutputs: "/addon/data-catalog/database/{databaseId}/assets/{assetId}/jobs/{jobId}/outputs",
    jobPromote: "/addon/data-catalog/database/{databaseId}/assets/{assetId}/jobs/{jobId}/promote",
} as const;

/** The web route of the database page (the route addonRoutes.tsx registers). */
export const DATABASE_DATA_CATALOG_WEB_ROUTE = "/databases/:databaseId/data-catalog";

/** The href of the database page for a database id. */
export const databasePageHref = (databaseId: string): string =>
    `#/databases/${encodeURIComponent(databaseId)}/data-catalog`;

/** The href of the Data Catalog tab of an asset (the asset page's `?tab=` deep link). */
export const assetDataCatalogTabHref = (databaseId: string, assetId: string): string =>
    `#/databases/${encodeURIComponent(databaseId)}/assets/${encodeURIComponent(
        assetId
    )}?tab=assetDataCatalog`;

export const REPROCESS_OUTCOME_UNKNOWN_MESSAGE =
    "The reprocess request got no reply, so a reprocess may have been queued. Refresh the status before trying again.";

export const REPROCESS_DENIED_MESSAGE = `You do not have permission to reprocess this ${Synonyms.asset}.`;
export const DATABASE_QUERY_DENIED_MESSAGE = `You do not have permission to query this ${Synonyms.database}.`;
export const NOT_DISTRIBUTABLE_MESSAGE = `${Synonyms.Asset} not distributable: a query returns file content, so it is turned off for this ${Synonyms.asset}.`;
export const ASSET_QUERY_DENIED_MESSAGE = `You do not have permission to query this ${Synonyms.asset}.`;

/** Whether this deployment publishes the ROS 2 bag health statistics switch (read from the cached config). */
export function isRos2HealthStatsFeatureEnabled(): boolean {
    return normalizeFeaturesEnabled(appCache.getItem("config")?.featuresEnabled).includes(
        addonFeaturesEnabled.ASSET_DATA_CATALOG_ROS2_HEALTH_STATS
    );
}

/** Whether this deployment publishes the ROS 2 job routes' switch (a ROS 2 compute sub-switch is on). */
export function isRos2JobsFeatureEnabled(): boolean {
    return normalizeFeaturesEnabled(appCache.getItem("config")?.featuresEnabled).includes(
        addonFeaturesEnabled.ASSET_DATA_CATALOG_ROS2_JOBS
    );
}

/** The ROS 2 job kinds, each with the sub-switch that runs it and its label. */
export const ROS2_JOB_KINDS = [
    {
        kind: "camera",
        feature: addonFeaturesEnabled.ASSET_DATA_CATALOG_ROS2_CAMERA,
        label: "Camera images",
        description: "Images from camera topics",
    },
    {
        kind: "pointCloud",
        feature: addonFeaturesEnabled.ASSET_DATA_CATALOG_ROS2_POINT_CLOUD,
        label: "Point clouds",
        description: "LAS files from PointCloud2 topics",
    },
    {
        kind: "conversion",
        feature: addonFeaturesEnabled.ASSET_DATA_CATALOG_ROS2_CONVERSION,
        label: "Convert, split or merge",
        description: "MCAP files",
    },
] as const;
export type Ros2JobKind = (typeof ROS2_JOB_KINDS)[number]["kind"];

/** The core job kind id of a ROS 2 job kind (backend dataCatalogJobKinds.KIND_IDS). */
export const ROS2_KIND_ID_PREFIX = "addon.assetDataCatalog.ros2.";
export const ros2KindId = (kind: string): string => `${ROS2_KIND_ID_PREFIX}${kind}`;

/**
 * The kinds whose sub-switch this deployment publishes. A display hint only: the API refuses a kind
 * that is not enabled (ROS2_KIND_NOT_ENABLED).
 */
export function enabledRos2JobKinds(): Ros2JobKind[] {
    const enabled = normalizeFeaturesEnabled(appCache.getItem("config")?.featuresEnabled);
    return ROS2_JOB_KINDS.filter((k) => enabled.includes(k.feature)).map((k) => k.kind);
}

/** The bag suffixes a job reads (backend BAG_SUFFIXES); the form warns early, the API decides. */
export const ROS2_BAG_SUFFIXES = [".mcap", ".db3", ".db3.zstd"] as const;
export const isRos2BagPath = (path: string): boolean =>
    ROS2_BAG_SUFFIXES.some((suffix) => path.toLowerCase().endsWith(suffix));

export const ROS2_ACTIVE_STATES = ["submitted", "running"] as const;
export const ROS2_PROMOTABLE_STATES = ["succeeded", "capped"] as const;
/** The job list is read again at this interval while a job is active, for up to the poll window. */
export const ROS2_JOB_POLL_MS = 15_000;
export const ROS2_JOB_POLL_WINDOW_MS = 60 * 60 * 1000;
/** The most outputs one job read lists (the API's own page bound is its own). */
export const ROS2_OUTPUTS_PAGE_SIZE = 100;
/** The most promotion batches one dialog run sends before it stops and says so. */
export const ROS2_PROMOTE_MAX_BATCHES = 50;

export const ROS2_JOBS_DENIED_MESSAGE = `You do not have permission to list the ROS 2 jobs of this ${Synonyms.asset}.`;
export const ROS2_START_DENIED_MESSAGE = `You do not have permission to start a ROS 2 job on this ${Synonyms.asset}.`;
export const ROS2_CANCEL_DENIED_MESSAGE = `You do not have permission to cancel this ${Synonyms.asset}'s ROS 2 jobs.`;
export const ROS2_DOWNLOAD_DENIED_MESSAGE = "Your role does not allow downloading job outputs.";
export const ROS2_PROMOTE_DENIED_MESSAGE = `You do not have permission to copy job outputs into this ${Synonyms.asset}.`;
export const ROS2_START_OUTCOME_UNKNOWN_MESSAGE =
    "The start request got no reply, so a job may have started. Refresh the job list before trying again.";
export const ROS2_PROMOTE_OUTCOME_UNKNOWN_MESSAGE =
    "The copy request got no reply, so some outputs may have been copied. Refresh the job before trying again.";
export const ROS2_NO_KIND_MESSAGE = "No ROS 2 job kind is enabled in this deployment.";
export const ROS2_JOBS_EMPTY_TEXT = `No ROS 2 jobs on this ${Synonyms.asset} yet. Start one on a bag (.mcap, .db3 or .db3.zstd).`;

/**
 * Shown while the API reports the capability on the asset but its catalog has no record yet: the asset was just
 * set for Data Catalog and its first catalog run has not started.
 */
export const SETTING_UP_TEXT = `Data Catalog is being set up for this ${Synonyms.asset}: its first catalog run starts shortly. Tables and Query open once it has been built.`;
export const NOT_SET_TEXT = `This ${Synonyms.asset} is not set for Data Catalog.`;
