# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An export whose listing S3 refuses on the registered bucket owner does not answer an empty asset.

`list_s3_files` and the collecting loop of `export_assets` logged every listing error and left the asset
out, so a wrong `bucketAccountId` produced `200` with `files: []`. When the refusal was recorded as an
owner mismatch the error now propagates, and `audited_handler` answers the fixed 403. An ordinary listing
error keeps the previous behaviour.
"""

import importlib.util
import os
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError

from tests.handlers.assets.test_assetExportService_authz_fail_closed import _load_asset_export_service
from tests.handlers.assets.test_assetExportService_file_paging import (
    _CountingQueryClient,
    _FakeS3,
    _PREFIX,
    _asset_item,
    _keys,
    _offline_patches,
)


# The root conftest replaces `common` with a mock, so the real record is loaded by path and bound into
# the export module for the test.
_spec = importlib.util.spec_from_file_location(
    "_real_bucket_owner_mismatch",
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "common", "bucketOwnerMismatch.py"))
bucketOwnerMismatch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bucketOwnerMismatch)


class _RefusingS3(_FakeS3):
    def __init__(self, mismatch):
        super().__init__({_PREFIX: _keys(3)})
        self.mismatch = mismatch

    def list_object_versions(self, **kwargs):
        if self.mismatch:
            bucketOwnerMismatch.note_bucket_owner_mismatch()
        raise ClientError({'Error': {'Code': 'AccessDenied', 'Message': 'denied'}}, 'ListObjectVersions')


def _export(m, s3):
    assets = [_asset_item()]
    patches = _offline_patches(m, s3, _CountingQueryClient(), assets)
    for one in patches:
        one.start()
    patches.append(patch.object(m, "bucket_owner_mismatch_seen", bucketOwnerMismatch.bucket_owner_mismatch_seen))
    for one in patches[-1:]:
        one.start()
    try:
        request_model = m.AssetExportRequestModel(fetchAssetRelationships=False)
        return m.export_assets("db1", assets[0]["assetId"], request_model, {"tokens": ["alice"], "roles": []},
                               {"requestContext": {}})
    finally:
        for one in reversed(patches):
            one.stop()


@pytest.fixture(autouse=True)
def _reset():
    bucketOwnerMismatch.reset_bucket_owner_mismatch()
    yield
    bucketOwnerMismatch.reset_bucket_owner_mismatch()


@pytest.mark.unit
class TestExportOnAnOwnerMismatch:
    def test_an_owner_mismatch_is_raised_not_an_empty_page(self):
        m = _load_asset_export_service()
        with pytest.raises(ClientError):
            _export(m, _RefusingS3(mismatch=True))

    def test_an_ordinary_listing_error_keeps_the_empty_answer(self):
        m = _load_asset_export_service()
        result = _export(m, _RefusingS3(mismatch=False))
        assert not result["assets"] or result["assets"][0]["files"] == []
