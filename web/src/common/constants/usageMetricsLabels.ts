/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Every user-visible word of the usage metrics and favorites views (#3103) in one place: labels,
 * tooltips, notices, toast titles and accessible names. The views import from here instead of
 * writing the text in the component, so a wording change (or a translation) is one edit.
 *
 * Text that names the entity ("asset") is built by a function from `Synonyms`, as everywhere else in
 * the app (web/CLAUDE.md section 9.4); the plain labels below name no entity.
 */

import Synonyms from "../../synonyms";

/** Metric names, used by the asset panel, the file popover, the database columns and the sort. */
export const USAGE_LABELS = {
    downloads: "Downloads",
    viewerDownloads: "Viewer downloads",
    uploads: "Uploads",
    workflowRuns: "Workflow runs",
    favorites: "Favorites",
    lastDownload: "Last download",
    lastViewed: "Last viewed",
    lastUpload: "Last upload",
    lastWorkflowRun: "Last workflow run",
} as const;

/** Headings of the columns in the usage popovers. */
export const USAGE_GROUPS = {
    favoritesWorkflows: "Favorites and workflow runs",
    downloads: "Downloads and views",
    uploads: "Upload activity",
} as const;

/** Column headers of the databases list: counts read "Total ...", dates keep "Last ...". */
export const USAGE_COLUMN_LABELS = {
    downloads: "Total Downloads",
    viewerDownloads: "Total Viewer downloads",
    uploads: "Total Uploads",
    favorites: "Total Favorites",
    workflowRuns: "Total Workflow Runs",
} as const;

/** Shown when a favorites request is answered 404 "Not found": usage metrics are off on the deployment. */
export const FAVORITES_OFF_MESSAGE = "Favorites are turned off on this deployment.";

/** The body the usage and favorites routes answer with while the switch is off (a 404). */
export const FAVORITES_OFF_RESPONSE_MESSAGE = "Not found";

/** The favorite star column of the asset list and the search table (#3103). */
export const FAVORITE_COLUMN_LABEL = "Favorite";

/**
 * Header of the read-only star on file rows (search table). It says the star belongs to the file's
 * asset, not to the file, and it cannot be changed from the file view.
 */
export const FAVORITE_ASSET_COLUMN_LABEL = "Favorite Asset";
export const assetIsFavorite = (name: string): string => `${Synonyms.Asset} is a favorite: ${name}`;
export const assetIsNotFavorite = (name: string): string =>
    `${Synonyms.Asset} is not a favorite: ${name}`;
export const assetFavoriteUnknown = (name: string): string =>
    `Whether the ${Synonyms.asset} is a favorite is not known: ${name}`;

/** Header of the Last Upload column of the asset search table (hidden until chosen in the preferences). */
export const LAST_UPLOAD_COLUMN_LABEL = "Last Upload";

/** Advanced filters of the search sidebar (#3103). */
export const TOTAL_DOWNLOADS_FILTER_LABEL = "Total Downloads filter";
export const LAST_UPLOAD_FILTER_LABEL = "Last Upload Date filter";
export const USAGE_FILTER_OPERATORS = {
    atLeast: "At least",
    atMost: "At most",
    equalTo: "Equal to",
    between: "Between",
} as const;

/** Toggle beside Show archived on the asset list, and the search filter, that keep only the caller's favorites. */
export const FAVORITES_ONLY_LABEL = "Favorites only";
export const FAVORITES_ONLY_FIELD_LABEL = "Favorites";

/** Shown by the asset list when Favorites only finds nothing. */
export const NO_FAVORITES_TITLE = "No favorites";
export const noFavoritesSubtitle = (): string =>
    `You have not marked any ${Synonyms.asset} as a favorite yet. Use the star in the list or on an ${Synonyms.asset}'s page to add one.`;

/** Header help of the usage columns in the search table: the counts come from the search index. */
export const SEARCH_USAGE_LAG_HELP = "Counts in search can lag the details page by about a minute.";

/** The favorites-only search found nothing (the server answered with no hits). */
export const noFavoritesInSearchSubtitle = (): string =>
    `None of your favorite ${Synonyms.assets} match this search.`;

export const USAGE_TEXT = {
    /** Header of the file usage popover and the details-panel row. */
    usage: "Usage",
    loadingUsage: "Loading usage",
    retry: "Retry",
    /** Read by a screen reader in place of a dash. */
    noneRecorded: "none recorded",
    usageNotAvailable: "Usage not available",
    favoriteCountNotAvailable: "Favorite count not available",
    closeUsage: "Close usage",
    /** Toast title when a favorite change is refused; neighbouring toasts read "<Noun> <verb> failed". */
    favoriteUpdateFailed: "Favorite update failed",
    /** Visible text of the favorite toggle, like Subscribe / Subscribed beside it. */
    favorite: "Favorite",
    favorited: "Favorited",
} as const;

/** "5 files" beside a download count. */
export const filesDelivered = (files: number): string => `${files.toLocaleString()} files`;

export const favoriteCountSpoken = (count: number): string =>
    `${count} ${count === 1 ? "favorite" : "favorites"}`;

export const usageSectionLabel = (): string => `${Synonyms.Asset} usage`;

export const usageUnavailableForAsset = (): string =>
    `Usage metrics are not available for this ${Synonyms.asset}.`;

/** Shown in place of the star and the usage block of an archived asset, which has no live counters. */
export const usageHiddenForArchived = (): string =>
    `Usage metrics and favorites are not shown for an archived ${Synonyms.asset}. Restore the ${Synonyms.asset} to see them.`;

export const usageOfFile = (fileName: string): string => `Usage of ${fileName}`;

export const lastActor = (actor: string): string => `by ${actor}`;

export const favoriteStateUnknown = (name: string): string =>
    `Your favorite state for ${name} is not known`;
export const removeFromFavorites = (name: string): string => `Remove ${name} from your favorites`;
export const addToFavorites = (name: string): string => `Add ${name} to your favorites`;
export const retryFavoriteState = (name: string): string =>
    `Retry reading your favorite state for ${name}`;

/**
 * The accessible name of the favorite toggle: it starts with the visible text (for example
 * "Favorite (3)") so the name contains the label (WCAG 2.5.3), then says what the button does.
 */
export const favoriteButtonName = (visibleText: string, action: string): string =>
    `${visibleText}: ${action}`;
