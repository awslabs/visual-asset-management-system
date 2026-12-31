/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset capabilities the optional add-ons contribute to the registry in `assetCapabilities.ts`.
 * Upstream-owned; an add-on adds one entry per capability here and nowhere in core. The merge
 * (`mergeAssetCapabilityLanes`) checks every rule and throws at synth naming this file and the entry.
 *
 * An entry's `requiredFeature` is a value of `ADDON_APP_FEATURES`, with a resolver for it below that
 * answers whether the add-on is deployed and enabled; the capability is offered, system-wide, only while
 * that holds and the entry's optional `isAvailable(config)` hook allows it. The backend twin is `backend/backend/common/addonAssetCapabilities.py`,
 * which carries the same entries without the predicate and is parsed by the mirror test, so each
 * entry there is one dict literal with one `"key": value` per line.
 *
 * The Asset Data Catalog add-on registers `dataCatalogued`.
 */

import type { AssetCapabilityFeatureResolver, AssetCapabilityLaneEntry } from "./assetCapabilities";
import { ADDON_APP_FEATURES } from "./addonAppFeatures";
import { SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID } from "./addonSystemPipelines";

export const ADDON_ASSET_CAPABILITIES: AssetCapabilityLaneEntry[] = [
    {
        id: "dataCatalogued",
        kind: "optIn",
        requiredFeature: ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ADDON,
        coreAvailability: false,
        governingRoute: {
            method: "POST",
            pathTemplate: "/addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess",
        },
        // The #366 fix is at the base, so a stored location that is not the derived root is served;
        // the add-on's own location rules are its entry in the backend location-check lane.
        eligibility: {
            sameRegionBucketOnly: true,
            versionedBucketOnly: true,
            derivedRootOnly: false,
        },
        label: "Data Catalog",
        description:
            "Builds a queryable catalog of this asset's data files in its .vams-catalog/ folder and registers it with AWS Glue, so the files can be queried with Amazon Athena directly or through new capability features in the web, CLI, MCP, and API.",
        filesConsidered: [
            "Parquet (.parquet)",
            "CSV (.csv)",
            "JSON Lines (.jsonl, .ndjson)",
            "MCAP (.mcap)",
            "ROS 1 bag (.bag)",
            "ROS 2 bag (.db3, .db3.zstd)",
            ".vams-catalog/schema.json",
            "Every other file, for the file index",
        ],
        produces: [
            ".vams-catalog/schema.json, inferred when absent",
            "Parquet tables under .vams-catalog/tables/ for MCAP, bag, db3 and mixed folders",
            "AWS Glue tables and a file index entry",
            "data-catalog-catalog-report.json in each execution's results, and execution.outputs.json listing the files written directly into the asset",
        ],
        systemWorkflowIds: [SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID],
        removalEffect:
            "Queries are blocked and Glue registrations are removed. Files under .vams-catalog/ are kept.",
        retired: false,
        allowedOnNewDatabases: false,
        isAvailable: (config) => config.app.addons.useAssetDataCatalog.enabled === true,
    },
];

/**
 * One resolver per `ADDON_APP_FEATURES` value an entry above names as its `requiredFeature`: it answers,
 * from the configuration, whether the add-on that publishes that switch is deployed and enabled (the
 * same condition `AddonBuilderNestedStack` pushes the switch under).
 */
export const ADDON_ASSET_CAPABILITY_FEATURE_RESOLVERS: Record<
    string,
    AssetCapabilityFeatureResolver
> = {
    [ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ADDON]: (config) =>
        config.app.addons.useAssetDataCatalog.enabled === true,
};
