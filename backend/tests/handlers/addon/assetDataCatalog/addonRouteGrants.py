# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The methods each shipped permission template allows on each Asset Data Catalog route.

``tests/handlers/auth/test_permission_templates_addon_routes.py`` reads ``ROUTE_GRANTS`` from this file
and checks every entry against the real policy generation and Casbin evaluation of every template in
``documentation/permissionsTemplates``. A template absent from a route's entry allows no method on it.
``asset-data-catalog-user.json`` reaches every method of each route: it runs and resolves queries,
reprocesses an asset (the reprocess route), cancels a query (the query DELETE route), and starts, cancels and promotes ROS 2 jobs. ``asset-data-catalog-readonly.json`` reads the
status, schema and query result routes (GET on the status, schema, database schema, query status and results routes) and runs and resolves queries
(POST on the asset query, database query and file resolution routes), and lists and reads ROS 2 jobs, but cannot reprocess an asset, cancel a query or start, cancel or promote a ROS 2 job. No core
template allows a data catalog route.
"""

from backend.backend.common.addonApiRoutes import (
    API_ADDON_DATA_CATALOG_ASSET_QUERIES,
    API_ADDON_DATA_CATALOG_ASSET_REPROCESS,
    API_ADDON_DATA_CATALOG_ASSET_SCHEMA,
    API_ADDON_DATA_CATALOG_ASSET_STATUS,
    API_ADDON_DATA_CATALOG_DATABASE_QUERIES,
    API_ADDON_DATA_CATALOG_DATABASE_SCHEMA,
    API_ADDON_DATA_CATALOG_QUERY,
    API_ADDON_DATA_CATALOG_QUERY_RESOLVE,
    API_ADDON_DATA_CATALOG_QUERY_RESULTS,
    API_ADDON_DATA_CATALOG_ROS2_JOB,
    API_ADDON_DATA_CATALOG_ROS2_JOB_PROMOTE,
    API_ADDON_DATA_CATALOG_ROS2_JOBS,
)

ROUTE_GRANTS = {
    API_ADDON_DATA_CATALOG_ASSET_STATUS: {"asset-data-catalog-readonly.json": ("GET",), "asset-data-catalog-user.json": ("GET",)},
    API_ADDON_DATA_CATALOG_ASSET_SCHEMA: {"asset-data-catalog-readonly.json": ("GET",), "asset-data-catalog-user.json": ("GET",)},
    API_ADDON_DATA_CATALOG_ASSET_REPROCESS: {"asset-data-catalog-user.json": ("POST",)},
    API_ADDON_DATA_CATALOG_ASSET_QUERIES: {"asset-data-catalog-readonly.json": ("POST",), "asset-data-catalog-user.json": ("POST",)},
    API_ADDON_DATA_CATALOG_DATABASE_SCHEMA: {"asset-data-catalog-readonly.json": ("GET",), "asset-data-catalog-user.json": ("GET",)},
    API_ADDON_DATA_CATALOG_DATABASE_QUERIES: {"asset-data-catalog-readonly.json": ("POST",), "asset-data-catalog-user.json": ("POST",)},
    API_ADDON_DATA_CATALOG_QUERY: {"asset-data-catalog-readonly.json": ("GET",), "asset-data-catalog-user.json": ("GET", "DELETE")},
    API_ADDON_DATA_CATALOG_QUERY_RESULTS: {"asset-data-catalog-readonly.json": ("GET",), "asset-data-catalog-user.json": ("GET",)},
    API_ADDON_DATA_CATALOG_QUERY_RESOLVE: {"asset-data-catalog-readonly.json": ("POST",), "asset-data-catalog-user.json": ("POST",)},
    # ROS 2 jobs: the read-only template lists and reads jobs; the user template also starts, cancels and promotes.
    API_ADDON_DATA_CATALOG_ROS2_JOBS: {"asset-data-catalog-readonly.json": ("GET",), "asset-data-catalog-user.json": ("GET", "POST")},
    API_ADDON_DATA_CATALOG_ROS2_JOB: {"asset-data-catalog-readonly.json": ("GET",), "asset-data-catalog-user.json": ("GET", "DELETE")},
    API_ADDON_DATA_CATALOG_ROS2_JOB_PROMOTE: {"asset-data-catalog-user.json": ("POST",)},
}
