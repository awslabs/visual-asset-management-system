# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Garnet file entity of a file whose key has an empty segment is built from that file's own key.

A file's metadata records and its Garnet entity are keyed by the path ``relative_path_in`` gives its key. In the
folder ``a1/`` the key ``a1//x.glb`` has the path ``//x.glb``; ``a1/x.glb`` is another file at ``/x.glb`` (#1977).
The metadata-stream re-send and the entity's ``s3Key`` resolved the path with a rule that drops every leading
``/``, so the entity of ``//x.glb`` carried the size, version and archive state of ``a1/x.glb`` and named it as
its ``s3Key``, or carried no file data when ``a1/x.glb`` did not exist (#2128).

The path is resolved with ``object_key_for_path``, the inverse of ``relative_path_in``, which drops exactly one
leading ``/``.
"""

from unittest.mock import patch

import pytest

from backend.backend.common.assetLocations import relative_path_in
from backend.backend.handlers.addon.garnetFramework import garnetDataIndexFile

BUCKET = {"bucketId": "b1", "bucketName": "bucket", "baseAssetsPrefix": ""}

# Locations: the asset's own folder, a folder the asset was created on, and a single file it was created on.
FOLDER = "a1/"
EXISTING_FOLDER = "projects/building-a/"
SINGLE_FILE = "projects/model.glb"


def _asset(location):
    return {"assetId": "a1", "assetName": "Part", "bucketId": "b1", "assetLocation": {"Key": location}}


def _info(key):
    """The S3 file information of `key`: a size and a version that name the key, so the entity shows which file it
    was read from."""
    return {"size": len(key), "lastModified": "2026-11-29T00:00:00+00:00", "contentType": "model/gltf-binary",
            "etag": f"etag-{key}", "versionId": f"version-{key}"}


def _metadata_record(path, event_name="MODIFY"):
    composite = {"databaseId:assetId:filePath": {"S": f"db1:a1:{path}"}}
    if event_name == "REMOVE":
        return {"eventName": event_name, "dynamodb": {"Keys": dict(composite, metadataKey={"S": "material"})}}
    return {"eventName": event_name, "dynamodb": {"NewImage": composite}}


def _send_for(location, path, objects, event_name="MODIFY"):
    """Run the metadata-stream re-send of `path`; return (entity sent, keys read from S3).

    `objects` maps each key present in the bucket to whether it is archived."""
    m = garnetDataIndexFile
    read = []

    def file_info(bucket_name, s3_key):
        read.append(s3_key)
        if s3_key not in objects:
            return None, False
        return _info(s3_key), objects[s3_key]

    with patch.object(m, "get_s3_file_info", side_effect=file_info), \
            patch.object(m, "get_asset_details", return_value=_asset(location)), \
            patch.object(m, "get_bucket_details", return_value=BUCKET), \
            patch.object(m, "get_file_metadata", return_value=({}, {})), \
            patch.object(m, "send_to_garnet_ingestion_queue", return_value=True) as send, \
            patch.object(m, "_record_sync"):
        assert m.handle_file_metadata_stream(_metadata_record(path, event_name)) is True
    assert send.call_count == 1, "the metadata change must re-send the file's entity"
    return send.call_args.args[0], read


# (location, path, the key the path names). The path is the one relative_path_in gives the key.
CASES = [
    (FOLDER, "//x.glb", "a1//x.glb"),
    (FOLDER, "///x.glb", "a1///x.glb"),
    (FOLDER, "//a//b.glb", "a1//a//b.glb"),
    (EXISTING_FOLDER, "//x.glb", "projects/building-a//x.glb"),
    (SINGLE_FILE, "//x.glb", "projects/model.glb//x.glb"),
]
# Paths with no empty segment right after the location, which name the same key as before.
ORDINARY = [
    (FOLDER, "/x.glb", "a1/x.glb"),
    (FOLDER, "/sub/m.glb", "a1/sub/m.glb"),
    (FOLDER, "/a//b.glb", "a1/a//b.glb"),
    (EXISTING_FOLDER, "/x.glb", "projects/building-a/x.glb"),
    (SINGLE_FILE, "/model.glb", "projects/model.glb"),
    (SINGLE_FILE, "/model.glb/model.glb", "projects/model.glb/model.glb"),
    (SINGLE_FILE, "/x.glb", "projects/model.glb/x.glb"),
]


def _other_file(location, key):
    """The key the path of `key` named before the fix: every leading '/' of the path dropped."""
    path = relative_path_in(location, key)
    return location + path.lstrip("/") if location.endswith("/") else location + "/" + path.lstrip("/")


@pytest.mark.unit
class TestMetadataStreamReadsTheKeyOfItsPath:
    @pytest.mark.parametrize("location, path, key", CASES)
    @pytest.mark.parametrize("event_name", ["MODIFY", "REMOVE"])
    def test_the_entity_is_built_from_the_file_whose_path_changed(self, location, path, key, event_name):
        assert relative_path_in(location, key) == path
        other = _other_file(location, key)
        # The other file is present, live, and the empty-segment file is archived, so every field tells them apart.
        entity, read = _send_for(location, path, {key: True, other: False}, event_name)

        assert read == [key], "the S3 read named another file's key"
        assert entity["filePath"]["value"] == path
        assert entity["s3Key"]["value"] == key
        assert entity["fileSize"]["value"] == len(key)
        assert entity["s3VersionId"]["value"] == f"version-{key}"
        assert entity["isArchived"]["value"] is True

    @pytest.mark.parametrize("location, path, key", CASES)
    def test_without_the_other_file_the_entity_still_carries_its_own_file_data(self, location, path, key):
        entity, read = _send_for(location, path, {key: False})

        assert read == [key]
        assert entity["s3Key"]["value"] == key
        assert entity["fileSize"]["value"] == len(key)
        assert entity["isArchived"]["value"] is False

    @pytest.mark.parametrize("location, path, key", ORDINARY)
    def test_an_ordinary_path_reads_the_same_key_as_before(self, location, path, key):
        # The empty-segment neighbour is present too, so a read of the wrong key shows.
        neighbour = (location if location.endswith("/") else location + "/") + "/" + path.lstrip("/")
        entity, read = _send_for(location, path, {key: False, neighbour: True})

        assert read == [key]
        assert entity["s3Key"]["value"] == key
        assert entity["fileSize"]["value"] == len(key)
        assert entity["isArchived"]["value"] is False


@pytest.mark.unit
class TestEntityNamesTheKeyOfItsPath:
    """The S3 notification path builds the entity from the path the attribution gives the key; its ``s3Key`` must
    name that key again."""

    @pytest.mark.parametrize("location, path, key", CASES + ORDINARY)
    def test_the_s3_key_round_trips_the_path(self, location, path, key):
        assert relative_path_in(location, key) == path
        entity = garnetDataIndexFile.convert_file_to_ngsi_ld(
            "db1", "a1", path, _asset(location), BUCKET, {}, {}, _info(key), False)

        assert entity["s3Key"]["value"] == key
