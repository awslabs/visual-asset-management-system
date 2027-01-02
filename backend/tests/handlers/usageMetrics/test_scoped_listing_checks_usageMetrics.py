# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The usage metrics handlers make the Tier 2 checks the scoped route listing assumes for them.

Each case of ``tests/handlers/auth/scopedChecksHarness.py`` for this directory runs the route's handler
through its Tier 2 checks, which must be the entry of
``common.auth.scopedListingChecks.SCOPED_TIER_TWO_CHECKS`` for the route and method.
"""

from unittest.mock import MagicMock

import pytest

from backend.tests.handlers.usageMetrics import test_favoritesService as favorites_tests
from backend.tests.handlers.usageMetrics import test_usageMetricsService as service_tests
from tests.handlers.auth.scopedChecksHarness import assert_case, cases_for, stored_reader


def _service(monkeypatch):
    monkeypatch.setenv("USAGE_METRICS_ENABLED", "true")
    module = service_tests._load()
    # The counters table answers "no row"; the harness refuses every real AWS call.
    table = MagicMock()
    table.get_item.return_value = {}
    table.query.return_value = {"Items": []}
    monkeypatch.setattr(module, "metrics_table", lambda: table)
    # The caller's own favorites row: the harness refuses every real AWS call.
    favorites = MagicMock()
    favorites.get_item.return_value = {}
    monkeypatch.setattr(module, "favorites_table", lambda: favorites)
    # The harness's stored record, in the pass's record form, for the ids the handler asks for.
    monkeypatch.setattr(module, "_get_asset", lambda database_id, asset_id: stored_reader(database_id, asset_id))
    return module


def _favorites(monkeypatch):
    module = favorites_tests._load()
    # The favorites table answers success; the harness refuses every real AWS call.
    monkeypatch.setattr(module, "add_favorite", lambda *args, **kwargs: True)
    monkeypatch.setattr(module, "remove_favorite", lambda *args, **kwargs: True)
    monkeypatch.setattr(module, "max_favorites_per_user", lambda: 5000)
    monkeypatch.setattr(module, "usage_metrics_enabled", lambda: True)
    monkeypatch.setattr(module, "_get_asset", lambda database_id, asset_id: stored_reader(database_id, asset_id))
    return module


@pytest.mark.unit
@pytest.mark.parametrize("case", cases_for("usageMetrics"), ids=lambda case: case.id)
def test_the_tier_two_checks_are_the_scoped_listing_tables(monkeypatch, case):
    module = _favorites(monkeypatch) if case.module.endswith("favoritesService") else _service(monkeypatch)
    assert_case(monkeypatch, module, case)
