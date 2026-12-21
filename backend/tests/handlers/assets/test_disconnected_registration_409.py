# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An asset on a registration that left the configuration answers one clear 409 (#1769, #1907).

Every handler that resolves an asset's bucket for S3 work reads the registration row and refuses a row that
is not connected (`common.bucketRegistrations.require_connected`), after authorization. Before this change
each copy of the lookup read the row by `bucketId`, ignored its state and went on to S3 (a generic 400 or
500, or a success with nothing done). The record-only answers (asset get and list) keep working and report
`bucketStatus`.
"""

import json
import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")
os.environ.setdefault("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "test-asset-file-versions-table")

from backend.backend.handlers.assets import assetFiles, assetVersions, uploadFile  # noqa: E402
from backend.backend.common.bucketRegistrations import BUCKET_NOT_CONNECTED_MESSAGE  # noqa: E402
from tests.handlers.assets.test_assetService_update_tag_scope import (  # noqa: E402
    _existing_asset,
    _load_asset_service,
)

ACTIVE = {"bucketId": "b1", "bucketName": "bkt", "baseAssetsPrefix": "/", "bucketRegion": "us-east-1"}
DISCONNECTED = {**ACTIVE, "retired": True, "retiredAt": "2026-01-01T00:00:00Z"}
PENDING_RUNTIME = {**ACTIVE, "source": "runtime", "status": "pending"}
DISABLED_RUNTIME = {**ACTIVE, "source": "runtime", "status": "disabled"}
ACTIVE_RUNTIME = {**ACTIVE, "source": "runtime", "status": "active"}
OLD_ROW = {"bucketId": "b1", "bucketName": "bkt", "baseAssetsPrefix": "/"}


class _Table:
    """A table whose query answers one row, whichever key is asked for."""

    def __init__(self, row):
        self.row = row
        self.calls = 0

    def query(self, **kwargs):
        self.calls += 1
        return {"Items": [dict(self.row)]} if self.row is not None else {"Items": []}

    def get_item(self, **kwargs):
        return {"Item": {"databaseId": "db-a", "defaultBucketId": "b1"}}


def _module_cases():
    """(id, module, function name, attribute holding the buckets table). The loaders run at test time: they
    stub neighbours in sys.modules for the load, which the collection phase does not allow."""
    from tests.handlers.assets.test_assetExportService_authz_fail_closed import _load_asset_export_service
    from tests.handlers.assets.test_createAsset_tag_scope import _load as _load_create_asset
    from tests.handlers.assets import test_downloadAsset_bulk, test_streamAsset_range_header_casing

    def _fresh(loader_module):
        """A private copy of the handler. The sibling loaders cache one module and their tests replace its
        `get_default_bucket_details` with a mock for good, so under a shared worker (xdist `--dist loadfile`
        in CI) the cached copy no longer holds the real lookup this test exercises."""
        cached = loader_module._cached_module
        loader_module._cached_module = None
        try:
            return loader_module._load()
        finally:
            loader_module._cached_module = cached

    _load_download = lambda: _fresh(test_downloadAsset_bulk)  # noqa: E731
    _load_stream = lambda: _fresh(test_streamAsset_range_header_casing)  # noqa: E731

    cases = [
        ("assetService", _load_asset_service(), "get_default_bucket_details", "buckets_table"),
        ("assetFiles", assetFiles, "get_default_bucket_details", "buckets_table"),
        ("assetVersions", assetVersions, "get_default_bucket_details", "buckets_table"),
        ("uploadFile", uploadFile, "get_default_bucket_details", "buckets_table"),
        ("downloadAsset", _load_download(), "get_default_bucket_details", "buckets_table"),
        ("streamAsset", _load_stream(), "get_default_bucket_details", "buckets_table"),
        ("assetExportService", _load_asset_export_service(), "get_default_bucket_details", "buckets_table"),
    ]
    create = _load_create_asset()
    cases.append(("createAsset", create, "get_default_bucket_details", "buckets_table"))
    return cases


def _lookup(module, name, bucket_id="b1"):
    function = getattr(module, name)
    if hasattr(module, "bucket_cache"):
        module.bucket_cache.clear()
    return function("db-a" if module.__name__.endswith("createAsset") else bucket_id)


@pytest.fixture
def cases():
    return _module_cases()


def _ids():
    return ["assetService", "assetFiles", "assetVersions", "uploadFile", "downloadAsset", "streamAsset",
            "assetExportService", "createAsset"]


@pytest.mark.unit
@pytest.mark.parametrize("index", range(8), ids=_ids())
class TestEveryBucketLookupRefusesADisconnectedRegistration:
    def _wire(self, cases, index, row):
        label, module, name, attribute = cases[index]
        table = _Table(row)
        original = getattr(module, attribute)
        setattr(module, attribute, table)
        if label == "createAsset":
            original_database_table = module.database_table
            module.database_table = table
        else:
            original_database_table = None

        def undo():
            setattr(module, attribute, original)
            if original_database_table is not None:
                module.database_table = original_database_table

        return module, name, undo

    @pytest.mark.parametrize("row", [DISCONNECTED, PENDING_RUNTIME, DISABLED_RUNTIME],
                             ids=["disconnected", "runtime-pending", "runtime-disabled"])
    def test_a_registration_that_is_not_connected_raises_the_409(self, cases, index, row):
        module, name, undo = self._wire(cases, index, row)
        try:
            with pytest.raises(Exception) as raised:
                _lookup(module, name)
        finally:
            undo()
        assert type(raised.value).__name__ == "BucketNotConnectedError"
        assert raised.value.status_code == 409
        assert raised.value.user_message == BUCKET_NOT_CONNECTED_MESSAGE

    @pytest.mark.parametrize("row", [ACTIVE, OLD_ROW, ACTIVE_RUNTIME], ids=["active", "2.6.x-row", "runtime-active"])
    def test_a_connected_registration_resolves_as_before(self, cases, index, row):
        module, name, undo = self._wire(cases, index, row)
        try:
            details = _lookup(module, name)
        finally:
            undo()
        assert details["bucketName"] == "bkt"

    def test_a_missing_row_keeps_the_generic_error(self, cases, index):
        module, name, undo = self._wire(cases, index, None)
        try:
            with pytest.raises(Exception) as raised:
                _lookup(module, name)
        finally:
            undo()
        assert type(raised.value).__name__ != "BucketNotConnectedError"


@pytest.mark.unit
class TestAssetServiceRecordOnlyAnswers:
    def test_the_listing_enrichment_reports_the_status_instead_of_refusing(self):
        m = _load_asset_service()
        original = m.buckets_table
        m.buckets_table = _Table(DISCONNECTED)
        try:
            details = m.get_default_bucket_details("b1", allow_disconnected=True)
        finally:
            m.buckets_table = original
        assert details["bucketStatus"] == "disconnected"
        assert details["bucketName"] == "bkt"

    def test_an_active_registration_reports_active(self):
        m = _load_asset_service()
        original = m.buckets_table
        m.buckets_table = _Table(OLD_ROW)
        try:
            details = m.get_default_bucket_details("b1", allow_disconnected=True)
        finally:
            m.buckets_table = original
        assert details["bucketStatus"] == "active"

    def test_the_page_enrichment_lists_every_asset_with_its_status(self):
        m = _load_asset_service()
        original = m.buckets_table
        m.buckets_table = _Table(DISCONNECTED)
        saved = m.enhance_assets_with_version_info
        m.enhance_assets_with_version_info = lambda items: [dict(i) for i in items]
        try:
            page = m.enrich_asset_listing_page([_existing_asset()])
        finally:
            m.buckets_table = original
            m.enhance_assets_with_version_info = saved
        assert page[0]["bucketName"] == "bkt"
        assert page[0]["bucketStatus"] == "disconnected"


def _event(method, path, body=None):
    event = {
        "requestContext": {"http": {"method": method, "path": path}},
        "pathParameters": {"databaseId": "db-a", "assetId": "asset-1"},
        "queryStringParameters": None,
    }
    if body is not None:
        event["body"] = json.dumps(body)
    return event


@pytest.mark.unit
class TestAssetServiceRoutes:
    """Archive, unarchive and permanent delete answered 200 with nothing done in S3 (#1769)."""

    def _wired(self, row, denied=False, archived=False):
        from tests.handlers.assets.test_assetService_authz_fail_closed import _wire

        m, spy, undo = _wire(archived=archived,
                             denied_actions=("DELETE", "PUT", "GET", "POST") if denied else ())
        # The real lookup against a registration row, not the stub `_wire` installs
        m.get_asset_bucket_details = lambda asset, allow_disconnected=False: m.get_default_bucket_details(
            asset["bucketId"], allow_disconnected=allow_disconnected)
        m.buckets_table = _Table(row)
        return m, undo

    @pytest.mark.parametrize("handler_name,method,path,body", [
        ("handle_delete_request", "DELETE", "/archiveAsset", {}),
        ("handle_delete_request", "DELETE", "/deleteAsset", {"confirmPermanentDelete": True}),
    ])
    def test_archive_and_delete_answer_409_and_write_nothing(self, handler_name, method, path, body):
        m, undo = self._wired(DISCONNECTED)
        try:
            response = getattr(m, handler_name)(_event(method, f"/database/db-a/assets/asset-1{path}", body))
        finally:
            undo()
        assert response["statusCode"] == 409, response
        assert json.loads(response["body"])["message"] == BUCKET_NOT_CONNECTED_MESSAGE
        m.asset_table.update_item.assert_not_called()
        m.asset_table.put_item.assert_not_called()
        m.asset_table.delete_item.assert_not_called()

    def test_unarchive_answers_409(self):
        m, undo = self._wired(DISCONNECTED, archived=True)
        try:
            response = m.handle_put_request(_event("PUT", "/database/db-a/assets/asset-1/unarchiveAsset",
                                                      {"confirmUnarchive": True}))
        finally:
            undo()
        assert response["statusCode"] == 409, response
        m.asset_table.put_item.assert_not_called()

    def test_a_caller_denied_on_the_asset_still_gets_403_before_the_bucket_is_read(self):
        m, undo = self._wired(DISCONNECTED, denied=True)
        table = m.buckets_table
        try:
            response = m.handle_delete_request(_event("DELETE", "/database/db-a/assets/asset-1/archiveAsset", {}))
        finally:
            undo()
        assert response["statusCode"] == 403, response
        assert table.calls == 0, "the registration was read before authorization"

    def test_asset_get_still_answers_and_reports_the_status(self):
        m, undo = self._wired(DISCONNECTED)
        m.enhance_asset_with_version_info = MagicMock(side_effect=lambda a: dict(a))
        try:
            response = m.handle_get_request(_event("GET", "/database/db-a/assets/asset-1"))
        finally:
            undo()
        assert response["statusCode"] == 200, response
        assert json.loads(response["body"])["bucketStatus"] == "disconnected"
