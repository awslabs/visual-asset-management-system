# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Physna metadata-stream sync and the S3 existence check read the file whose path the record names.

A file's metadata records are keyed by the path ``relative_path_in`` gives its key. In the folder ``a1/`` the key
``a1//x.glb`` has the path ``//x.glb``; ``a1/x.glb`` is another file at ``/x.glb`` (#1977). The metadata-stream
sync and ``_s3_object_still_exists`` resolved the path with a rule that drops every leading ``/``, so a metadata
change on ``//x.glb`` that routes to an upload uploaded the bytes of ``a1/x.glb``, or failed when ``a1/x.glb`` did
not exist, and the existence check answered for ``a1/x.glb`` (#2128).

The path is resolved with ``object_key_for_path``, the inverse of ``relative_path_in``, which drops exactly one
leading ``/``: the key the S3 notification path already uploads from.
"""

from unittest.mock import patch

import pytest

from backend.backend.common.assetLocations import relative_path_in
from backend.backend.handlers.addon.physna import physnaFileSync

BUCKET = {"bucketName": "bucket-1", "baseAssetsPrefix": ""}

FOLDER = "a1/"
EXISTING_FOLDER = "projects/building-a/"
SINGLE_FILE = "projects/model.glb"

# (location, path, the key the path names). The path is the one relative_path_in gives the key.
CASES = [
    (FOLDER, "//x.glb", "a1//x.glb"),
    (FOLDER, "///x.glb", "a1///x.glb"),
    (FOLDER, "//a//b.glb", "a1//a//b.glb"),
    (EXISTING_FOLDER, "//x.glb", "projects/building-a//x.glb"),
    (SINGLE_FILE, "//x.glb", "projects/model.glb//x.glb"),
]
ORDINARY = [
    (FOLDER, "/x.glb", "a1/x.glb"),
    (FOLDER, "/sub/m.glb", "a1/sub/m.glb"),
    (FOLDER, "/a//b.glb", "a1/a//b.glb"),
    (EXISTING_FOLDER, "/x.glb", "projects/building-a/x.glb"),
    (SINGLE_FILE, "/model.glb", "projects/model.glb"),
    (SINGLE_FILE, "/model.glb/model.glb", "projects/model.glb/model.glb"),
    (SINGLE_FILE, "/x.glb", "projects/model.glb/x.glb"),
]


def _asset(location):
    return {"assetName": "My Asset", "bucketId": "b-1", "assetLocation": {"Key": location}}


def _metadata_record(path, event_name="MODIFY"):
    composite = {"databaseId:assetId:filePath": {"S": f"db-1:asset-1:{path}"}}
    return {
        "eventSource": "aws:dynamodb",
        "eventName": event_name,
        "dynamodb": {"Keys": dict(composite, metadataKey={"S": "k"}), "NewImage": composite},
    }


def _uploaded_key(monkeypatch, location, path, route):
    """Run the metadata-stream sync of `path` down `route`; return the S3 key handed to the upload.

    `route` is how Physna answers: ``absent`` (no copy at the Physna path), ``untagged`` (a copy with no file
    version tag) or ``patch-not-found`` (the metadata update answers not found)."""
    m = physnaFileSync
    monkeypatch.setattr(m, "get_asset_details", lambda db, aid: _asset(location))
    monkeypatch.setattr(m, "get_bucket_details", lambda bid: BUCKET)
    monkeypatch.setattr(m, "lookup_physna_asset_id", lambda c, t, p: None if route == "absent" else "uuid-1")
    tag = {} if route == "untagged" else {m.VAMS_RESERVED_FILE_VERSION_KEY: "v-1"}
    monkeypatch.setattr(m, "get_physna_asset", lambda c, t, u: {"id": "uuid-1", "metadata": tag})
    monkeypatch.setattr(m, "_build_metadata_payload", lambda *a, **k: {})
    with patch.object(m, "PhysnaClient"), \
            patch.object(m, "_update_physna_metadata", return_value=False), \
            patch.object(m, "_record_file_sync"), \
            patch.object(m, "_upload_file_to_physna", return_value=True) as upload:
        assert m._handle_file_metadata_stream(_metadata_record(path)) is True
    assert upload.call_count == 1, "the metadata change must route to an upload"
    database_id, asset_id, relative, bucket_name, s3_key = upload.call_args.args
    assert (database_id, asset_id, relative, bucket_name) == ("db-1", "asset-1", path, "bucket-1")
    return s3_key


@pytest.mark.unit
class TestMetadataStreamUploadsTheFileWhosePathChanged:
    @pytest.mark.parametrize("route", ["absent", "untagged", "patch-not-found"])
    @pytest.mark.parametrize("location, path, key", CASES)
    def test_the_upload_reads_the_key_of_the_path(self, monkeypatch, location, path, key, route):
        assert relative_path_in(location, key) == path
        assert _uploaded_key(monkeypatch, location, path, route) == key, "the upload read another file's key"

    @pytest.mark.parametrize("location, path, key", ORDINARY)
    def test_an_ordinary_path_uploads_the_same_key_as_before(self, monkeypatch, location, path, key):
        assert relative_path_in(location, key) == path
        assert _uploaded_key(monkeypatch, location, path, "absent") == key


@pytest.mark.unit
class TestS3ObjectStillExistsReadsTheKeyOfThePath:
    def _exists(self, monkeypatch, location, path, objects):
        """`_s3_object_still_exists` for `path` with `objects` present; return (answer, keys read)."""
        m = physnaFileSync
        read = []
        monkeypatch.setattr(m, "get_asset_details", lambda db, aid: _asset(location))
        monkeypatch.setattr(m, "get_bucket_details", lambda bid: BUCKET)

        def head(bucket_name, key):
            read.append(key)
            return {"response": {"VersionId": "v1"}, "key": key} if key in objects else None

        monkeypatch.setattr(m, "_head_object_with_encoding_fallback", head)
        return m._s3_object_still_exists("db-1", "asset-1", path), read

    @pytest.mark.parametrize("location, path, key", CASES)
    def test_absent_while_the_other_file_is_present(self, monkeypatch, location, path, key):
        other = (location if location.endswith("/") else location + "/") + path.lstrip("/")
        answer, read = self._exists(monkeypatch, location, path, {other})

        assert read == [key]
        assert answer is False, "the check answered for another file"

    @pytest.mark.parametrize("location, path, key", CASES)
    def test_present_without_the_other_file(self, monkeypatch, location, path, key):
        answer, read = self._exists(monkeypatch, location, path, {key})

        assert read == [key]
        assert answer is True

    @pytest.mark.parametrize("location, path, key", ORDINARY)
    def test_an_ordinary_path_checks_the_same_key_as_before(self, monkeypatch, location, path, key):
        answer, read = self._exists(monkeypatch, location, path, {key})

        assert read == [key]
        assert answer is True
