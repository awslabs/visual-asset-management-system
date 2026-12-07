# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The web asset ingestion page's jest test asserts what POST /ingest-asset does with the relativeKey the page
sends from `web/src/components/single/ingestionRelativeKey.testdata.json`. This test runs every row through the
route's request model, the route's mapping to the path in the asset and the upload step's resolution
(`object_key_for_request`, which `uploadFile.normalize_s3_path` applies), so the two cannot drift (#2087)."""

import json
import os
import pathlib

import pytest
from pydantic import ValidationError

os.environ.setdefault("CREATE_ASSET_LAMBDA_FUNCTION_NAME", "test-create-asset")
os.environ.setdefault("FILE_UPLOAD_LAMBDA_FUNCTION_NAME", "test-file-upload")

from backend.backend.handlers.assets import ingestAsset  # noqa: E402
from common.assetLocations import object_key_for_request  # noqa: E402
from models.assetsV3 import IngestAssetInitializeRequestModel  # noqa: E402

TESTDATA = (pathlib.Path(__file__).resolve().parents[4] / "web" / "src" / "components" / "single"
            / "ingestionRelativeKey.testdata.json")


def _fixture():
    return json.loads(TESTDATA.read_text(encoding="utf-8"))


def _accepts(asset_id, relative_key):
    try:
        IngestAssetInitializeRequestModel(
            databaseId="db-1", assetId=asset_id, assetName="Model", description="A model to ingest",
            files=[{"relativeKey": relative_key, "file_size": 10}])
        return True
    except ValidationError:
        return False


@pytest.mark.unit
class TestWebIngestionRelativeKeyTestdata:
    def test_every_location_of_the_issue_has_both_forms(self):
        cases = _fixture()["cases"]
        locations = {case["location"] for case in cases}
        assert locations == {"iasset-1/", "team1/iasset-1/", "db-1/iasset-1/"}
        for location in locations:
            forms = {case["relativeKey"] for case in cases if case["location"] == location}
            assert forms == {"/model.glb", "iasset-1/model.glb"}

    @pytest.mark.parametrize("case", _fixture()["cases"], ids=lambda c: f"{c['location']}+{c['relativeKey']}")
    def test_the_route_answers_as_recorded(self, case):
        asset_id = _fixture()["assetId"]
        assert _accepts(asset_id, case["relativeKey"]) is case["accepted"]
        if case["accepted"]:
            path = ingestAsset.path_in_asset_of_ingest_key(asset_id, case["relativeKey"])
            assert object_key_for_request(case["location"], path) == case["key"]
