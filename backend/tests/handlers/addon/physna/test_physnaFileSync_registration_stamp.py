# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Physna file sync checks a file's owner against the registration that forwarded it (#2395).

`sqsBucketSync` stamps each file-indexer message with the bucketId of the registration it came from
(`ASSET_BUCKET_ID`). The other consumers of that stream carry the stamp onto each S3 record and pass it
to `attribute_object`, which refuses an owner in another registration of the same bucket, so a bucket
registered twice (two prefixes) is not synced from both copies of one event. A row that duplicates the
stamped registration (`duplicateOfBucketId`) is the same registration, so Physna's
`get_bucket_details` keeps that field.
"""

import json
import sys

import pytest

from backend.backend.handlers.addon.physna import physnaCommon, physnaFileSync
from tests.common.fileAttributionFakes import (
    AttributionAssetTable,
    AttributionBucketsTable,
    asset_row,
    registration,
)

fa = sys.modules["common.fileAttribution"]
al = sys.modules["common.assetLocations"]

BUCKET = "asset-bucket"
# One bucket registered twice (the root and `b/`), plus a row an earlier release wrote for the root.
REGISTRATIONS = [
    registration("reg-a", BUCKET, "/"),
    registration("reg-b", BUCKET, "b/"),
    {**registration("reg-dup", BUCKET, "/"), "duplicateOfBucketId": "reg-a"},
]
ROW = asset_row("db1", "a1", "reg-a", "a1/", BUCKET)
KEY = "a1/model.glb"


@pytest.fixture(autouse=True)
def wire(monkeypatch):
    fa.clear_registration_cache()
    al.clear_location_cache()
    monkeypatch.setattr(fa, "index_ready", lambda name: True)
    monkeypatch.setattr(physnaCommon, "asset_storage_table", AttributionAssetTable([ROW]))
    monkeypatch.setattr(physnaCommon, "s3_asset_buckets_table", AttributionBucketsTable(REGISTRATIONS))
    monkeypatch.setattr(physnaFileSync, "_head_object_with_encoding_fallback",
                        lambda bucket, key: {"response": {"Metadata": {}}, "key": key})
    yield
    fa.clear_registration_cache()
    al.clear_location_cache()


def _record(stamp=None, event_name="ObjectCreated:Put"):
    record = {"eventName": event_name, "s3": {"bucket": {"name": BUCKET}, "object": {"key": KEY}}}
    if stamp is not None:
        record["ASSET_BUCKET_ID"] = stamp
    return record


@pytest.mark.unit
class TestResolversCheckTheStampedRegistration:
    def test_an_owner_in_another_registration_is_not_synced(self):
        assert physnaFileSync._resolve_asset_from_s3_event(BUCKET, KEY, _record("reg-b")) is None

    def test_a_removed_object_is_not_attributed_to_an_owner_in_another_registration(self):
        record = _record("reg-b", event_name="ObjectRemoved:Delete")
        assert physnaFileSync._resolve_asset_from_s3_key_without_metadata(BUCKET, KEY, record) is None

    @pytest.mark.parametrize("stamp", ["reg-a", "reg-dup", None])
    def test_the_owner_is_synced_from_its_own_registration_a_duplicate_of_it_or_no_stamp(self, stamp):
        resolved = physnaFileSync._resolve_asset_from_s3_event(BUCKET, KEY, _record(stamp))
        assert resolved and (resolved["databaseId"], resolved["assetId"]) == ("db1", "a1")


@pytest.mark.unit
class TestBucketDetailsKeepTheDuplicateField:
    def test_a_duplicate_row_names_the_row_it_duplicates(self):
        assert physnaCommon.get_bucket_details("reg-dup")["duplicateOfBucketId"] == "reg-a"

    def test_a_primary_row_has_no_duplicate_field(self):
        assert "duplicateOfBucketId" not in physnaCommon.get_bucket_details("reg-a")


def _sqs(message):
    return {"eventSource": "aws:sqs",
            "body": json.dumps({"Type": "Notification", "Message": json.dumps(message)})}


def _s3_record():
    return {"eventSource": "aws:s3", "eventName": "ObjectCreated:Put",
            "s3": {"bucket": {"name": BUCKET}, "object": {"key": KEY}}}


@pytest.mark.unit
class TestBatchWalkCarriesTheStamp:
    @pytest.fixture
    def handled(self, monkeypatch):
        seen = []
        monkeypatch.setattr(physnaFileSync, "_safe_handle_s3_record", lambda rec: seen.append(rec) or True)
        return seen

    def test_a_direct_s3_record_takes_the_stamp_of_its_message(self, handled):
        message = {"ASSET_BUCKET_NAME": BUCKET, "ASSET_BUCKET_PREFIX": "b/", "ASSET_BUCKET_ID": "reg-b",
                   "Records": [_s3_record()]}
        physnaFileSync._walk_records({"Records": [_sqs(message)]})
        assert [rec.get("ASSET_BUCKET_ID") for rec in handled] == ["reg-b"]

    def test_a_nested_s3_record_takes_the_innermost_stamp(self, handled):
        nested = {"ASSET_BUCKET_ID": "reg-b", "Records": [_s3_record()]}
        outer = {"ASSET_BUCKET_ID": "reg-a", "Records": [_sqs(nested)]}
        physnaFileSync._walk_records({"Records": [_sqs(outer)]})
        assert [rec.get("ASSET_BUCKET_ID") for rec in handled] == ["reg-b"]

    def test_a_nested_s3_record_takes_the_outer_stamp_when_only_the_outer_message_has_one(self, handled):
        nested = {"Records": [_s3_record()]}
        outer = {"ASSET_BUCKET_ID": "reg-a", "Records": [_sqs(nested)]}
        physnaFileSync._walk_records({"Records": [_sqs(outer)]})
        assert [rec.get("ASSET_BUCKET_ID") for rec in handled] == ["reg-a"]

    def test_a_message_without_a_stamp_leaves_the_record_unstamped(self, handled):
        physnaFileSync._walk_records({"Records": [_sqs({"Records": [_s3_record()]})]})
        assert [rec.get("ASSET_BUCKET_ID") for rec in handled] == [None]
