# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A sweep call that listed a bound database before the database was deleted does not register the
assets of a re-created database of the same id while the deleted generation moves (#2475)."""

from unittest.mock import patch

import pytest

from handlers.compliance import complianceEvaluateService as svc
from handlers.compliance import complianceEvaluationStore as store

DB = "db1"
SCHEMA = "schema1"


def _walk():
    walk = svc._SweepWalk()
    return walk


@pytest.mark.unit
class TestRegistrationStopsWhileTheDeletedGenerationMoves:

    def test_a_move_that_starts_between_two_pages_stops_the_registration(self):
        pages = [(2, {"k": 1}), (3, {"k": 2}), (4, None)]
        moving = iter([False, True])
        with patch.object(store, "database_moving", side_effect=lambda _: next(moving)), \
                patch.object(store, "register_unrecorded_assets_page",
                             side_effect=pages) as page:
            walk = _walk()
            cursor = walk.register(DB, SCHEMA, None)
        assert page.call_count == 1
        assert cursor is None
        assert walk.registered == 2

    def test_a_move_in_progress_at_the_start_registers_nothing(self):
        with patch.object(store, "database_moving", return_value=True), \
                patch.object(store, "register_unrecorded_assets_page") as page:
            walk = _walk()
            assert walk.register(DB, SCHEMA, {"k": 0}) is None
        page.assert_not_called()
        assert walk.registered == 0

    def test_without_a_move_every_page_is_registered(self):
        pages = [(2, {"k": 1}), (3, None)]
        with patch.object(store, "database_moving", return_value=False) as moving, \
                patch.object(store, "register_unrecorded_assets_page", side_effect=pages):
            walk = _walk()
            assert walk.register(DB, SCHEMA, None) is None
        assert walk.registered == 5
        assert moving.call_count == 2
