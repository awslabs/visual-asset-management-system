# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""An asset-version revert stamps its own change source on each version it writes (#1888, in-dev D24).

The revert copies each file's recorded version forward as a new current version. It copied the object
metadata unchanged, so a revert to a version the v2.6 to v2.7 upgrade relocated (a ``fileRelocate`` copy)
wrote a new version still marked ``fileRelocate``: the trigger dispatcher, the vector indexer and compliance
treat such a version as one the file already held, and bucket sync wrote it no history row. The copy now
carries ``assetVersionRevert``, the acting user and the source version, and keeps the rest of the source
version's metadata (the asset context keys); no source provenance is carried forward.
"""

import os

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "test-asset-table")
os.environ.setdefault("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "test-asset-file-versions-table")

from backend.backend.handlers.assets import assetVersions  # noqa: F401,E402

BUCKET = "asset-bucket"
KEY = "proj/a.glb/a.glb"


@pytest.fixture
def s3(monkeypatch):
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        monkeypatch.setattr(assetVersions, "s3_client", client)
        monkeypatch.setattr(assetVersions, "s3_resource", boto3.resource("s3", region_name="us-east-1"))
        yield client


def _put(client, metadata, body=b"v"):
    return client.put_object(Bucket=BUCKET, Key=KEY, Body=body, Metadata=metadata,
                             ContentType="model/gltf-binary")["VersionId"]


RELOCATED = {
    "assetid": "x1", "databaseid": "db1", "vams-changesource": "fileRelocate", "vams-changeuserid": "SYSTEM_USER",
    "vams-changedatabaseidfrom": "db1", "vams-changeassetidfrom": "x1", "vams-changeassetfilepathfrom": "/a.glb",
    "vams-changeassetfileversionfrom": "src-1",
}


@pytest.mark.unit
class TestAssetVersionRevertChangeSource:
    def test_a_revert_to_a_relocated_version_is_a_new_version_of_the_revert(self, s3):
        relocated = _put(s3, RELOCATED, body=b"v1")
        _put(s3, {"assetid": "x1", "databaseid": "db1", "vams-changesource": "upload"}, body=b"v2")

        new_version = assetVersions.copy_s3_object_version(BUCKET, KEY, relocated, BUCKET, KEY,
                                                           change_user_id="alice")

        head = s3.head_object(Bucket=BUCKET, Key=KEY)
        assert head["VersionId"] == new_version
        metadata = head["Metadata"]
        assert metadata["vams-changesource"] == "assetVersionRevert"
        assert metadata["vams-changeuserid"] == "alice"
        assert metadata["vams-changeassetfileversionfrom"] == relocated
        # The relocation's other provenance is not carried forward; the asset context keys are
        for key in ("vams-changedatabaseidfrom", "vams-changeassetidfrom", "vams-changeassetfilepathfrom"):
            assert key not in metadata
        assert metadata["assetid"] == "x1" and metadata["databaseid"] == "db1"
        assert head["ContentType"] == "model/gltf-binary"
        assert s3.get_object(Bucket=BUCKET, Key=KEY)["Body"].read() == b"v1"

    def test_a_revert_to_any_version_records_the_revert_not_the_source_provenance(self, s3):
        uploaded = _put(s3, {"assetid": "x1", "vams-changesource": "upload", "vams-changeuserid": "bob"})
        _put(s3, {"assetid": "x1", "vams-changesource": "upload", "vams-changeuserid": "bob"}, body=b"v2")

        assetVersions.copy_s3_object_version(BUCKET, KEY, uploaded, BUCKET, KEY, change_user_id="alice")

        metadata = s3.head_object(Bucket=BUCKET, Key=KEY)["Metadata"]
        assert metadata["vams-changesource"] == "assetVersionRevert"
        assert metadata["vams-changeuserid"] == "alice"

    def test_the_revert_value_is_a_known_change_source_that_still_fires_triggers(self):
        from common.s3MetadataKeys import (
            VAMS_CHANGE_SOURCE_RELOCATION_VALUES, VAMS_CHANGE_SOURCE_RESTORE_VALUES, VAMS_CHANGE_SOURCE_VALUES,
        )
        from common.workflows.triggerMatching import chaining_allows_trigger

        assert "assetVersionRevert" in VAMS_CHANGE_SOURCE_VALUES
        assert "assetVersionRevert" not in VAMS_CHANGE_SOURCE_RESTORE_VALUES | VAMS_CHANGE_SOURCE_RELOCATION_VALUES
        assert chaining_allows_trigger("wf-1", "assetVersionRevert", "", False) is True
