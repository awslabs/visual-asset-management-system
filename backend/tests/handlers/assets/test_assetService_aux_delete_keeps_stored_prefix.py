# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The auxiliary delete of an asset covers the prefix of its stored location key, trailing slashes included.

Runs ``assetService.delete_assetAuxiliary_files`` against a versioned moto bucket.
"""

import pytest
from moto import mock_aws

from backend.backend.handlers.assets import assetFiles
from tests.handlers.assets.test_assetService_dotted_asset_id_archive import BUCKET, _versioned_bucket
from tests.handlers.assets.test_assetService_history import _load

SEEDED = [
    "db1/a//m.glb/preview/t.png",   # under the stored key a//
    "db1/a//b//n.glb/preview/t.png",  # under the stored key a//b//
    "db1/a/m.glb/preview/t.png",    # under the base a/
    "db1/a/other/o.glb/preview/t.png",
    "db1/neighbour/keep.png",
]


def _remaining(client):
    listing = client.list_object_versions(Bucket=BUCKET, Prefix="db1/")
    return sorted(v["Key"] for v in listing.get("Versions", []))


@pytest.mark.unit
@pytest.mark.parametrize("key,deleted", [
    ("a//", ["db1/a//m.glb/preview/t.png", "db1/a//b//n.glb/preview/t.png"]),
    ("a//b//", ["db1/a//b//n.glb/preview/t.png"]),
    ("/a//", ["db1/a//m.glb/preview/t.png", "db1/a//b//n.glb/preview/t.png"]),
    ("a/", ["db1/a//m.glb/preview/t.png", "db1/a//b//n.glb/preview/t.png", "db1/a/m.glb/preview/t.png",
            "db1/a/other/o.glb/preview/t.png"]),
])
def test_delete_covers_the_stored_key_prefix(key, deleted, monkeypatch):
    m = _load()
    with mock_aws():
        client = _versioned_bucket()
        for k in SEEDED:
            client.put_object(Bucket=BUCKET, Key=k, Body=b"x")
        monkeypatch.setattr(m, "s3", client)
        monkeypatch.setattr(m, "s3_assetAuxiliary_bucket", BUCKET)
        monkeypatch.setattr(m, "aux_bucket_asset_file_base", assetFiles.aux_bucket_asset_file_base)

        m.delete_assetAuxiliary_files("db1", {"Key": key})

        assert _remaining(client) == sorted(set(SEEDED) - set(deleted))


@pytest.mark.unit
def test_a_key_of_only_slashes_deletes_nothing(monkeypatch):
    m = _load()
    with mock_aws():
        client = _versioned_bucket()
        for k in SEEDED:
            client.put_object(Bucket=BUCKET, Key=k, Body=b"x")
        monkeypatch.setattr(m, "s3", client)
        monkeypatch.setattr(m, "s3_assetAuxiliary_bucket", BUCKET)
        monkeypatch.setattr(m, "aux_bucket_asset_file_base", assetFiles.aux_bucket_asset_file_base)

        m.delete_assetAuxiliary_files("db1", {"Key": "//"})

        assert _remaining(client) == sorted(SEEDED)
