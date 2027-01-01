/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as Config from "../../../config/config";

/**
 * `route__path` criteria the enabled add-ons add to the basic read-only role's
 * "Allow GET on API Paths" constraint (`dynamodb-authdefaults-ro-construct.ts`),
 * in that constraint's DynamoDB attribute-value shape.
 */
export function addonReadOnlyApiRouteCriteria(config: Config.Config, roleIdClean: string): any[] {
    return [
        ...(config.app.addons.usePhysnaSync.enabled
            ? [
                  {
                      M: {
                          field: {
                              S: "route__path",
                          },
                          id: {
                              S: `16_${roleIdClean}_api_paths`,
                          },
                          operator: {
                              S: "starts_with",
                          },
                          value: {
                              S: "/addon/physna/viewer", //Physna viewer proxy (per-asset authorization is enforced server-side)
                          },
                      },
                  },
              ]
            : []),
        ...(config.app.addons?.useEdhWorkstations?.enabled
            ? [
                  {
                      M: {
                          field: {
                              S: "route__path",
                          },
                          id: {
                              S: `17_${roleIdClean}_api_paths`,
                          },
                          operator: {
                              S: "starts_with",
                          },
                          value: {
                              S: "/addon/edh/workstations",
                          },
                      },
                  },
                  {
                      M: {
                          field: {
                              S: "route__path",
                          },
                          id: {
                              S: `18_${roleIdClean}_api_paths`,
                          },
                          operator: {
                              S: "starts_with",
                          },
                          value: {
                              S: "/addon/edh/catalog",
                          },
                      },
                  },
              ]
            : []),
        ...(config.app.addons?.useMirisStreaming?.enabled
            ? [
                  {
                      M: {
                          field: {
                              S: "route__path",
                          },
                          id: {
                              S: `19_${roleIdClean}_api_paths`,
                          },
                          operator: {
                              S: "equals",
                          },
                          value: {
                              S: "/addon/miris/asset-status", //Miris stream status (per-asset authorization is enforced server-side)
                          },
                      },
                  },
              ]
            : []),
        ...(config.app.addons?.useAssetDataCatalog?.enabled
            ? [
                  {
                      M: {
                          field: {
                              S: "route__path",
                          },
                          id: {
                              S: `20_${roleIdClean}_api_paths`,
                          },
                          operator: {
                              S: "starts_with",
                          },
                          value: {
                              S: "/addon/data-catalog/", //Asset Data Catalog reads (every route re-checks the asset or database server-side)
                          },
                      },
                  },
                  {
                      M: {
                          field: {
                              S: "route__path",
                          },
                          id: {
                              S: `21_${roleIdClean}_api_paths`,
                          },
                          operator: {
                              S: "equals",
                          },
                          value: {
                              S: "/jobs/[^/]+", //a catalog query's job (the jobs service binds a job to its owner and re-checks the asset or database)
                          },
                      },
                  },
              ]
            : []),
    ];
}

/**
 * `route__path` criteria the enabled add-ons add to the basic read-only role's
 * "Allow POST on API Paths" constraint (`dynamodb-authdefaults-ro-construct.ts`), for add-on routes
 * that read through a POST body, in that constraint's DynamoDB attribute-value shape.
 */
export function addonReadOnlyApiPostRouteCriteria(
    config: Config.Config,
    roleIdClean: string
): any[] {
    return [
        ...(config.app.addons?.useMirisStreaming?.enabled
            ? [
                  {
                      M: {
                          field: {
                              S: "route__path",
                          },
                          id: {
                              S: `17_${roleIdClean}_api_paths_post`,
                          },
                          operator: {
                              S: "equals",
                          },
                          value: {
                              S: "/addon/miris/viewer-key", //Miris viewer key for one asset file (per-asset authorization is enforced server-side)
                          },
                      },
                  },
              ]
            : []),
        ...(config.app.addons?.useAssetDataCatalog?.enabled
            ? [
                  {
                      M: {
                          field: {
                              S: "route__path",
                          },
                          id: {
                              S: `18_${roleIdClean}_api_paths_post`,
                          },
                          operator: {
                              S: "equals",
                          },
                          value: {
                              S: "/jobs", //Asset Data Catalog query start: a core job (a read through a POST body; each kind checks its own permissions)
                          },
                      },
                  },
                  {
                      M: {
                          field: {
                              S: "route__path",
                          },
                          id: {
                              S: `20_${roleIdClean}_api_paths_post`,
                          },
                          operator: {
                              S: "equals",
                          },
                          value: {
                              S: "/addon/data-catalog/queries/[^/]+/resolve", //Asset Data Catalog query resolve (a read through a POST body)
                          },
                      },
                  },
              ]
            : []),
    ];
}

/**
 * `route__path` criteria the enabled add-ons add to the basic read-only role's
 * "Allow GET on Web Paths" constraint (`dynamodb-authdefaults-ro-construct.ts`),
 * in that constraint's DynamoDB attribute-value shape.
 */
export function addonReadOnlyWebRouteCriteria(config: Config.Config, roleIdClean: string): any[] {
    return [
        ...(config.app.addons?.useEdhWorkstations?.enabled
            ? [
                  {
                      M: {
                          field: {
                              S: "route__path",
                          },
                          id: {
                              S: `9_${roleIdClean}_web_paths`,
                          },
                          operator: {
                              S: "starts_with",
                          },
                          value: {
                              S: "/edh/workstations",
                          },
                      },
                  },
              ]
            : []),
    ];
}
