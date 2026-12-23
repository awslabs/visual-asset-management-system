/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Links the optional add-ons add to a row of the Databases list, beneath the database name next to
 * Compliance. Upstream-owned; pages/Databases.tsx reads the list and names no add-on.
 *
 * A link shows for a row only when all of these hold. The add-on's switch is on (`isEnabled`). The
 * row, as the API returned it, allows the add-on's asset capability (`capabilityId` is in the row's
 * `allowedAssetCapabilities`). The API's allowed-routes listing for that database allows
 * `route`. Nothing about a permission is worked out here: the page asks the listing, and the API
 * still enforces the route.
 */

import { addonFeaturesEnabled } from "./addonFeatures";
import {
    DATABASE_PAGE_TITLE,
    DATA_CATALOG_API_ROUTES,
    DATA_CATALOG_CAPABILITY_ID,
    databasePageHref,
    isAssetDataCatalogFeatureEnabled,
} from "./assetDataCatalog/constants";

export interface DatabaseLinkEntry {
    id: string;
    /** The link text; it matches the title of the page it opens. */
    label: string;
    /** The asset capability a database must allow for the link to show. */
    capabilityId: string;
    /** The route the caller must be allowed on the database (read from the allowed-routes listing). */
    route: { method: string; path: string };
    /** The page the link opens. */
    href: (databaseId: string) => string;
    /** Whether the add-on's switch is on in this deployment. */
    isEnabled: () => boolean;
}

export const addonDatabaseLinks: DatabaseLinkEntry[] = [
    {
        id: addonFeaturesEnabled.ASSET_DATA_CATALOG_ADDON,
        label: DATABASE_PAGE_TITLE,
        capabilityId: DATA_CATALOG_CAPABILITY_ID,
        route: { method: "GET", path: DATA_CATALOG_API_ROUTES.databaseSchema },
        href: databasePageHref,
        isEnabled: isAssetDataCatalogFeatureEnabled,
    },
];
