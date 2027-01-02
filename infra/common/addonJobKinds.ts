/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as apigateway from "aws-cdk-lib/aws-apigatewayv2";
import { grantInvokeJobKindFunction } from "./jobKinds";
import type { JobKindDeployment } from "./jobKinds";

/**
 * The deploy side of the job kinds of the optional add-ons (see `jobKinds.ts`). One entry per kind the
 * backend lists in `common/addonJobKinds.py`, with ids `addon.<Name>`. The entry's `grant` tests the
 * add-on's own switch first, because `jobsService` is built in every deployment.
 */
/** The key the Asset Data Catalog add-on publishes its ROS 2 job function under (AddonBuilderNestedStack). */
export const ASSET_DATA_CATALOG_ROS2_JOB_FUNCTION_KEY = "assetDataCatalogRos2Jobs";
/**
 * The variable the jobs service reads the function's name from (backend
 * handlers/addon/assetDataCatalog/dataCatalogJobKinds.py FUNCTION_NAME_ENV).
 */
export const ASSET_DATA_CATALOG_JOB_KIND_FUNCTION_ENV = "ADDON_JOB_KIND_FUNCTION_NAME";

/** The key the Asset Data Catalog add-on publishes its query function under (AddonBuilderNestedStack). */
export const ASSET_DATA_CATALOG_QUERY_JOB_FUNCTION_KEY = "assetDataCatalogQueryService";
/**
 * The variable that names the query function on the jobs service, read by
 * backend/backend/handlers/addon/assetDataCatalog/dataCatalogQueryJobKind.py (FUNCTION_NAME_ENV).
 */
export const ASSET_DATA_CATALOG_QUERY_JOB_KIND_FUNCTION_ENV =
    "ADDON_DATA_CATALOG_QUERY_FUNCTION_NAME";

/**
 * The Asset Data Catalog ROS 2 kinds (addon.assetDataCatalog.ros2.camera, .pointCloud, .conversion): each hook of
 * the kind calls the add-on's ROS 2 job function, so the jobs service may invoke that one function and holds no
 * other add-on permission. The function exists only while a ROS 2 compute sub-switch is on; with the add-on or the
 * sub-switches off nothing is published and the entry grants nothing. One grant serves all three kinds (the
 * function and the variable are the same), so it is declared on the camera kind and the other two add none.
 */
const assetDataCatalogRos2Grant: JobKindDeployment["grant"] = (fn, { config, resources }) => {
    if (!config.app.addons.useAssetDataCatalog.enabled) return;
    const target = resources.optionalFunction(ASSET_DATA_CATALOG_ROS2_JOB_FUNCTION_KEY);
    if (!target) return;
    grantInvokeJobKindFunction(fn, target, ASSET_DATA_CATALOG_JOB_KIND_FUNCTION_ENV);
};

/** The catalog query kind: the jobs service may invoke the add-on's query function, and knows its name. */
const assetDataCatalogQueryGrant: JobKindDeployment["grant"] = (fn, { config, resources }) => {
    if (!config.app.addons.useAssetDataCatalog.enabled) return;
    const target = resources.optionalFunction(ASSET_DATA_CATALOG_QUERY_JOB_FUNCTION_KEY);
    if (!target) return;
    grantInvokeJobKindFunction(fn, target, ASSET_DATA_CATALOG_QUERY_JOB_KIND_FUNCTION_ENV);
};

export const ADDON_JOB_KIND_DEPLOYMENTS: ReadonlyArray<JobKindDeployment> = [
    { kindId: "addon.assetDataCatalog.ros2.camera", grant: assetDataCatalogRos2Grant },
    { kindId: "addon.assetDataCatalog.ros2.pointCloud", grant: () => undefined },
    { kindId: "addon.assetDataCatalog.ros2.conversion", grant: () => undefined },
    {
        kindId: "addon.assetDataCatalog.query",
        grant: assetDataCatalogQueryGrant,
        // The query starts on the add-on path (backend common/addonJobKinds.py ADDON_JOB_CREATE_ROUTES), served by
        // the jobs service like POST /jobs, so the query literals stay under the one path the add-on exempts from
        // the web ACL's SQL injection body rules (assetDataCatalogWafExclusions.ts).
        createRoutes: (config) =>
            config.app.addons.useAssetDataCatalog.enabled
                ? [
                      {
                          routePath:
                              "/addon/data-catalog/database/{databaseId}/assets/{assetId}/queries",
                          method: apigateway.HttpMethod.POST,
                      },
                      {
                          routePath: "/addon/data-catalog/database/{databaseId}/queries",
                          method: apigateway.HttpMethod.POST,
                      },
                  ]
                : [],
    },
];
