# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The assets handlers make the Tier 2 check the scoped route listing assumes for them.

Each case of ``tests/handlers/auth/scopedChecksHarness.py`` for this directory runs the route's handler
until its first Tier 2 check, which must be the first entry of
``common.auth.scopedListingChecks.SCOPED_TIER_TWO_CHECKS`` for the route and method.
"""

import pytest

from backend.backend.handlers.assets import assetFiles
from tests.handlers.assets.test_assetService_update_tag_scope import _load_asset_service
from tests.handlers.auth.scopedChecksHarness import assert_case, cases_for, stored_record


def _modules(monkeypatch):
    service = _load_asset_service()
    # The loaded assetService is one copy shared by this directory's tests, several of which replace
    # its record reader; read the stored record for the ids the handler asks for.
    monkeypatch.setattr(service, "get_asset_details", lambda databaseId, assetId, showArchived=False: {
        **stored_record(), "databaseId": databaseId, "assetId": assetId})
    return {"assetFiles": assetFiles, "assetService": service}


@pytest.mark.unit
@pytest.mark.parametrize("case", cases_for("assets"), ids=lambda case: case.id)
def test_the_first_tier_two_check_is_the_scoped_listing_tables(monkeypatch, case):
    assert_case(monkeypatch, _modules(monkeypatch)[case.module.split(".")[1]], case)
