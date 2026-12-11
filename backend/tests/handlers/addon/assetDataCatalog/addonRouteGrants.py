# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The methods each shipped permission template allows on each Asset Data Catalog route.

``tests/handlers/auth/test_permission_templates_addon_routes.py`` reads ``ROUTE_GRANTS`` from this file
and checks every entry against the real policy generation and Casbin evaluation of every template in
``documentation/permissionsTemplates``. A template absent from a route's entry allows no method on it.
No template allows a data catalog route yet; the add-on's own templates record their decisions here.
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
)

ROUTE_GRANTS = {
    API_ADDON_DATA_CATALOG_ASSET_STATUS: {},
    API_ADDON_DATA_CATALOG_ASSET_SCHEMA: {},
    API_ADDON_DATA_CATALOG_ASSET_REPROCESS: {},
    API_ADDON_DATA_CATALOG_ASSET_QUERIES: {},
    API_ADDON_DATA_CATALOG_DATABASE_SCHEMA: {},
    API_ADDON_DATA_CATALOG_DATABASE_QUERIES: {},
    API_ADDON_DATA_CATALOG_QUERY: {},
    API_ADDON_DATA_CATALOG_QUERY_RESULTS: {},
    API_ADDON_DATA_CATALOG_QUERY_RESOLVE: {},
}
