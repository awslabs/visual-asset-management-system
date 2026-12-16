# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""#977: the asset request arrays carry a count limit.

Tags (create, update, ingest initialize and complete) accept at most MAX_TAGS_PER_ASSET_REQUEST entries and an
asset version request lists at most MAX_FILES_PER_ASSET_VERSION_REQUEST files; one more is a validation error
(the handlers answer 400 with the message). An update that leaves `tags` out never checks the limit, so an
asset that already holds more tags (written before the limit) can still be edited. The subscription request
already accepts exactly one subscriber. `VAMS_API.yaml` states the same bounds.
"""

import pathlib

import pytest
import yaml

from backend.backend.models import assetsV3 as m
from pydantic import ValidationError

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

N = m.MAX_TAGS_PER_ASSET_REQUEST
F = m.MAX_FILES_PER_ASSET_VERSION_REQUEST


def _tags(count):
    return [f"tag{i}" for i in range(count)]


def _create(tags):
    return m.CreateAssetRequestModel(
        databaseId="db1x", assetName="asset", description="a description", isDistributable=True, tags=tags)


def _initialize(tags):
    return m.IngestAssetInitializeRequestModel(
        databaseId="db1x", assetId="asset1", assetName="asset", description="a description", tags=tags,
        files=[{"relativeKey": "asset1/a.txt", "file_size": 1}])


def _complete(tags):
    return m.IngestAssetCompleteRequestModel(
        databaseId="db1x", assetId="asset1", assetName="asset", description="a description", tags=tags,
        uploadId="u1", files=[{"relativeKey": "asset1/a.txt", "uploadIdS3": "s3u", "parts": [{"PartNumber": 1, "ETag": "e"}]}])


def _update(tags):
    return m.UpdateAssetRequestModel(tags=tags)


@pytest.mark.parametrize("build", [_create, _initialize, _complete, _update],
                         ids=["create", "ingestInitialize", "ingestComplete", "update"])
class TestTagCountLimit:
    def test_the_limit_is_accepted(self, build):
        assert len(build(_tags(N)).tags) == N

    def test_one_more_is_refused(self, build):
        with pytest.raises(ValidationError) as error:
            build(_tags(N + 1))
        assert "at most" in str(error.value) and "tags" in str(error.value)


def test_an_update_without_tags_is_not_checked():
    assert m.UpdateAssetRequestModel(assetName="renamed").tags is None


def _version(count):
    return m.CreateAssetVersionRequestModel(
        comment="c", files=[{"relativeKey": f"f{i}.txt", "versionId": "v"} for i in range(count)])


def test_version_files_limit():
    assert len(_version(F).files) == F
    with pytest.raises(ValidationError) as error:
        _version(F + 1)
    assert "at most" in str(error.value)


def test_version_request_without_files_is_not_checked():
    assert m.CreateAssetVersionRequestModel(comment="c", useLatestFiles=True).files is None


class TestContract:
    """VAMS_API.yaml states the bounds the models enforce."""

    @pytest.fixture(scope="class")
    def schemas(self):
        spec = yaml.safe_load((REPO_ROOT / "documentation" / "VAMS_API.yaml").read_text())
        return spec["components"]["schemas"]

    @pytest.mark.parametrize("schema", ["createAssetRequest", "ingestAssetInitializeRequest",
                                        "ingestAssetCompleteRequest", "assetUpdate"])
    def test_tags_maxitems_equals_the_model_limit(self, schemas, schema):
        assert schemas[schema]["properties"]["tags"]["maxItems"] == N

    def test_version_files_maxitems_equals_the_model_limit(self, schemas):
        assert schemas["createAssetVersionRequest"]["properties"]["files"]["maxItems"] == F

    def test_subscribers_accept_exactly_one(self, schemas):
        assert schemas["subscribers"]["maxItems"] == 1


def test_an_over_limit_tags_list_reports_only_the_limit():
    """[in-dev D1] A field that failed validation must not add the "at least one field" clause."""
    with pytest.raises(ValidationError) as error:
        _update(_tags(N + 1))
    text = str(error.value)
    assert "at most" in text
    assert "At least one field" not in text


def test_an_update_with_no_field_still_says_so():
    with pytest.raises(ValidationError) as error:
        m.UpdateAssetRequestModel()
    assert "At least one field must be provided for update" in str(error.value)
