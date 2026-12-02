# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The newest-preview lookup lists a file's own previews when its key has an empty segment (#2239).

``{location}//x.glb`` is its own file at ``//x.glb`` (#1977), with the preview
``{location}//x.glb.previewFile.gif``. ``find_newest_preview_file_for_base`` built its listing prefix from
``os.path.dirname`` of the key, which drops the ``/`` run before the file name, so it listed
``{location}/x.glb.previewFile.*``, the other file's previews, and the own-preview check then discarded them.
File info and a file whose previews open the next listing page therefore had no preview. The keys below are
the ones real writers store: an upload's ``{location}x.glb`` beside a direct write's ``{location}/x.glb``,
and empty segments further down.
"""

import os

import boto3
import pytest
from moto import mock_aws

# Set env vars required by assetFiles at import time
os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "test-asset-file-versions-table")

from backend.backend.handlers.assets import assetFiles  # noqa: F401,E402

BUCKET = "vams-test-assets"
BASE_KEY = "db1/a1/"
CLAIMS = {"tokens": ["alice"]}

# Each file with its own preview, beside the file of the same name with one '/' fewer
FILES = {
    "x.glb": "x.glb.previewFile.png",
    "/x.glb": "/x.glb.previewFile.gif",
    "//x.glb": "//x.glb.previewFile.jpg",
    "a/x.glb": "a/x.glb.previewFile.png",
    "a//x.glb": "a//x.glb.previewFile.gif",
    "a//b/x.glb": "a//b/x.glb.previewFile.png",
    "a/b/x.glb": "a/b/x.glb.previewFile.jpg",
}
# Files whose same-named neighbour with one '/' fewer has a preview and they have none
NO_PREVIEW = {"/y.glb": "y.glb.previewFile.png", "a//y.glb": "a/y.glb.previewFile.png"}


@pytest.fixture
def af(monkeypatch):
    from backend.backend.handlers.assets import assetFiles as module

    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        for name, preview in list(FILES.items()) + list(NO_PREVIEW.items()):
            client.put_object(Bucket=BUCKET, Key=BASE_KEY + name, Body=name.encode())
            client.put_object(Bucket=BUCKET, Key=BASE_KEY + preview, Body=preview.encode())
        monkeypatch.setattr(module, "s3_client", client)
        yield module


def _file_info(af, monkeypatch, path):
    monkeypatch.setattr(af, "get_asset_with_permissions",
                        lambda databaseId, assetId, op, claims, include_archived=False: {"assetId": assetId})
    monkeypatch.setattr(af, "get_asset_s3_location", lambda asset: (BUCKET, BASE_KEY))
    return af.get_file_info("db1", "a1", path, False, CLAIMS)


@pytest.mark.unit
class TestTheLookupListsTheFilesOwnKey:
    @pytest.mark.parametrize("name", list(FILES))
    def test_each_file_gets_its_own_preview(self, af, name):
        assert af.find_newest_preview_file_for_base(BUCKET, BASE_KEY + name) == BASE_KEY + FILES[name]

    @pytest.mark.parametrize("name", list(NO_PREVIEW))
    def test_the_neighbours_preview_is_not_the_files(self, af, name):
        assert af.find_newest_preview_file_for_base(BUCKET, BASE_KEY + name) is None

    def test_the_listing_prefix_is_the_files_own_key(self, af, monkeypatch):
        prefixes = []
        paginator = af.s3_client.get_paginator("list_objects_v2")

        class Recording:
            def paginate(self, Bucket, Prefix):  # noqa: N803 - boto3 kwarg names
                prefixes.append(Prefix)
                return paginator.paginate(Bucket=Bucket, Prefix=Prefix)

        monkeypatch.setattr(af.s3_client, "get_paginator", lambda name: Recording())
        af.find_newest_preview_file_for_base(BUCKET, BASE_KEY + "/x.glb")
        af.find_newest_preview_file_for_base(BUCKET, BASE_KEY + "a//x.glb")
        assert prefixes == [BASE_KEY + "/x.glb.previewFile.", BASE_KEY + "a//x.glb.previewFile."]

    def test_a_file_at_the_bucket_root(self, af):
        af.s3_client.put_object(Bucket=BUCKET, Key="r.glb", Body=b"r")
        af.s3_client.put_object(Bucket=BUCKET, Key="r.glb.previewFile.png", Body=b"p")
        assert af.find_newest_preview_file_for_base(BUCKET, "r.glb") == "r.glb.previewFile.png"



@pytest.mark.unit
class TestFileInfoNamesTheFilesOwnPreview:
    @pytest.mark.parametrize("name", list(FILES))
    def test_file_info_returns_the_files_own_preview(self, af, monkeypatch, name):
        response = _file_info(af, monkeypatch, "/" + name)
        assert response.key == BASE_KEY + name
        assert response.previewFile == "/" + FILES[name]

    @pytest.mark.parametrize("name", list(NO_PREVIEW))
    def test_file_info_returns_no_preview_for_a_file_without_one(self, af, monkeypatch, name):
        assert _file_info(af, monkeypatch, "/" + name).previewFile == ""


@pytest.mark.unit
class TestThePreviewOnTheNextListingPage:
    """``//x.glb.previewFile.jpg`` sorts right after ``//x.glb``, so with one file per page it opens the next
    page and the listing looks it up for ``//x.glb`` on its own."""

    def _walk(self, af, page_size):
        from backend.backend.models.assetsV3 import ListAssetFilesRequestModel

        items, token = [], None
        while True:
            request = ListAssetFilesRequestModel(pageSize=page_size, startingToken=token)
            response = af.list_asset_files_current("db1", "a1", {"assetId": "a1"}, BUCKET, BASE_KEY, request)
            items.extend(response.items)
            token = response.NextToken
            if not token:
                return {item.relativePath: item.previewFile for item in items if not item.isFolder}

    @pytest.mark.parametrize("page_size", [1, 2, 3, 50])
    def test_every_file_carries_its_own_preview_for_any_page_size(self, af, page_size):
        listed = self._walk(af, page_size)
        for name, preview in FILES.items():
            assert listed["/" + name] == "/" + preview, name
        for name in NO_PREVIEW:
            assert listed["/" + name] == "", name
