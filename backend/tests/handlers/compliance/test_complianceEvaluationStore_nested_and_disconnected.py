# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Compliance reads the files the asset owns, from a bucket that is connected.

* A file belongs to the deepest stored location that holds it, and every file route leaves the
  files of an asset nested in the location alone. The evaluation's file listings (the current files
  of file-structure and version-coverage rules, the keys a pipeline rule selects its input from)
  took every key under the location, so a nested asset's files were judged as the outer asset's.
* A registration that is not connected is not listed: the files are reported as not listable (a
  tooling error), as the other file routes answer a disconnected bucket, not judged as an empty or
  partial listing.
"""

import boto3
import pytest
from moto import mock_aws

from common.assetLocations import LocationEntry, NestedLocations
from handlers.compliance import complianceEvaluationStore as store

BUCKET = "vams-test-assets"
LOCATION = "p1/"
NESTED_LOCATION = "p1/inner/"
KEYS = ["p1/a.glb", "p1/sub/b.glb", "p1/inner/c.glb", "p1/inner/deep/d.glb"]
OWN = ["/a.glb", "/sub/b.glb"]


def _nested():
    return NestedLocations(LOCATION, [LocationEntry("db1", "inner", "reg-1", NESTED_LOCATION)], source="index")


@pytest.fixture
def versioned_bucket(monkeypatch):
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        for key in KEYS:
            client.put_object(Bucket=BUCKET, Key=key, Body=b"x")
        monkeypatch.setattr(store, "s3_client", client)
        yield client


@pytest.mark.unit
class TestNestedAssetFilesAreNotTheAssets:
    def test_file_keys_leave_out_a_nested_assets_files(self, versioned_bucket):
        assert store.list_file_keys_under(BUCKET, LOCATION, nested=_nested()) == OWN

    def test_file_keys_without_nested_locations_list_everything(self, versioned_bucket):
        assert len(store.list_file_keys_under(BUCKET, LOCATION)) == 4

    def test_current_files_leave_out_a_nested_assets_files(self, versioned_bucket, monkeypatch):
        monkeypatch.setattr(store, "asset_s3_location", lambda asset: (BUCKET, LOCATION))
        monkeypatch.setattr(store, "nested_locations_of_asset", lambda *args, **kwargs: _nested())
        files = store.get_current_files("db1", "outer", asset={"assetId": "outer"})
        assert [f.relativeKey for f in files] == OWN

    def test_listing_is_refused_when_the_nested_lookup_fails(self, versioned_bucket, monkeypatch):
        monkeypatch.setattr(store, "asset_s3_location", lambda asset: (BUCKET, LOCATION))

        def fail(*args, **kwargs):
            raise RuntimeError("index unreadable")
        monkeypatch.setattr(store, "nested_locations_of_asset", fail)
        assert store.get_current_files("db1", "outer", asset={"assetId": "outer"}) is None

    def test_pipeline_rule_file_keys_leave_out_a_nested_assets_files(self, versioned_bucket, monkeypatch):
        monkeypatch.setattr(store, "resolve_asset_s3_location", lambda database_id, asset_id: (BUCKET, LOCATION))
        monkeypatch.setattr(store, "nested_locations_of_asset", lambda *args, **kwargs: _nested())
        assert store.list_asset_file_keys("db1", "outer") == OWN


class _Buckets:
    def __init__(self, row):
        self.row = row

    def query(self, **kwargs):
        return {"Items": [self.row]}


@pytest.mark.unit
class TestADisconnectedBucketIsNotListed:
    ASSET = {"assetLocation": {"Key": LOCATION}, "bucketId": "reg-1"}

    def test_connected_registration_resolves(self, monkeypatch):
        monkeypatch.setattr(store, "s3_asset_buckets_table", _Buckets({"bucketName": BUCKET}))
        assert store.asset_s3_location(self.ASSET) == (BUCKET, LOCATION)

    def test_disconnected_registration_is_not_resolved(self, monkeypatch):
        monkeypatch.setattr(store, "s3_asset_buckets_table",
                            _Buckets({"bucketName": BUCKET, "retired": True}))
        assert store.asset_s3_location(self.ASSET) is None
