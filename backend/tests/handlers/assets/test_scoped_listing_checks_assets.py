# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The assets handlers make the Tier 2 checks the scoped route listing assumes for them.

Each case of ``tests/handlers/auth/scopedChecksHarness.py`` for this directory runs the route's handler
through its Tier 2 checks, which must be the entry of
``common.auth.scopedListingChecks.SCOPED_TIER_TWO_CHECKS`` for the route and method, or for the create
route, whose body names the database, the checks of its ``SCOPED_BODY_DATABASE_CHECKS`` entry.
"""

import random
from unittest.mock import MagicMock

import pytest

from backend.backend.handlers.assets import assetFiles, assetVersions
from tests.handlers.assets import (
    test_downloadAsset_bulk, test_streamAsset_range_header_casing,
    test_streamAuxiliaryPreviewAsset_range_header_casing)
from tests.handlers.assets.test_assetExportService_authz_fail_closed import _load_asset_export_service
from tests.handlers.assets.test_assetHistory_handler import _load as _load_asset_history
from tests.handlers.assets.test_assetService_update_tag_scope import _load_asset_service
from tests.handlers.assets.test_createAsset_conditional_put import _load as _load_create_asset
from tests.handlers.auth.scopedChecksHarness import (
    ALLOW_ALL, ASSET_ID, DATABASE_ID, Case, _Recorder, assert_case, cases_for, run, sc, stored_reader)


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
        # A fresh copy: other createAsset tests replace its module functions on the shared one.
        "createAsset": lambda: _load_create_asset(fresh=True),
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


_CREATE = ("/assets", "POST")


def _create_database_ids():
    """(database id in the body, whether the listing's entry refuses it) at the entry's edges."""
    entry = sc.SCOPED_BODY_DATABASE_CHECKS[_CREATE]
    shortest = entry.min_database_id_length
    return [("GLOBAL", not entry.accepts_global), ("x" * (shortest - 1), True), ("x" * shortest, False)]


@pytest.mark.unit
@pytest.mark.parametrize("database_id, refused", _create_database_ids(),
                         ids=["global", "below-minimum-length", "minimum-length"])
def test_the_create_refuses_before_its_check_the_body_databases_its_entry_refuses(
        monkeypatch, database_id, refused):
    """The scoped listing never offers a create for a database id its entry refuses; the handler
    answers those with a 400 before any Tier 2 check, and reaches its check (refused here, so 403)
    for the shortest id the entry accepts."""
    case = next(case for case in cases_for("assets") if (case.template, case.method) == _CREATE)
    calls, response = run(monkeypatch, _modules(monkeypatch, "createAsset"), case, database=database_id)
    if refused:
        assert response["statusCode"] == 400, response
        # The recorder holds each Tier 2 check; the accepted id below shows it records the create's.
        assert calls == []
    else:
        assert response["statusCode"] == 403, response
        assert calls == [({"object__type": "asset", "databaseId": database_id, "assetName": "a new asset",
                           "tags": []}, "PUT")]


_REVERT = ("/database/{databaseId}/assets/{assetId}/revertAssetVersion/{assetVersionId}", "POST")
_METADATA_DELETE = ("/database/{databaseId}/assets/{assetId}/metadata", "DELETE")
_FILE_METADATA_DELETE = ("/database/{databaseId}/assets/{assetId}/metadata/file", "DELETE")


def _route_paths(template):
    return template.replace("{databaseId}", DATABASE_ID).replace("{assetId}", ASSET_ID).replace(
        "{assetVersionId}", "1")


@pytest.mark.unit
@pytest.mark.parametrize("version_files, delete_routes", [
    ([{"relativeKey": "f1.txt", "versionId": "v1"}], (_METADATA_DELETE, _FILE_METADATA_DELETE)),
    ([], (_METADATA_DELETE,)),
], ids=["version-with-files", "version-without-files"])
def test_a_revert_that_restores_metadata_adds_the_metadata_delete_routes_checks(
        monkeypatch, version_files, delete_routes):
    """With ``revertMetadata`` the revert's route checks add DELETE on the metadata routes it removes
    keys from (the file metadata route's when the version holds files), and its Tier 2 checks are its
    own entry followed by those routes' DELETE entry, so the listing's answers for those routes decide
    the option."""
    module = _modules(monkeypatch, "assetVersions")
    route_checks = []
    monkeypatch.setattr(_Recorder, "enforceAPI", lambda self, event, method="", *a, **k: route_checks.append(
        (event["requestContext"]["http"]["path"], method or event["requestContext"]["http"]["method"])) or True)
    # The version's stored rows, as far as the revert reads them before its first write; the run stops at
    # that write
    monkeypatch.setattr(module, "get_asset_s3_location", lambda asset: ("b", ASSET_ID + "/"))
    monkeypatch.setattr(module, "get_asset_version_metadata", lambda *a, **k: {"assetVersionId": "1"})
    monkeypatch.setattr(module, "get_asset_file_versions", lambda *a, **k: {"files": version_files})
    monkeypatch.setattr(module, "reserve_next_asset_version", MagicMock(
        side_effect=module.VAMSGeneralErrorResponse("stopped at the first write")))
    case = Case("assets.assetVersions", *_REVERT, {"comment": "c", "revertMetadata": True})
    calls, response = run(monkeypatch, module, case, allow=ALLOW_ALL)
    assert "stopped at the first write" in response["body"], response
    assert route_checks == [(_route_paths(_REVERT[0]), "POST")] + [
        (_route_paths(template), method) for template, method in delete_routes], (route_checks, response)
    expected = sc.SCOPED_TIER_TWO_CHECKS[_REVERT] + sc.SCOPED_TIER_TWO_CHECKS[_METADATA_DELETE]
    # Each metadata route's DELETE entry is the same one check on the asset, made once
    assert all(sc.SCOPED_TIER_TWO_CHECKS[route] == sc.SCOPED_TIER_TWO_CHECKS[_METADATA_DELETE]
               for route in delete_routes)
    made = [(obj.get("object__type"), action, obj.get("databaseId")) for obj, action in calls
            if obj.get("object__type") != "api"]
    assert made == [(check.object_type, check.action, DATABASE_ID) for check in expected], (made, response)
    assert all(check.record == sc.RECORD_LIVE and check.when == sc.WHEN_ALWAYS for check in expected)
