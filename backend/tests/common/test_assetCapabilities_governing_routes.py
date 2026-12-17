# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A registry entry's governing route must be a route VAMS serves, or the Tier 1 probe could never allow it."""

import pytest

import common.assetCapabilities as caps
from common.apiRoutes import ALL_API_ROUTES

pytestmark = pytest.mark.unit


def _is_registered_route(method, path_template):
    return any(route.path == path_template and method in route.methods for route in ALL_API_ROUTES)


def test_every_registry_governing_route_is_a_registered_route():
    for entry in caps.ASSET_CAPABILITIES:
        route = entry["governingRoute"]
        if route is not None:
            assert _is_registered_route(route["method"], route["pathTemplate"]), entry["id"]


def test_the_check_rejects_an_unregistered_route_and_accepts_a_registered_one():
    # Controls: the check is not vacuous.
    assert not _is_registered_route("POST", "/not/a/route")
    assert _is_registered_route("PUT", "/database/{databaseId}/assets/{assetId}")
