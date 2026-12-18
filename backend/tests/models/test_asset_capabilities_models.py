# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The `assetCapabilities` field on the asset request and response models."""

import pytest
from pydantic import ValidationError

from models.assetsV3 import (
    AssetResponseModel,
    CreateAssetRequestModel,
    CreateAssetResponseModel,
    IngestAssetCompleteRequestModel,
    IngestAssetInitializeRequestModel,
    UpdateAssetRequestModel,
)

pytestmark = pytest.mark.unit

CREATE = {"databaseId": "db01", "assetName": "n", "description": "desc", "isDistributable": True}
INGEST_INIT = {**CREATE, "assetId": "a1", "files": [{"relativeKey": "a1/f.txt", "file_size": 1}]}
INGEST_COMPLETE = {**CREATE, "assetId": "a1", "uploadId": "u1",
                   "files": [{"relativeKey": "a1/f.txt", "uploadIdS3": "s1", "parts": [{"PartNumber": 1, "ETag": "e1"}]}]}
UPDATE = {"description": "desc text"}


def _ids(count):
    return [f"cap{chr(97 + i // 26)}{chr(97 + i % 26)}" for i in range(count)]


@pytest.mark.parametrize("model,base", [
    (CreateAssetRequestModel, CREATE),
    (UpdateAssetRequestModel, UPDATE),
    (IngestAssetInitializeRequestModel, INGEST_INIT),
    (IngestAssetCompleteRequestModel, INGEST_COMPLETE),
])
class TestRequestModels:
    def test_bad_ids_duplicates_and_too_many_are_refused(self, model, base):
        for bad in (["Bad"], ["abc", "abc"], _ids(33), ["ab"], [""]):
            with pytest.raises(ValidationError):
                model(**base, assetCapabilities=bad)

    def test_up_to_32_valid_ids_pass(self, model, base):
        assert model(**base, assetCapabilities=_ids(32)).assetCapabilities == _ids(32)

    def test_omitted_and_null_are_none_and_empty_stays_empty(self, model, base):
        assert model(**base).assetCapabilities is None
        assert model(**base, assetCapabilities=None).assetCapabilities is None
        assert model(**base, assetCapabilities=[]).assetCapabilities == []


def test_an_update_with_only_capabilities_passes_the_at_least_one_rule():
    assert UpdateAssetRequestModel(assetCapabilities=[]).assetCapabilities == []
    with pytest.raises(ValidationError):
        UpdateAssetRequestModel()


def test_responses_default_to_an_empty_list():
    assert CreateAssetResponseModel(assetId="a1", message="m").assetCapabilities == []
    response = AssetResponseModel(databaseId="db01", assetId="a1", assetName="n", description="desc",
                                  isDistributable=True)
    assert response.assetCapabilities == []
    kept = AssetResponseModel(databaseId="db01", assetId="a1", assetName="n", description="desc",
                              isDistributable=True, assetCapabilities=["goneCap"])
    assert kept.assetCapabilities == ["goneCap"]
