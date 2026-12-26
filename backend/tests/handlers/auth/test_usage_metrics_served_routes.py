# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which usage metrics routes the route listings offer (#3103)."""

import pytest

from backend.backend.common.apiRoutes import (
    API_ASSET_FAVORITE,
    API_ASSET_METRICS,
    API_ASSET_METRICS_FILES,
    API_FAVORITES,
)


@pytest.mark.unit
class TestServedRoutesAreListed:
    """A route leaves PENDING_ROUTES when its handler is wired: the metrics routes are served by the usage
    metrics service and the favorites routes by the favorites service, so the listings offer all four and
    nothing is pending."""

    def test_the_metrics_and_favorites_routes_are_listed(self):
        from backend.backend.common import apiRoutes
        public = set(apiRoutes.get_public_api_routes())
        assert {API_ASSET_METRICS, API_ASSET_METRICS_FILES, API_FAVORITES, API_ASSET_FAVORITE} <= public
        assert apiRoutes.PENDING_ROUTES == ()
