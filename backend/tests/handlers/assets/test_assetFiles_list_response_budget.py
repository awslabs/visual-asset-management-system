# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A file list page whose response would pass the Lambda response limit is refused with a 400.

Long non-ASCII keys cost six bytes per character in the JSON body and appear in three fields of
every item, so a full page can exceed the limit while the default page size stays far below it.
"""

import copy
import json
from unittest.mock import MagicMock

import pytest

from backend.backend.handlers.assets import assetFiles as files_svc

CLAIMS = {"tokens": ["alice"], "roles": ["admin"], "mfaEnabled": False}
EVENT = {
    "pathParameters": {"databaseId": "db1", "assetId": "asset-01"},
    "queryStringParameters": {"pageSize": "1000"},
    "requestContext": {"http": {"method": "GET", "path": "/database/db1/assets/asset-01/listFiles"}},
}


def _page(count, name):
    items = [files_svc.AssetFileItemModel(
        fileName=name, key=f"asset-01/{i}/{name}", relativePath=f"/{i}/{name}", isFolder=False,
        dateCreatedCurrentVersion="2026-01-01T00:00:00+00:00") for i in range(count)]
    return files_svc.ListAssetFilesResponseModel(items=items, NextToken=None)


@pytest.fixture
def handler(monkeypatch):
    monkeypatch.setattr(files_svc, "request_to_claims", lambda event: CLAIMS)
    enforcer = MagicMock()
    enforcer.return_value.enforceAPI.return_value = True
    monkeypatch.setattr(files_svc, "CasbinEnforcer", enforcer)
    monkeypatch.setattr(files_svc, "log_action", MagicMock())

    def call(page):
        monkeypatch.setattr(files_svc, "list_asset_files", lambda *a, **k: page)
        return files_svc.handle_list_files(copy.deepcopy(EVENT), None)

    return call


@pytest.mark.unit
class TestListFilesResponseBudget:
    def test_a_page_of_long_non_ascii_names_over_the_limit_is_refused(self, handler):
        response = handler(_page(1000, "\u00e9" * 300))
        assert response["statusCode"] == 400
        assert json.loads(response["body"])["message"] == files_svc.LIST_FILES_TOO_LARGE_MESSAGE

    def test_a_page_of_short_names_is_returned(self, handler):
        response = handler(_page(1000, "model.glb"))
        assert response["statusCode"] == 200
        assert len(json.loads(response["body"])["items"]) == 1000

    def test_a_smaller_page_of_the_same_long_names_is_returned(self, handler):
        assert handler(_page(100, "\u00e9" * 300))["statusCode"] == 200
