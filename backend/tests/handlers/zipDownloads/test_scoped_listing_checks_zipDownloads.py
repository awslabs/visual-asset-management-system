# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The zipDownloads handlers make the Tier 2 checks the scoped route listing assumes for them.

Each case of ``tests/handlers/auth/scopedChecksHarness.py`` for this directory runs the route's handler
through its Tier 2 checks, which must be the entry of
``common.auth.scopedListingChecks.SCOPED_TIER_TWO_CHECKS`` for the route and method.
"""

import pytest

from backend.tests.handlers.zipDownloads import zipHarness
from tests.handlers.auth.scopedChecksHarness import (
    ASSET_ID, CLAIMS, DATABASE_ID, REQUEST_ID, assert_case, cases_for)


def _service():
    env = zipHarness.load_handlers()
    zipHarness.put_asset(env, asset_id=ASSET_ID, database_id=DATABASE_ID)
    # The caller's own job under the asset path, which the routes naming a request read first.
    env.zip.put_item(Item={"userId": CLAIMS["tokens"][0], "requestId": REQUEST_ID,
                           "databaseId": DATABASE_ID, "assetId": ASSET_ID, "status": "completed"})
    return env.svc


@pytest.mark.unit
@pytest.mark.parametrize("case", cases_for("zipDownloads"), ids=lambda case: case.id)
def test_the_tier_two_checks_are_the_scoped_listing_tables(monkeypatch, case):
    assert_case(monkeypatch, _service(), case)
