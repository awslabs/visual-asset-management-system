# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The assets handlers make the Tier 2 checks the scoped route listing assumes for them.

Each case of ``tests/handlers/auth/scopedChecksHarness.py`` for this directory runs the route's handler
through its Tier 2 checks, which must be the entry of
``common.auth.scopedListingChecks.SCOPED_TIER_TWO_CHECKS`` for the route and method.
"""

import random

import pytest

from backend.backend.handlers.assets import assetFiles, assetVersions
from tests.handlers.assets import (
    test_downloadAsset_bulk, test_streamAsset_range_header_casing,
    test_streamAuxiliaryPreviewAsset_range_header_casing)
from tests.handlers.assets.test_assetExportService_authz_fail_closed import _load_asset_export_service
from tests.handlers.assets.test_assetHistory_handler import _load as _load_asset_history
from tests.handlers.assets.test_assetService_update_tag_scope import _load_asset_service
from tests.handlers.auth.scopedChecksHarness import (
    ALLOW_ALL, DATABASE_ID, Case, assert_case, cases_for, run, sc, stored_reader)


def _modules(monkeypatch, name):
    module = {
        "assetService": _load_asset_service,
        "assetFiles": lambda: assetFiles,
        "assetVersions": lambda: assetVersions,
        "downloadAsset": test_downloadAsset_bulk._load,
        "streamAsset": test_streamAsset_range_header_casing._load,
        "streamAuxiliaryPreviewAsset": test_streamAuxiliaryPreviewAsset_range_header_casing._load,
        "assetExportService": _load_asset_export_service,
        "assetHistory": _load_asset_history,
    }[name]()
    # Each loaded module is one copy shared by this directory's tests (and, under pytest-xdist, by
    # whichever tests ran before this one on the worker), several of which assign their own record
    # reader (for example ``db1``/``asset1``) on it without restoring it. Read the stored record for the
    # ids the handler asks for, whatever ran before, in the pass's record form.
    if hasattr(module, "get_asset_details"):
        monkeypatch.setattr(module, "get_asset_details", stored_reader)
    return module


@pytest.mark.unit
@pytest.mark.parametrize("case", cases_for("assets"), ids=lambda case: case.id)
def test_the_tier_two_checks_are_the_scoped_listing_tables(monkeypatch, case):
    assert_case(monkeypatch, _modules(monkeypatch, case.module.split(".")[1]), case)


_CASES = cases_for("assets")


@pytest.mark.unit
@pytest.mark.parametrize("order", ["reversed", "shuffled"])
def test_the_cases_pass_in_any_order_after_a_test_leaves_its_own_reader_on_a_module(monkeypatch, order):
    """The cases do not depend on what ran before them in the process.

    A test that assigns its own record reader on a loaded handler module without restoring it (as
    ``test_downloadAsset_bulk._wire_asset_context`` does) must not change what a case sees."""
    for module in (test_downloadAsset_bulk._load(), test_streamAsset_range_header_casing._load(),
                   test_streamAuxiliaryPreviewAsset_range_header_casing._load()):
        monkeypatch.setattr(module, "get_asset_details", lambda *a, **k: {
            "databaseId": "leaked-db", "assetId": "leaked-asset", "isDistributable": True,
            "bucketId": "b", "assetLocation": {"Key": "leaked-asset/"}})
    ordered = list(reversed(_CASES)) if order == "reversed" else random.Random(2503).sample(_CASES, len(_CASES))
    for case in ordered:
        with monkeypatch.context() as scope:
            assert_case(scope, _modules(scope, case.module.split(".")[1]), case)


_REVERT = ("/database/{databaseId}/assets/{assetId}/revertAssetVersion/{assetVersionId}", "POST")
_METADATA_DELETE = ("/database/{databaseId}/assets/{assetId}/metadata", "DELETE")


@pytest.mark.unit
def test_a_revert_that_restores_metadata_adds_the_metadata_delete_entrys_checks(monkeypatch):
    """With ``revertMetadata`` the revert's Tier 2 checks are its own entry followed by the metadata
    route's DELETE entry, so the listing's answer for that route decides the option."""
    case = Case("assets.assetVersions", *_REVERT, {"comment": "c", "revertMetadata": True})
    calls, response = run(monkeypatch, _modules(monkeypatch, "assetVersions"), case, allow=ALLOW_ALL)
    expected = sc.SCOPED_TIER_TWO_CHECKS[_REVERT] + sc.SCOPED_TIER_TWO_CHECKS[_METADATA_DELETE]
    made = [(obj.get("object__type"), action, obj.get("databaseId")) for obj, action in calls
            if obj.get("object__type") != "api"]
    assert made == [(check.object_type, check.action, DATABASE_ID) for check in expected], (made, response)
    assert all(check.record == sc.RECORD_LIVE and check.when == sc.WHEN_ALWAYS for check in expected)
