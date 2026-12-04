# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A permanent delete of an asset stored at a location that starts with ``/`` deletes the asset's objects.

For a stored location ``/scans/``, uploads and the file routes use the location without its leading ``/``:
``/x.txt`` is the key ``scans/x.txt``. The permanent delete listed the stored location as written, the S3
prefix ``/scans/``, which matches only keys that themselves start with ``/``. It deleted no object, version
or delete marker and still removed the asset's records, leaving the files in the bucket with no asset.

Each case runs the real ``delete_asset_permanent`` through the real ``delete_s3_prefix_all_versions`` against
a versioned moto bucket that serves every version listing a few entries per page, as S3 serves a listing past
1,000 entries. The bucket holds the asset's files with several versions and a delete marker, a key spelled
with the stored leading ``/`` (``/scans/lit.txt``, as releases up to v2.6.7 or another tool wrote it), and the
files of a plain asset stored at ``A1/``. An asset stored at ``/scans/`` must be deleted exactly as the same
asset stored at ``scans/``, the control that behaves the same before and after the fix.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from backend.backend.handlers.assets import assetFiles as af  # noqa: E402
from tests.common.fileAttributionFakes import (  # noqa: E402
    AttributionAssetTable, AttributionBucketsTable, asset_row, registration,
)
from tests.handlers.assets.test_assetService_history import _asset, _load  # noqa: E402
from tests.handlers.assets.test_permanent_delete_s3_failures import ASSET_MESSAGE, _FaultyS3, al, fa  # noqa: E402

BUCKET = "vams-test-assets"
CLAIMS = {"tokens": ["u1"], "roles": []}

# The asset's files at the keys uploads and the file routes write, by the path each is listed at
ASSET_FILES = {"/x.txt": "scans/x.txt", "/x.txt.previewFile.png": "scans/x.txt.previewFile.png",
               "/sub/y.txt": "scans/sub/y.txt"}
MARKER = "scans/"
ARCHIVED = "scans/sub/y.txt"
ASSET_KEYS = sorted([MARKER, *ASSET_FILES.values()])
# Spelled with the stored leading '/': not a key of the asset, as the file list does not show it
LITERAL = "/scans/lit.txt"
PLAIN = ("A1/x.txt", "A1/sub/y.txt")
PREVIEW = "previews/a1/thumb.png"
OTHER_PREVIEW = "previews/a2/thumb.png"
VERSIONS = 3
PAGE_SIZE = 4

STORED = pytest.mark.parametrize("stored", ["/scans/", "scans/"], ids=["leading-slash", "control-no-slash"])


class _SmallPagesS3(_FaultyS3):
    """Serves each paged version listing PAGE_SIZE entries at a time and records the prefix of every page."""

    def __init__(self, client):
        super().__init__(client)
        self.pages = []

    def get_paginator(self, name):
        paginator = super().get_paginator(name)
        if name != "list_object_versions":
            return paginator
        pages = self.pages

        class _SmallPages:
            def paginate(self, **kwargs):
                for page in paginator.paginate(PaginationConfig={"PageSize": PAGE_SIZE}, **kwargs):
                    pages.append(kwargs.get("Prefix"))
                    yield page

        return _SmallPages()


def _entries_under(client, prefix):
    """(key, VersionId) of every version and delete marker under the prefix, over every page."""
    entries = []
    for page in client.get_paginator("list_object_versions").paginate(Bucket=BUCKET, Prefix=prefix):
        entries.extend((e["Key"], e["VersionId"]) for e in page.get("Versions", []) + page.get("DeleteMarkers", []))
    return sorted(entries)


def _keys_under(client, prefix):
    return sorted({key for key, _ in _entries_under(client, prefix)})


@pytest.fixture
def bucket(monkeypatch):
    """A versioned moto bucket: the asset's files with VERSIONS versions each and one archived file, the
    literal key, a plain asset's files, the asset's preview and another asset's preview."""
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        client.put_object(Bucket=BUCKET, Key=MARKER, Body=b"")
        for version in range(VERSIONS):
            for key in (*ASSET_FILES.values(), PREVIEW):
                client.put_object(Bucket=BUCKET, Key=key, Body=f"v{version}".encode())
        client.delete_object(Bucket=BUCKET, Key=ARCHIVED)
        for key in (LITERAL, *PLAIN, OTHER_PREVIEW):
            client.put_object(Bucket=BUCKET, Key=key, Body=b"other")

        small = _SmallPagesS3(client)
        monkeypatch.setattr(af, "s3_client", small)
        al.clear_nested_locations_cache()
        fa.clear_registration_cache()
        monkeypatch.setattr(al, "index_ready", lambda name: True)
        # moto serves one request at a time reliably; the worker pool is not under test
        monkeypatch.setattr(af, "MAX_PARALLEL_S3_WORKERS", 1)
        yield SimpleNamespace(client=client, s3=small)


@pytest.fixture
def svc(bucket, monkeypatch):
    """assetService's permanent delete of asset a1, wired to the real S3 prefix delete and the moto bucket.
    ``state.rows`` adds other assets' rows to the nested-location lookup."""
    m = _load()
    state = SimpleNamespace(m=m, client=bucket.client, s3=bucket.s3, rows=[],
                            asset=_asset(db="db1", aid="a1", assetLocation={"Key": "scans/"}))
    real_lookup = fa.nested_locations_of_asset

    def nested_lookup(_table, _buckets, row, bucket_name, *args, **kwargs):
        rows = [asset_row("db1", "a1", "b1", state.asset["assetLocation"]["Key"], BUCKET)] + state.rows
        return real_lookup(AttributionAssetTable(rows), AttributionBucketsTable([registration("b1", BUCKET, "/")]),
                           row, bucket_name, *args, **kwargs)

    stubs = {
        "get_asset_details": MagicMock(side_effect=lambda *args, **kwargs: dict(state.asset)),
        "authorize_single_asset": MagicMock(return_value=True),
        "get_asset_bucket_details": MagicMock(return_value={"bucketName": BUCKET}),
        "delete_s3_prefix_all_versions": af.delete_s3_prefix_all_versions,
        "S3PrefixDeleteIncomplete": af.S3PrefixDeleteIncomplete,
        "delete_file_metadata": MagicMock(name="delete_file_metadata"),
        "delete_files_metadata": MagicMock(name="delete_files_metadata"),
        "delete_file_version_records": MagicMock(),
        "delete_auxiliary_files_of_keys": MagicMock(),
        "delete_assetAuxiliary_files": MagicMock(),
        "delete_asset_metadata_for_permanent_deletion": MagicMock(),
        "write_asset_history_record": MagicMock(),
        "send_subscription_email": MagicMock(),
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
    }
    for name, value in stubs.items():
        monkeypatch.setattr(m, name, value, raising=False)
    yield state


def _delete_permanently(svc, stored, preview=None):
    svc.asset["assetLocation"] = {"Key": stored}
    if preview:
        svc.asset["previewLocation"] = {"Key": preview}
    request = MagicMock()
    request.confirmPermanentDelete = True
    return svc.m.delete_asset_permanent("db1", "a1", request, CLAIMS)


def _untouched(client):
    """Every version of each key that is not the asset's: the literal key, the plain asset, the previews."""
    return {key: _entries_under(client, key) for key in (LITERAL, *PLAIN, OTHER_PREVIEW)}


@pytest.mark.unit
class TestTheAssetFiles:
    @STORED
    def test_every_version_and_delete_marker_of_the_asset_files_is_deleted(self, svc, stored):
        assert len(_entries_under(svc.client, MARKER)) == 1 + VERSIONS * len(ASSET_FILES) + 1

        result = _delete_permanently(svc, stored)

        assert result.success is True
        assert _entries_under(svc.client, MARKER) == []
        svc.m.asset_table.delete_item.assert_called()

    @STORED
    def test_the_delete_acts_on_every_page_of_the_listing(self, svc, stored):
        many = [f"scans/many/f{index}.txt" for index in range(10, 30)]
        for key in many:
            for version in range(2):
                svc.client.put_object(Bucket=BUCKET, Key=key, Body=f"v{version}".encode())

        _delete_permanently(svc, stored)

        assert _entries_under(svc.client, MARKER) == []
        assert svc.s3.pages.count(MARKER) > 10

    @STORED
    def test_the_listing_reads_the_keys_the_file_routes_use(self, svc, stored):
        _delete_permanently(svc, stored)

        assert MARKER in svc.s3.pages
        assert "/scans/" not in svc.s3.pages

    @STORED
    def test_keys_that_are_not_the_asset_files_keep_every_version(self, svc, stored):
        before = _untouched(svc.client)

        _delete_permanently(svc, stored)

        assert _untouched(svc.client) == before

    def test_control_a_plain_asset_beside_it_is_deleted_and_leaves_the_slash_asset_files(self, svc):
        before = _entries_under(svc.client, MARKER)

        _delete_permanently(svc, "A1/")

        assert _keys_under(svc.client, "A1/") == []
        assert _entries_under(svc.client, MARKER) == before
        assert _keys_under(svc.client, LITERAL) == [LITERAL]


@pytest.mark.unit
class TestThePreviewLocation:
    @pytest.mark.parametrize("preview", ["/previews/a1/", "previews/a1/", "/" + PREVIEW, PREVIEW],
                             ids=["folder-leading-slash", "control-folder", "file-leading-slash", "control-file"])
    def test_every_version_of_the_asset_preview_is_deleted(self, svc, preview):
        result = _delete_permanently(svc, "/scans/", preview=preview)

        assert result.success is True
        assert _entries_under(svc.client, PREVIEW) == []
        assert _keys_under(svc.client, "previews/") == [OTHER_PREVIEW]


@pytest.mark.unit
class TestARefusedDelete:
    @STORED
    def test_a_refused_delete_keeps_the_asset_and_the_kept_file_keeps_its_records(self, svc, stored):
        svc.s3.deny_keys.add(ARCHIVED)

        with pytest.raises(svc.m.VAMSGeneralErrorResponse) as raised:
            _delete_permanently(svc, stored)

        assert str(raised.value).endswith(ASSET_MESSAGE)
        svc.m.asset_table.delete_item.assert_not_called()
        svc.m.delete_asset_metadata_for_permanent_deletion.assert_not_called()
        assert _keys_under(svc.client, MARKER) == [ARCHIVED]
        assert len(_entries_under(svc.client, ARCHIVED)) == VERSIONS + 1
        removed = sorted(path for call in svc.m.delete_files_metadata.call_args_list for path in call.args[2])
        assert removed == ["/x.txt", "/x.txt.previewFile.png"]

    @STORED
    def test_a_retry_after_the_cause_is_gone_completes_the_delete(self, svc, stored):
        svc.s3.deny_keys.add(ARCHIVED)
        with pytest.raises(svc.m.VAMSGeneralErrorResponse):
            _delete_permanently(svc, stored)

        svc.s3.lift()

        assert _delete_permanently(svc, stored).success is True
        assert _entries_under(svc.client, MARKER) == []


@pytest.mark.unit
class TestOtherAssetsInTheLocation:
    @STORED
    def test_the_files_of_an_asset_nested_in_the_location_are_kept(self, svc, stored):
        nested = "scans/inner/n.txt"
        svc.client.put_object(Bucket=BUCKET, Key=nested, Body=b"nested")
        svc.rows.append(asset_row("db1", "a2", "b1", stored + "inner/", BUCKET))

        _delete_permanently(svc, stored)

        assert _keys_under(svc.client, MARKER) == [nested]

    @STORED
    def test_the_files_of_a_live_asset_stored_at_the_same_location_are_kept(self, svc, stored):
        before = _entries_under(svc.client, MARKER)
        svc.rows.append(asset_row("db1", "a2", "b1", "scans/", BUCKET))

        _delete_permanently(svc, stored)

        assert _entries_under(svc.client, MARKER) == before


@pytest.mark.unit
class TestThePrefixDelete:
    @STORED
    def test_a_whole_location_deletes_the_keys_it_holds(self, bucket, stored):
        deleted = af.delete_s3_prefix_all_versions(BUCKET, stored, location=stored)

        assert sorted(deleted) == ASSET_KEYS
        assert _entries_under(bucket.client, MARKER) == []
        assert _keys_under(bucket.client, LITERAL) == [LITERAL]

    @STORED
    def test_a_folder_of_the_location_deletes_only_that_folder(self, bucket, stored):
        """The file route's folder delete in a folder location names the folder's keys and no folder path."""
        deleted = af.delete_s3_prefix_all_versions(BUCKET, "scans/sub/", location=stored)

        assert deleted == [ARCHIVED]
        assert _keys_under(bucket.client, MARKER) == sorted(set(ASSET_KEYS) - {ARCHIVED})
        assert [key for key, _ in _entries_under(bucket.client, "scans/x.txt")].count("scans/x.txt") == VERSIONS
