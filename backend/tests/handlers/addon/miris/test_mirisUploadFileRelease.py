# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Miris upload's file release: the files a run is about to send to Miris pass the core download
checks (distributable asset, the asset's own keys, the version read exists, the extension and
content-type blocklist), one refused file refuses the run, and a released run writes one
file-download audit record per file. Nothing is recorded for a refused run."""

import importlib.util
import json
import os
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from backend.backend.handlers.addon.miris import uploadFileRelease
from models.common import VAMSGeneralErrorResponse

pytestmark = pytest.mark.unit

DATABASE_ID = "db-1"
ASSET_ID = "asset-1"
BUCKET = "vams-asset-bucket"
ROOT = f"{ASSET_ID}/"
USER = "alice@example.com"

_REPO_BACKEND = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "backend")
_S3_SOURCE = os.path.join(_REPO_BACKEND, "common", "s3.py")
_CONSTANTS_SOURCE = os.path.join(_REPO_BACKEND, "common", "constants.py")


def _real_blocklist_helper():
    """validateUnallowedFileExtensionAndContentType from the real source with the real merged lists.

    tests/conftest.py replaces `common.s3` with a stand-in that allows every file and
    `common.constants` with a MagicMock, so the helper is executed from its own source segment, as
    tests/handlers/assets/test_assetExportService_blocklist.py loads it."""
    spec = importlib.util.spec_from_file_location("constants_for_miris_release", _CONSTANTS_SOURCE)
    constants = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(constants)
    with open(_S3_SOURCE, encoding="utf-8") as f:
        source = f.read()
    start = source.index("def validateUnallowedFileExtensionAndContentType(")
    end = source.index("\ndef validateS3AssetExtensionsAndContentType(", start)
    namespace = {
        "os": os,
        "logger": MagicMock(),
        "UNALLOWED_MIME_LIST": constants.UNALLOWED_MIME_LIST,
        "UNALLOWED_FILE_EXTENSION_LIST": constants.UNALLOWED_FILE_EXTENSION_LIST,
    }
    exec(compile(source[start:end], _S3_SOURCE, "exec"), namespace)
    return namespace["validateUnallowedFileExtensionAndContentType"]


REAL_IS_ALLOWED = _real_blocklist_helper()


class FakeS3:
    """head_object over {(key, version): ContentType}; a str value is raised as that ClientError code."""

    def __init__(self, objects):
        self.objects = objects
        self.heads = []

    def head_object(self, Bucket, Key, VersionId=None):
        self.heads.append((Bucket, Key, VersionId))
        outcome = self.objects.get((Key, VersionId))
        if outcome is None:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        if outcome.startswith("error:"):
            raise ClientError({"Error": {"Code": outcome[len("error:"):]}}, "HeadObject")
        return {"ContentType": outcome}


def _asset(distributable=True, root_key=ROOT):
    return {"databaseId": DATABASE_ID, "assetId": ASSET_ID, "bucketId": "bucket-1",
            "isDistributable": distributable, "assetLocation": {"Key": root_key}}


def _event(files, bucket=BUCKET, cross_call=True, raw=None):
    body = raw if raw is not None else json.dumps(
        {"databaseId": DATABASE_ID, "assetId": ASSET_ID, "bucket": bucket, "files": files})
    event = {"body": body}
    if cross_call:
        event["lambdaCrossCall"] = {"userName": USER}
    return event


TREE = [{"key": f"{ROOT}scene.usda", "versionId": "v-scene"},
        {"key": f"{ROOT}tex/albedo.png", "versionId": "v-tex"}]
CLEAN_OBJECTS = {(f"{ROOT}scene.usda", "v-scene"): "model/vnd.usda",
                 (f"{ROOT}tex/albedo.png", "v-tex"): "image/png"}


def _run(event, objects=None, asset=None, bucket_name=BUCKET, quarantine=None):
    s3 = FakeS3(CLEAN_OBJECTS if objects is None else objects)
    audit = MagicMock()
    with patch.object(uploadFileRelease, "s3", s3), \
            patch.object(uploadFileRelease, "get_asset_record",
                         return_value=_asset() if asset is None else asset), \
            patch.object(uploadFileRelease, "asset_bucket_name", return_value=bucket_name), \
            patch.object(uploadFileRelease, "nested_locations_of_asset", return_value=None), \
            patch.object(uploadFileRelease, "check_quarantine_block", quarantine or MagicMock()), \
            patch.object(uploadFileRelease, "validateUnallowedFileExtensionAndContentType", REAL_IS_ALLOWED), \
            patch.object(uploadFileRelease, "log_file_download_bulk", audit):
        answer = uploadFileRelease.lambda_handler(event, None)
    return answer, s3, audit


def test_a_clean_tree_is_released_and_each_file_is_recorded_as_a_download():
    answer, s3, audit = _run(_event(TREE))

    assert answer == {"released": True, "fileCount": 2}
    # Each file is headed at the version the run read.
    assert sorted(s3.heads) == [(BUCKET, f"{ROOT}scene.usda", "v-scene"),
                                (BUCKET, f"{ROOT}tex/albedo.png", "v-tex")]
    audit.assert_called_once()
    event, database_id, asset_id, entries, custom = audit.call_args.args
    assert (database_id, asset_id) == (DATABASE_ID, ASSET_ID)
    assert event["lambdaCrossCall"]["userName"] == USER
    # The core bulk download's record: the file's path in the asset and the version served.
    assert sorted(entries, key=lambda e: e["filePath"]) == [
        {"filePath": "/scene.usda", "versionId": "v-scene"},
        {"filePath": "/tex/albedo.png", "versionId": "v-tex"},
    ]
    assert custom == {"downloadType": "mirisUpload"}


def test_a_referenced_file_with_a_blocked_content_type_refuses_the_whole_run():
    objects = {**CLEAN_OBJECTS, (f"{ROOT}tex/albedo.png", "v-tex"): "application/x-msdownload"}

    answer, _, audit = _run(_event(TREE), objects)

    assert answer["released"] is False
    assert answer["refusedCount"] == 1
    assert answer["refused"] == [{"key": f"{ROOT}tex/albedo.png",
                                  "reason": "Unallowed file extension or content type in asset file"}]
    audit.assert_not_called()


def test_a_root_with_a_blocked_content_type_is_refused():
    files = [{"key": f"{ROOT}single.usda", "versionId": "v1"}]

    answer, _, audit = _run(_event(files), {(f"{ROOT}single.usda", "v1"): "application/x-sh"})

    assert answer["released"] is False and answer["refused"][0]["key"] == f"{ROOT}single.usda"
    audit.assert_not_called()


def test_a_referenced_file_with_a_blocked_extension_is_refused_whatever_its_content_type():
    files = TREE + [{"key": f"{ROOT}tex/loader.bat", "versionId": "v-bat"}]
    objects = {**CLEAN_OBJECTS, (f"{ROOT}tex/loader.bat", "v-bat"): "image/png"}

    answer, _, audit = _run(_event(files), objects)

    assert answer["released"] is False
    assert [item["key"] for item in answer["refused"]] == [f"{ROOT}tex/loader.bat"]
    audit.assert_not_called()


def test_a_file_without_a_version_is_headed_at_its_current_version():
    files = [{"key": f"{ROOT}scene.usda", "versionId": ""}]

    answer, s3, audit = _run(_event(files), {(f"{ROOT}scene.usda", None): "model/vnd.usda"})

    assert answer["released"] is True
    assert s3.heads == [(BUCKET, f"{ROOT}scene.usda", None)]
    assert audit.call_args.args[3] == [{"filePath": "/scene.usda", "versionId": None}]


def test_a_non_distributable_asset_is_refused_before_any_file_is_read():
    answer, s3, audit = _run(_event(TREE), asset=_asset(distributable=False))

    assert answer["released"] is False and answer["message"] == "Asset not distributable"
    assert answer["refusedCount"] == 2
    assert s3.heads == []
    audit.assert_not_called()


def test_a_quarantined_asset_is_refused_before_any_file_is_read():
    quarantine = MagicMock(side_effect=VAMSGeneralErrorResponse("Asset is quarantined"))

    answer, s3, audit = _run(_event(TREE), quarantine=quarantine)

    quarantine.assert_called_once_with(DATABASE_ID, ASSET_ID)
    assert answer["released"] is False and s3.heads == []
    audit.assert_not_called()


def test_a_key_outside_the_asset_location_is_refused():
    files = TREE + [{"key": "other-asset/secret.png", "versionId": "v-other"}]
    objects = {**CLEAN_OBJECTS, ("other-asset/secret.png", "v-other"): "image/png",
               (f"{ROOT}other-asset/secret.png", "v-other"): "image/png"}

    answer, _, audit = _run(_event(files), objects)

    assert answer["released"] is False
    assert [item["key"] for item in answer["refused"]] == ["other-asset/secret.png"]
    audit.assert_not_called()


def test_files_in_another_bucket_are_refused():
    answer, s3, audit = _run(_event(TREE, bucket="another-bucket"))

    assert answer["released"] is False and s3.heads == []
    audit.assert_not_called()


def test_a_missing_version_or_a_failed_head_refuses_the_run():
    objects = {(f"{ROOT}scene.usda", "v-scene"): "model/vnd.usda",
               (f"{ROOT}tex/albedo.png", "v-tex"): "error:InternalError"}

    answer, _, audit = _run(_event(TREE), objects)

    assert answer["released"] is False
    assert answer["refused"] == [{"key": f"{ROOT}tex/albedo.png", "reason": "Error checking file in S3"}]
    audit.assert_not_called()


def test_an_event_that_is_not_a_cross_call_is_refused():
    answer, s3, audit = _run(_event(TREE, cross_call=False))

    assert answer["released"] is False and s3.heads == []
    audit.assert_not_called()


@pytest.mark.parametrize("raw", ["not json", json.dumps({"databaseId": DATABASE_ID}),
                                 json.dumps({"databaseId": DATABASE_ID, "assetId": ASSET_ID,
                                             "bucket": BUCKET, "files": []})],
                         ids=["not-json", "missing-fields", "no-files"])
def test_a_request_that_does_not_parse_is_refused(raw):
    answer, s3, audit = _run(_event(TREE, raw=raw))

    assert answer["released"] is False and s3.heads == []
    audit.assert_not_called()
