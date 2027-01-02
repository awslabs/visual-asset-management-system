# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tier 2 checks of the optional add-ons' routes that have a ``{databaseId}`` segment.

``common/auth/scopedListingChecks.py`` merges ``ADDON_SCOPED_TIER_TWO_CHECKS`` into the table a scoped
route listing (``GET /auth/routes/api/allowed?databaseId=...``) reads, so an add-on route that names a
database is decided for the scoped database like a core route. An entry is a tuple of
``(object type, action)`` pairs on the scoped database or asset, in the order the route's handler makes
them; each is the form the core ``ScopedCheck`` takes by default (the live record, always applied). A check
on an object a stored record or the request body decides is not listed: the API decides it on the call.

An add-on route with a ``{databaseId}`` segment fails ``test_routes_allowed_scope.py`` without an entry.
The lane cannot express an archived-record form, a GLOBAL-only or asset-rule condition, a fixed field or a
check on a stored record (``RECORD_UNKNOWN``); a route that needs one extends the lane first. The module
imports only add-on route constants, so the core table can import it.
"""

from typing import Dict, Tuple

from common.addonApiRoutes import (
    API_ADDON_DATA_CATALOG_ASSET_QUERIES,
    API_ADDON_DATA_CATALOG_ASSET_REPROCESS,
    API_ADDON_DATA_CATALOG_ASSET_SCHEMA,
    API_ADDON_DATA_CATALOG_ASSET_STATUS,
    API_ADDON_DATA_CATALOG_DATABASE_QUERIES,
    API_ADDON_DATA_CATALOG_DATABASE_SCHEMA,
    API_ADDON_DATA_CATALOG_ROS2_JOB,
    API_ADDON_DATA_CATALOG_ROS2_JOB_PROMOTE,
    API_ADDON_DATA_CATALOG_ROS2_JOBS,
)
from common.apiRouteTypes import DELETE, GET, POST

ADDON_SCOPED_TIER_TWO_CHECKS: Dict[Tuple[str, str], Tuple[Tuple[str, str], ...]] = {
    # Asset Data Catalog. Every route also re-checks the capability on the live asset row, which the
    # listing does not read. A database query classifies each asset of the database by its own asset
    # GET on the call (a full, partial or no match), so the listing decides the database GET only.
    (API_ADDON_DATA_CATALOG_ASSET_STATUS.path, GET): (("asset", "GET"),),
    (API_ADDON_DATA_CATALOG_ASSET_SCHEMA.path, GET): (("asset", "GET"),),
    (API_ADDON_DATA_CATALOG_ASSET_REPROCESS.path, POST): (("asset", "POST"),),
    (API_ADDON_DATA_CATALOG_ASSET_QUERIES.path, POST): (("asset", "GET"),),
    (API_ADDON_DATA_CATALOG_DATABASE_SCHEMA.path, GET): (("database", "GET"),),
    (API_ADDON_DATA_CATALOG_DATABASE_QUERIES.path, POST): (("database", "GET"),),
    # ROS 2 jobs: reads need the asset GET, a start, a cancel and a promotion the asset POST.
    (API_ADDON_DATA_CATALOG_ROS2_JOBS.path, GET): (("asset", "GET"),),
    (API_ADDON_DATA_CATALOG_ROS2_JOBS.path, POST): (("asset", "POST"),),
    (API_ADDON_DATA_CATALOG_ROS2_JOB.path, GET): (("asset", "GET"),),
    (API_ADDON_DATA_CATALOG_ROS2_JOB.path, DELETE): (("asset", "POST"),),
    (API_ADDON_DATA_CATALOG_ROS2_JOB_PROMOTE.path, POST): (("asset", "POST"),),
}
