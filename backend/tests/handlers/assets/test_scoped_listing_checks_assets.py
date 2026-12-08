# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The assets handlers make the Tier 2 checks the scoped route listing assumes for them.

Each case of ``tests/handlers/auth/scopedChecksHarness.py`` for this directory runs the route's handler
through its Tier 2 checks, which must be the entry of
``common.auth.scopedListingChecks.SCOPED_TIER_TWO_CHECKS`` for the route and method.
"""

import pytest

from backend.backend.handlers.assets import assetFiles, assetVersions
from tests.handlers.assets import (
    test_downloadAsset_bulk, test_streamAsset_range_header_casing,
    test_streamAuxiliaryPreviewAsset_range_header_casing)
from tests.handlers.assets.test_assetExportService_authz_fail_closed import _load_asset_export_service
from tests.handlers.assets.test_assetHistory_handler import _load as _load_asset_history
from tests.handlers.assets.test_assetService_update_tag_scope import _load_asset_service
from tests.handlers.auth.scopedChecksHarness import assert_case, cases_for, stored_record


def _stored(databaseId, assetId, *args, **kwargs):
    return {**stored_record(), "databaseId": databaseId, "assetId": assetId}


def _modules(monkeypatch, name):
    if name == "assetService":
        service = _load_asset_service()
        # The loaded assetService is one copy shared by this directory's tests, several of which
        # replace its record reader; read the stored record for the ids the handler asks for.
        monkeypatch.setattr(service, "get_asset_details", _stored)
        return service
    return {
        "assetFiles": lambda: assetFiles,
        "assetVersions": lambda: assetVersions,
        "downloadAsset": test_downloadAsset_bulk._load,
        "streamAsset": test_streamAsset_range_header_casing._load,
        "streamAuxiliaryPreviewAsset": test_streamAuxiliaryPreviewAsset_range_header_casing._load,
        "assetExportService": _load_asset_export_service,
        "assetHistory": _load_asset_history,
    }[name]()


@pytest.mark.unit
@pytest.mark.parametrize("case", cases_for("assets"), ids=lambda case: case.id)
def test_the_tier_two_checks_are_the_scoped_listing_tables(monkeypatch, case):
    assert_case(monkeypatch, _modules(monkeypatch, case.module.split(".")[1]), case)
