# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The nine Asset Data Catalog routes: paths, methods, switch and registration."""

import pytest

from backend.backend.common import addonApiRoutes as routes
from backend.backend.common.addonFeatures import ADDON_FEATURE_ASSET_DATA_CATALOG
from backend.backend.common.apiRoutes import ALL_API_ROUTES

pytestmark = pytest.mark.unit

_BASE = "/addon/data-catalog"
SPEC = [
    ("API_ADDON_DATA_CATALOG_ASSET_STATUS", f"{_BASE}/database/{{databaseId}}/assets/{{assetId}}/status", ("GET",)),
    ("API_ADDON_DATA_CATALOG_ASSET_SCHEMA", f"{_BASE}/database/{{databaseId}}/assets/{{assetId}}/schema", ("GET",)),
    ("API_ADDON_DATA_CATALOG_ASSET_REPROCESS", f"{_BASE}/database/{{databaseId}}/assets/{{assetId}}/reprocess", ("POST",)),
    ("API_ADDON_DATA_CATALOG_ASSET_QUERIES", f"{_BASE}/database/{{databaseId}}/assets/{{assetId}}/queries", ("POST",)),
    ("API_ADDON_DATA_CATALOG_DATABASE_SCHEMA", f"{_BASE}/database/{{databaseId}}/schema", ("GET",)),
    ("API_ADDON_DATA_CATALOG_DATABASE_QUERIES", f"{_BASE}/database/{{databaseId}}/queries", ("POST",)),
    ("API_ADDON_DATA_CATALOG_QUERY", f"{_BASE}/queries/{{queryId}}", ("GET", "DELETE")),
    ("API_ADDON_DATA_CATALOG_QUERY_RESULTS", f"{_BASE}/queries/{{queryId}}/results", ("GET",)),
    ("API_ADDON_DATA_CATALOG_QUERY_RESOLVE", f"{_BASE}/queries/{{queryId}}/resolve", ("POST",)),
]


@pytest.mark.parametrize("name,path,methods", SPEC)
def test_each_data_catalog_route_has_its_spec_path_and_methods(name, path, methods):
    route = getattr(routes, name)
    assert route.path == path
    assert tuple(route.methods) == methods
    assert route.category == "addons"


def test_the_table_covers_the_whole_route_group():
    assert [getattr(routes, name) for name, _, _ in SPEC] == list(routes.ADDON_ASSET_DATA_CATALOG_ROUTES)


def test_each_data_catalog_route_is_deployed_under_the_data_catalog_switch():
    assert len(routes.ADDON_ASSET_DATA_CATALOG_ROUTES) == 9
    for route in routes.ADDON_ASSET_DATA_CATALOG_ROUTES:
        assert route.addon_feature == ADDON_FEATURE_ASSET_DATA_CATALOG


def test_addon_routes_end_with_the_data_catalog_routes():
    # The add-on's own routes close the registry: the nine catalog routes, then the ROS 2 job routes (three
    # paths, five methods), which carry their own feature switch.
    ros2 = routes.ADDON_ASSET_DATA_CATALOG_ROS2_ROUTES
    assert len(routes.ADDON_ASSET_DATA_CATALOG_ROUTES) == 9
    # The two add-on job actions (outputs, promote); start, list, read and cancel are the core /jobs routes.
    assert sum(len(route.methods) for route in ros2) == 2
    assert not any("ros2-jobs" in route.path for route in routes.ADDON_ROUTES)
    assert routes.ADDON_ROUTES[-len(ros2):] == ros2
    assert routes.ADDON_ROUTES[-(9 + len(ros2)):-len(ros2)] == routes.ADDON_ASSET_DATA_CATALOG_ROUTES
    assert routes.ADDON_ROUTES[0] is routes.API_ADDON_PHYSNA_VIEWER


def test_every_data_catalog_route_is_in_all_api_routes():
    for route in routes.ADDON_ASSET_DATA_CATALOG_ROUTES:
        assert route in ALL_API_ROUTES
