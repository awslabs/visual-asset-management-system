/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Names of the add-ons' feature switches (infra/common/addonAppFeatures.ts), in the shape of
 * common/constants/featuresEnabled.ts. Upstream-owned. A page checks one against the
 * `featuresEnabled` list from /api/secure-config exactly as it checks a core switch, and a
 * navigation entry (addons/addonNavigation.ts) lists the ones it needs in its
 * `featuresEnabledRestriction`. A value here must be declared in ADDON_APP_FEATURES and must not
 * repeat a core or custom name, and every ADDON_APP_FEATURES value has its member here
 * (addonFeatures.test.ts).
 */
export const addonFeaturesEnabled = {
    PHYSNA_ADDON: "PHYSNA_ADDON",
    EDH_WORKSTATIONS: "EDH_WORKSTATIONS",
    EDH_CONTAINERS: "EDH_CONTAINERS",
    EDH_AMI_RECIPES: "EDH_AMI_RECIPES",
    MIRIS_ADDON: "MIRIS_ADDON",
    MIRIS_UPLOAD: "MIRIS_UPLOAD",
    ASSET_DATA_CATALOG_ADDON: "ASSET_DATA_CATALOG_ADDON",
    ASSET_DATA_CATALOG_ROS2_HEALTH_STATS: "ASSET_DATA_CATALOG_ROS2_HEALTH_STATS",
    ASSET_DATA_CATALOG_ROS2_CAMERA: "ASSET_DATA_CATALOG_ROS2_CAMERA",
    ASSET_DATA_CATALOG_ROS2_POINT_CLOUD: "ASSET_DATA_CATALOG_ROS2_POINT_CLOUD",
    ASSET_DATA_CATALOG_ROS2_CONVERSION: "ASSET_DATA_CATALOG_ROS2_CONVERSION",
    ASSET_DATA_CATALOG_ROS2_RANGE_READS: "ASSET_DATA_CATALOG_ROS2_RANGE_READS",
    ASSET_DATA_CATALOG_ROS2_JOBS: "ASSET_DATA_CATALOG_ROS2_JOBS",
};
