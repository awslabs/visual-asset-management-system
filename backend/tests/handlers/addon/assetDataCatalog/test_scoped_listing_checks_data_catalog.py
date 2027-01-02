# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Tier 2 checks a scoped route listing applies to the Asset Data Catalog routes.

Six of the nine catalog routes and the five ROS 2 job routes have a ``{databaseId}`` segment, so ``common/addonScopedListingChecks.py`` lists
their checks (each on the scoped database or asset, in the order the route's handler makes them). The
handlers are shells, which make no check, so the table is pinned here against the design's Tier 2 column;
the tasks that implement the handlers replace the pin with cases that drive each handler.
"""

import pytest

from backend.backend.common import addonApiRoutes as routes
from backend.backend.common.addonScopedListingChecks import ADDON_SCOPED_TIER_TWO_CHECKS
from backend.backend.common.auth import scopedListingChecks as sc

pytestmark = [pytest.mark.unit,
              pytest.mark.temporary]  # pins the table until the handlers drive their own cases

EXPECTED = {
    ("API_ADDON_DATA_CATALOG_ASSET_STATUS", "GET"): (("asset", "GET"),),
    ("API_ADDON_DATA_CATALOG_ASSET_SCHEMA", "GET"): (("asset", "GET"),),
    ("API_ADDON_DATA_CATALOG_ASSET_REPROCESS", "POST"): (("asset", "POST"),),
    ("API_ADDON_DATA_CATALOG_ASSET_QUERIES", "POST"): (("asset", "GET"),),
    ("API_ADDON_DATA_CATALOG_DATABASE_SCHEMA", "GET"): (("database", "GET"),),
    ("API_ADDON_DATA_CATALOG_DATABASE_QUERIES", "POST"): (("database", "GET"),),
    # The ROS 2 job routes (#3195): GET to list and read, POST to start, cancel and promote, each on the asset.
    ("API_ADDON_DATA_CATALOG_ROS2_JOBS", "GET"): (("asset", "GET"),),
    ("API_ADDON_DATA_CATALOG_ROS2_JOBS", "POST"): (("asset", "POST"),),
    ("API_ADDON_DATA_CATALOG_ROS2_JOB", "GET"): (("asset", "GET"),),
    ("API_ADDON_DATA_CATALOG_ROS2_JOB", "DELETE"): (("asset", "POST"),),
    ("API_ADDON_DATA_CATALOG_ROS2_JOB_PROMOTE", "POST"): (("asset", "POST"),),
}


def test_the_table_is_the_designs_tier_two_column():
    expected = {(getattr(routes, name).path, method): checks for (name, method), checks in EXPECTED.items()}
    assert len(expected) == 11
    assert ADDON_SCOPED_TIER_TWO_CHECKS == expected


def test_every_data_catalog_route_with_a_database_segment_has_an_entry_and_no_other_has_one():
    named = {(route.path, method)
             for route in (*routes.ADDON_ASSET_DATA_CATALOG_ROUTES, *routes.ADDON_ASSET_DATA_CATALOG_ROS2_ROUTES)
             for method in route.methods if "{databaseId}" in route.path.split("/")}
    assert named
    assert set(ADDON_SCOPED_TIER_TWO_CHECKS) == named


def test_the_core_listing_table_carries_each_entry_as_a_scoped_check():
    for route, checks in ADDON_SCOPED_TIER_TWO_CHECKS.items():
        assert sc.SCOPED_TIER_TWO_CHECKS[route] == tuple(sc.ScopedCheck(o, a) for o, a in checks)
        assert route not in sc.CORE_SCOPED_TIER_TWO_CHECKS
