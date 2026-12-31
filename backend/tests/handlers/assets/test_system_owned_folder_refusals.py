# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every user write path refuses a key with a system-owned folder name as a path segment, at any depth.

Upload (initialize, completion and the external completion all go through `upload_path_refusal`), copy and
move destinations, create folder, and the large object copy engine. A registered user path is allowed on
upload, revert and set-primary-file only. The folder lists are injected here; on a deployment they come from
the add-on and custom lanes.
"""

import os
import sys

import pytest

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")

from backend.backend.handlers.assets import assetFiles  # noqa: E402
from backend.backend.handlers.assets import uploadFile  # noqa: E402
from tests.common.fileAttributionFakes import asset_row  # noqa: E402
from backend.tests.handlers.assets.test_largeObjectCopy_engine import (  # noqa: E402,F401 (fixture)
    _job, engine, env, loc)

al = sys.modules['common.assetLocations']
sf = sys.modules['common.systemFolders']
VAMSGeneralErrorResponse = sys.modules['models.common'].VAMSGeneralErrorResponse

NAME = ".example-system"
BUCKET = "asset-bucket"
ASSET = asset_row("db-1", "asset-1", "bucket-1", "asset-1/", BUCKET)


@pytest.fixture(autouse=True)
def _ready(monkeypatch):
    al.clear_nested_locations_cache()
    monkeypatch.setattr(al, "index_ready", lambda name: True)
    monkeypatch.setattr(sf, "SYSTEM_OWNED_FOLDERS", frozenset({NAME}))
    monkeypatch.setattr(sf, "SYSTEM_OWNED_USER_PATHS", frozenset({"/" + NAME + "/schema.json"}))
    yield
    al.clear_nested_locations_cache()


@pytest.mark.parametrize("key", [
    "asset-1/" + NAME + "/tables/t/p.parquet",
    "asset-1/d1/" + NAME + "/x.txt",
    "asset-1/a/b/c/d/" + NAME + "/x.txt",
])
def test_upload_refuses_the_name_at_any_depth(key):
    assert uploadFile.upload_path_refusal(ASSET, BUCKET, "asset-1/", key) == sf.SYSTEM_OWNED_FOLDER_REFUSAL


class _NoNested:
    def holder(self, key):
        return None


def test_upload_allows_only_the_user_schema_path(monkeypatch):
    monkeypatch.setattr(uploadFile, "nested_locations_of_asset", lambda *a, **k: _NoNested())
    assert uploadFile.upload_path_refusal(ASSET, BUCKET, "asset-1/", "asset-1/" + NAME + "/schema.json") is None
    assert uploadFile.upload_path_refusal(
        ASSET, BUCKET, "asset-1/", "asset-1/d/" + NAME + "/schema.json") == sf.SYSTEM_OWNED_FOLDER_REFUSAL
    assert uploadFile.upload_path_refusal(ASSET, BUCKET, "asset-1/", "asset-1/catalog/x.csv") is None


def test_the_normalized_upload_key_of_a_crafted_path_is_refused():
    for path in ["/d/" + NAME + "/x", "/" + NAME + "/x", "asset-1/" + NAME + "/x"]:
        key = uploadFile.normalize_s3_path("asset-1/", path)
        assert uploadFile.upload_path_refusal(ASSET, BUCKET, "asset-1/", key) == sf.SYSTEM_OWNED_FOLDER_REFUSAL


def test_the_copy_engine_refuses_the_destination(env, monkeypatch):
    job = _job()
    job["dest"] = dict(job["dest"], key="a1/" + NAME + "/big.bin")
    with pytest.raises(loc.CopyRefused) as error:
        engine.prepare(job)
    assert sf.SYSTEM_OWNED_FOLDER_REFUSAL in str(error.value)


@pytest.mark.parametrize("key", ["asset-1/" + NAME + "/x", "asset-1/a/" + NAME + "/b/c"])
def test_copy_move_and_create_folder_destinations_are_refused(key):
    with pytest.raises(VAMSGeneralErrorResponse) as error:
        assetFiles.refuse_system_owned_key("asset-1/", key)
    assert sf.SYSTEM_OWNED_FOLDER_REFUSAL in str(error.value)
    # not even the schema path: only an operation on an existing file passes allow_user_paths
    with pytest.raises(VAMSGeneralErrorResponse):
        assetFiles.refuse_system_owned_key("asset-1/", "asset-1/" + NAME + "/schema.json")


def test_revert_and_set_primary_may_touch_the_user_schema_file_only():
    assetFiles.refuse_system_owned_key("asset-1/", "asset-1/" + NAME + "/schema.json", allow_user_paths=True)
    with pytest.raises(VAMSGeneralErrorResponse):
        assetFiles.refuse_system_owned_key("asset-1/", "asset-1/" + NAME + "/tables/t", allow_user_paths=True)


def test_an_unregistered_name_is_an_ordinary_destination():
    assetFiles.refuse_system_owned_key("asset-1/", "asset-1/catalog/tables/t/p.parquet")
    assetFiles.refuse_system_owned_key("asset-1/", "asset-1/data/catalog/schema.json")


def test_create_asset_reserves_the_names_for_ids_and_existing_keys():
    """createAsset is not importable in the unit harness (its handler imports are heavy), so the reservation is
    read from its source: the set used by is_reserved_asset_id and is_reserved_existing_key holds the names."""
    source = open(os.path.join(os.path.dirname(assetFiles.__file__), "createAsset.py"), encoding="utf-8").read()
    start = source.index("RESERVED_EXISTING_KEY_FOLDERS =")
    assert "SYSTEM_OWNED_FOLDERS" in source[start:start + 200]
