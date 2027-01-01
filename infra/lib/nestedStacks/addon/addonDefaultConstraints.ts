/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as Config from "../../../config/config";

/**
 * Constraints the enabled add-ons seed on the admin role for the permission object types they
 * declare (backend common/addonConstants.py), in the DynamoDB attribute-value shape of
 * `dynamodb-authdefaults-admin-construct.ts`. The construct appends them after its core
 * constraints, so the index-based ids of its custom resources stay those of the core items.
 *
 * A constraint is seeded only while the deployment offers its type: while the add-on is enabled,
 * and, for a type of one of its optional features, while that feature is on as well (the switch
 * `ADDON_CONSTRAINT_OBJECT_TYPE_FEATURES` names). Turning either on seeds the constraint at that
 * deployment. Turning it off removes the item's custom resource, which, like every seeded item,
 * has no delete call: the stored row stays, listed as not offered, until an administrator deletes it.
 */
export function addonAdminDefaultConstraints(config: Config.Config, roleName: string): any[] {
    return [
        ...(config.app.addons?.useEdhWorkstations?.enabled
            ? [
                  {
                      entityType: {
                          S: "constraint",
                      },
                      sk: {
                          S: "initial_admin_allow_all_edhworkstations",
                      },
                      constraintId: {
                          S: "initial_admin_allow_all_edhworkstations",
                      },
                      criteriaAnd: {
                          L: [
                              {
                                  M: {
                                      field: {
                                          S: "edhImageId",
                                      },
                                      id: {
                                          S: "all_edhworkstations",
                                      },
                                      operator: {
                                          S: "contains",
                                      },
                                      value: {
                                          S: ".*",
                                      },
                                  },
                              },
                          ],
                      },
                      description: {
                          S: "Allow GET/PUT/POST/DELETE on all EDH workstations for admin",
                      },
                      groupPermissions: {
                          L: [
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-get-all-edhworkstations",
                                      },
                                      permission: {
                                          S: "GET",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-put-all-edhworkstations",
                                      },
                                      permission: {
                                          S: "PUT",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-post-all-edhworkstations",
                                      },
                                      permission: {
                                          S: "POST",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-delete-all-edhworkstations",
                                      },
                                      permission: {
                                          S: "DELETE",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                          ],
                      },
                      name: {
                          S: "admin-allow-all-edhworkstations",
                      },
                      objectType: {
                          S: "edhWorkstation",
                      },
                  },
                  {
                      entityType: {
                          S: "constraint",
                      },
                      sk: {
                          S: "initial_admin_allow_all_edhimages",
                      },
                      constraintId: {
                          S: "initial_admin_allow_all_edhimages",
                      },
                      criteriaAnd: {
                          L: [
                              {
                                  M: {
                                      field: {
                                          S: "edhImageId",
                                      },
                                      id: {
                                          S: "all_edhimages",
                                      },
                                      operator: {
                                          S: "contains",
                                      },
                                      value: {
                                          S: ".*",
                                      },
                                  },
                              },
                          ],
                      },
                      description: {
                          S: "Allow GET/PUT/POST/DELETE on all EDH images for admin",
                      },
                      groupPermissions: {
                          L: [
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-get-all-edhimages",
                                      },
                                      permission: {
                                          S: "GET",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-put-all-edhimages",
                                      },
                                      permission: {
                                          S: "PUT",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-post-all-edhimages",
                                      },
                                      permission: {
                                          S: "POST",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-delete-all-edhimages",
                                      },
                                      permission: {
                                          S: "DELETE",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                          ],
                      },
                      name: {
                          S: "admin-allow-all-edhimages",
                      },
                      objectType: {
                          S: "edhImage",
                      },
                  },
                  // Capacity reservations: the admin role may use and see every registered
                  // reservation. The read-only role gets none; an administrator grants each one.
                  {
                      entityType: {
                          S: "constraint",
                      },
                      sk: {
                          S: "initial_admin_allow_all_edhcapacityreservations",
                      },
                      constraintId: {
                          S: "initial_admin_allow_all_edhcapacityreservations",
                      },
                      criteriaAnd: {
                          L: [
                              {
                                  M: {
                                      field: {
                                          S: "edhCapacityReservationId",
                                      },
                                      id: {
                                          S: "all_edhcapacityreservations",
                                      },
                                      operator: {
                                          S: "contains",
                                      },
                                      value: {
                                          S: ".*",
                                      },
                                  },
                              },
                          ],
                      },
                      description: {
                          S: "Allow GET/PUT/POST/DELETE on all EDH capacity reservations for admin",
                      },
                      groupPermissions: {
                          L: [
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-get-all-edhcapacityreservations",
                                      },
                                      permission: {
                                          S: "GET",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-put-all-edhcapacityreservations",
                                      },
                                      permission: {
                                          S: "PUT",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-post-all-edhcapacityreservations",
                                      },
                                      permission: {
                                          S: "POST",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-delete-all-edhcapacityreservations",
                                      },
                                      permission: {
                                          S: "DELETE",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                          ],
                      },
                      name: {
                          S: "admin-allow-all-edhcapacityreservations",
                      },
                      objectType: {
                          S: "edhCapacityReservation",
                      },
                  },
              ]
            : []),
        // Container jobs are an optional feature of the add-on, and `edhContainer` is offered only
        // under its switch (EDH_CONTAINERS, backend common/addonConstants.py), so its constraint is
        // seeded only while the feature is on. It comes last, so turning the feature on or off adds or
        // removes only the last custom resource and every other seeded item keeps its index.
        ...(config.app.addons?.useEdhWorkstations?.enabled &&
        config.app.addons.useEdhWorkstations.containers?.enabled
            ? [
                  {
                      entityType: {
                          S: "constraint",
                      },
                      sk: {
                          S: "initial_admin_allow_all_edhcontainers",
                      },
                      constraintId: {
                          S: "initial_admin_allow_all_edhcontainers",
                      },
                      criteriaAnd: {
                          L: [
                              {
                                  M: {
                                      field: {
                                          S: "edhJobDefinition",
                                      },
                                      id: {
                                          S: "all_edhcontainers",
                                      },
                                      operator: {
                                          S: "contains",
                                      },
                                      value: {
                                          S: ".*",
                                      },
                                  },
                              },
                          ],
                      },
                      description: {
                          S: "Allow GET/PUT/POST/DELETE on all EDH container jobs for admin",
                      },
                      groupPermissions: {
                          L: [
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-get-all-edhcontainers",
                                      },
                                      permission: {
                                          S: "GET",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-put-all-edhcontainers",
                                      },
                                      permission: {
                                          S: "PUT",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-post-all-edhcontainers",
                                      },
                                      permission: {
                                          S: "POST",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: "admin-allow-delete-all-edhcontainers",
                                      },
                                      permission: {
                                          S: "DELETE",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                          ],
                      },
                      name: {
                          S: "admin-allow-all-edhcontainers",
                      },
                      objectType: {
                          S: "edhContainer",
                      },
                  },
              ]
            : []),
    ];
}

/**
 * Constraints the enabled add-ons seed on the basic read-only role for the permission object types
 * they declare, in the DynamoDB attribute-value shape of `dynamodb-authdefaults-ro-construct.ts`,
 * which appends them after its core constraints.
 */
export function addonReadOnlyDefaultConstraints(
    config: Config.Config,
    roleName: string,
    roleIdClean: string
): any[] {
    return [
        // EDH Workstations add-on: GET on every workstation and catalog image. Ownership of a
        // workstation is enforced by the service from the session record, so the match is broad.
        ...(config.app.addons?.useEdhWorkstations?.enabled
            ? [
                  {
                      entityType: {
                          S: "constraint",
                      },
                      sk: {
                          S: `initial_${roleIdClean}_allow_get_edhworkstations`,
                      },
                      constraintId: {
                          S: `initial_${roleIdClean}_allow_get_edhworkstations`,
                      },
                      criteriaAnd: {
                          L: [
                              {
                                  M: {
                                      field: {
                                          S: "edhImageId",
                                      },
                                      id: {
                                          S: `${roleIdClean}_all_edhworkstations`,
                                      },
                                      operator: {
                                          S: "contains",
                                      },
                                      value: {
                                          S: ".*",
                                      },
                                  },
                              },
                          ],
                      },
                      description: {
                          S: "Allow GET on EDH workstations for basic read only user (own workstations only; ownership is enforced by the service)",
                      },
                      groupPermissions: {
                          L: [
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: `${roleIdClean}-allow-get-all-edhworkstations`,
                                      },
                                      permission: {
                                          S: "GET",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                          ],
                      },
                      name: {
                          S: `${roleIdClean}-allow-get-all-edhworkstations`,
                      },
                      objectType: {
                          S: "edhWorkstation",
                      },
                  },
                  {
                      entityType: {
                          S: "constraint",
                      },
                      sk: {
                          S: `initial_${roleIdClean}_allow_get_edhimages`,
                      },
                      constraintId: {
                          S: `initial_${roleIdClean}_allow_get_edhimages`,
                      },
                      criteriaAnd: {
                          L: [
                              {
                                  M: {
                                      field: {
                                          S: "edhImageId",
                                      },
                                      id: {
                                          S: `${roleIdClean}_all_edhimages`,
                                      },
                                      operator: {
                                          S: "contains",
                                      },
                                      value: {
                                          S: ".*",
                                      },
                                  },
                              },
                          ],
                      },
                      description: {
                          S: "Allow GET on all EDH catalog images for basic read only user",
                      },
                      groupPermissions: {
                          L: [
                              {
                                  M: {
                                      groupId: {
                                          S: roleName,
                                      },
                                      id: {
                                          S: `${roleIdClean}-allow-get-all-edhimages`,
                                      },
                                      permission: {
                                          S: "GET",
                                      },
                                      permissionType: {
                                          S: "allow",
                                      },
                                  },
                              },
                          ],
                      },
                      name: {
                          S: `${roleIdClean}-allow-get-all-edhimages`,
                      },
                      objectType: {
                          S: "edhImage",
                      },
                  },
              ]
            : []),
    ];
}

/**
 * Read-only role constraints an add-on seeds under a fixed id (`key`), apart from the numbered list of
 * `addonReadOnlyDefaultConstraints`. `dynamodb-authdefaults-ro-construct.ts` writes each as
 * `constraintsStorageTable_<role>CustomResource_<key>_<n>`, so toggling another add-on never moves it and it
 * moves nothing: an item appended to the numbered list changes position whenever an earlier add-on's items
 * come and go, and the resource at the old position then re-puts another default over an administrator's edit
 * (the rule J1 applied to the admin `job` constraint). A key is stable once shipped.
 */
export function addonReadOnlyFixedIdConstraints(
    config: Config.Config,
    roleName: string,
    roleIdClean: string
): Array<{ key: string; constraint: any }> {
    return [
        // Asset Data Catalog add-on: a catalog query is a core job (kind addon.assetDataCatalog.query). The role
        // starts it on the add-on's two query routes (its POST api row already names them) and reads it with
        // GET /jobs (its own jobs) and GET /jobs/{jobId}, a job id only, so /jobs/kinds and /jobs/all-users stay
        // out. Each kind decides its own permissions; a ROS 2 kind needs asset POST, which this role lacks.
        ...(config.app.addons?.useAssetDataCatalog?.enabled
            ? [
                  {
                      key: "dataCatalogQueryJobs",
                      constraint: {
                          entityType: {
                              S: "constraint",
                          },
                          sk: {
                              S: `initial_${roleIdClean}_allow_data_catalog_query_jobs`,
                          },
                          constraintId: {
                              S: `initial_${roleIdClean}_allow_data_catalog_query_jobs`,
                          },
                          criteriaAnd: {
                              L: [],
                          },
                          criteriaOr: {
                              L: [
                                  {
                                      M: {
                                          field: {
                                              S: "route__path",
                                          },
                                          id: {
                                              S: `${roleIdClean}_data_catalog_query_jobs_list`,
                                          },
                                          operator: {
                                              S: "equals",
                                          },
                                          value: {
                                              S: "/jobs",
                                          },
                                      },
                                  },
                                  {
                                      M: {
                                          field: {
                                              S: "route__path",
                                          },
                                          id: {
                                              S: `${roleIdClean}_data_catalog_query_jobs_one`,
                                          },
                                          operator: {
                                              S: "equals",
                                          },
                                          value: {
                                              S: "/jobs/[0-9A-HJKMNP-TV-Z]{26}",
                                          },
                                      },
                                  },
                              ],
                          },
                          description: {
                              S: "Allow GET on the caller's own jobs (a catalog query's job) for basic read only user",
                          },
                          groupPermissions: {
                              L: [
                                  {
                                      M: {
                                          groupId: {
                                              S: roleName,
                                          },
                                          id: {
                                              S: `${roleIdClean}-allow-get-data-catalog-query-jobs`,
                                          },
                                          permission: {
                                              S: "GET",
                                          },
                                          permissionType: {
                                              S: "allow",
                                          },
                                      },
                                  },
                              ],
                          },
                          name: {
                              S: `${roleIdClean}-allow-data-catalog-query-jobs`,
                          },
                          objectType: {
                              S: "api",
                          },
                      },
                  },
              ]
            : []),
    ];
}
