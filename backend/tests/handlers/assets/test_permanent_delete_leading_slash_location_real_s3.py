# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A permanent delete of an asset whose stored location key starts with a slash, on a real S3 listing.

Some folder assets have a stored location key that starts with ``/``, for example ``/scans/``. Their
files are stored under ``scans/...``, the keys uploads write and the file routes use (#2240).

A permanent delete lists the asset's objects with the stored location as the S3 ``Prefix``. S3 lists a
prefix exactly as it is given: ``/scans/`` matches only keys that themselves start with ``/``, so no key is
listed and no object or object version is deleted, while the asset's records are removed. The files stay in
the bucket with no asset that can reach them (#2254). The asset's preview location is handled the same way.

The delete runs the real ``delete_s3_prefix_all_versions`` against a versioned moto bucket, so the listing
is S3's own. The harness is the permanent delete's S3 failure harness (``test_permanent_delete_s3_failures``).
"""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from backend.backend.handlers.assets import assetFiles as af  # noqa: E402,F401
from tests.common.fileAttributionFakes import (  # noqa: E402
    AttributionAssetTable, AttributionBucketsTable, asset_row, registration,
)
from tests.handlers.assets.test_assetService_history import _asset, _load  # noqa: E402
from tests.handlers.assets.test_permanent_delete_s3_failures import BUCKET  # noqa: E402

al = sys.modules["common.assetLocations"]
fa = sys.modules["common.fileAttribution"]

STORED_LOCATION = "/scans/"
LISTED_LOCATION = "scans/"
STORED_PREVIEW = "/previews/scans/"
LISTED_PREVIEW = "previews/scans/"
# The keys the asset's uploads and previews write: each stored key without its leading '/'
FILE_KEYS = [LISTED_LOCATION, f"{LISTED_LOCATION}x.txt", f"{LISTED_LOCATION}sub/y.txt"]
PREVIEW_KEYS = [LISTED_PREVIEW, f"{LISTED_PREVIEW}x.txt.png"]
# Another asset's files, which share no stored key with this asset and must stay
NEIGHBOUR_KEYS = ["other/z.txt"]


def _keys_under(client, prefix):
    """Every key (versions and delete markers) S3 lists under ``prefix``."""
    keys = set()
    for page in client.get_paginator("list_object_versions").paginate(Bucket=BUCKET, Prefix=prefix):
        keys.update(entry["Key"] for entry in page.get("Versions", []) + page.get("DeleteMarkers", []))
    return keys


@pytest.fixture
def s3(monkeypatch):
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        for key in FILE_KEYS + PREVIEW_KEYS + NEIGHBOUR_KEYS:
            client.put_object(Bucket=BUCKET, Key=key, Body=b"content", Metadata={"vams-changesource": "upload"})
            # A second version, so the delete has to remove versions and not only the head
            client.put_object(Bucket=BUCKET, Key=key, Body=b"content-2", Metadata={"vams-changesource": "upload"})
        # assetFiles deletes through its own module-level client, made outside this mock_aws(): point it at
        # the moto bucket, or every version delete misses the bucket and the delete reports it incomplete
        monkeypatch.setattr(af, "s3_client", client)
        al.clear_nested_locations_cache()
        fa.clear_registration_cache()
        monkeypatch.setattr(al, "index_ready", lambda name: True)
        monkeypatch.setattr(af, "MAX_PARALLEL_S3_WORKERS", 1)
        monkeypatch.setattr(af, "delete_assetAuxiliary_files", MagicMock(name="delete_assetAuxiliary_files"))
        yield SimpleNamespace(client=client)


@pytest.fixture
def svc(s3, monkeypatch):
    """assetService's permanent delete of an asset stored at ``/scans/``, on the real S3 deletes."""
    m = _load()
    asset = _asset(db="db1", aid="a1", assetLocation={"Key": STORED_LOCATION},
                   previewLocation={"Key": STORED_PREVIEW})
    state = SimpleNamespace(m=m, asset=asset, client=s3.client)
    real_lookup = fa.nested_locations_of_asset

    def nested_lookup(_table, _buckets, row, bucket_name, *args, **kwargs):
        rows = [asset_row("db1", "a1", "b1", state.asset["assetLocation"]["Key"], BUCKET)]
        return real_lookup(AttributionAssetTable(rows), AttributionBucketsTable([registration("b1", BUCKET, "/")]),
                           row, bucket_name, *args, **kwargs)
    stubs = {
        "s3": s3.client,
        "get_asset_details": MagicMock(side_effect=lambda *args, **kwargs: dict(state.asset)),
        "authorize_single_asset": MagicMock(return_value=True),
        "get_asset_bucket_details": MagicMock(return_value={"bucketName": BUCKET}),
        "delete_s3_prefix_all_versions": af.delete_s3_prefix_all_versions,
        "delete_files_metadata": MagicMock(name="delete_files_metadata"),
        "delete_file_version_records": MagicMock(),
        "delete_auxiliary_files_of_keys": MagicMock(),
        "delete_assetAuxiliary_files": MagicMock(),
        "delete_asset_metadata_for_permanent_deletion": MagicMock(),
        "write_asset_history_record": MagicMock(),
        "update_asset_count": MagicMock(),
        "asset_table": MagicMock(),
        "sns_client": MagicMock(),
        "subscription_table": MagicMock(),
        "asset_links_table": None,
        "asset_upload_table": None,
        "comment_table": None,
        "versions_table": None,
        "asset_versions_files_table": None,
        "asset_file_metadata_versions_table": None,
        "nested_locations_of_asset": nested_lookup,
        "S3PrefixDeleteIncomplete": af.S3PrefixDeleteIncomplete,
    }
    for name, value in stubs.items():
        monkeypatch.setattr(m, name, value, raising=False)
    yield state


def _delete_asset(svc):
    request = MagicMock()
    request.confirmPermanentDelete = True
    return svc.m.delete_asset_permanent(svc.asset["databaseId"], "a1", request, {"tokens": ["u1"]})


@pytest.mark.unit
class TestAPermanentDeleteOfAnAssetStoredWithALeadingSlash:
    def test_s3_lists_nothing_under_the_stored_key_with_its_slash(self, s3):
        """The failure the issue names, at S3 itself: the stored key with its slash is no key's prefix."""
        assert _keys_under(s3.client, STORED_LOCATION) == set()
        assert _keys_under(s3.client, LISTED_LOCATION) == set(FILE_KEYS)
        assert _keys_under(s3.client, STORED_PREVIEW) == set()
        assert _keys_under(s3.client, LISTED_PREVIEW) == set(PREVIEW_KEYS)

    def test_the_files_the_uploads_wrote_are_deleted_with_their_versions(self, svc):
        before = {key: len(_versions(svc.client, key)) for key in FILE_KEYS}
        assert all(count == 2 for count in before.values())

        response = _delete_asset(svc)

        assert response is not None
        for key in FILE_KEYS + PREVIEW_KEYS:
            assert _keys_under(svc.client, key) == set(), f"{key} is still in the bucket"
        assert svc.m.delete_asset_metadata_for_permanent_deletion.called

    def test_the_previews_are_deleted_too(self, svc):
        _delete_asset(svc)

        assert _keys_under(svc.client, LISTED_PREVIEW) == set()

    def test_another_assets_files_stay(self, svc):
        _delete_asset(svc)

        for key in NEIGHBOUR_KEYS:
            assert len(_versions(svc.client, key)) == 2, f"{key} lost a version"

    def test_control_an_asset_stored_without_a_leading_slash_is_unchanged(self, s3, svc):
        svc.asset["assetLocation"]["Key"] = LISTED_LOCATION
        svc.asset["previewLocation"]["Key"] = LISTED_PREVIEW

        _delete_asset(svc)

        for key in FILE_KEYS + PREVIEW_KEYS:
            assert _keys_under(svc.client, key) == set(), f"{key} is still in the bucket"


def _versions(client, key):
    """The versions S3 holds at ``key``."""
    out = []
    for page in client.get_paginator("list_object_versions").paginate(Bucket=BUCKET, Prefix=key):
        out.extend(entry for entry in page.get("Versions", []) if entry["Key"] == key)
    return out
