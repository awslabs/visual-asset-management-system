# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The listings of an asset whose stored location starts with ``/`` read the keys the file routes use (#2240).

For a stored location ``/scans/``, uploads and the file routes use the location without its leading ``/``:
``/x.txt`` is the key ``scans/x.txt``. The file list, the asset version create and read, the asset export and
the asset unarchive listed the stored location as written, the S3 prefix ``/scans/``. That prefix matches
only keys that themselves start with ``/``, so these listings missed the asset's files (or kept none of what
they listed) and listed keys spelled ``/scans/...`` that no file route can act on.

Each case runs the real reader against a versioned moto bucket that holds the asset's files (``scans/...``)
and one key spelled with the leading ``/`` (``/scans/lit.txt``, as releases up to v2.6.7 or another tool
wrote it). An asset stored at ``/scans/`` must list exactly what an asset stored at ``scans/`` lists; the
``scans/`` cases are the control and behave the same before and after the fix. An asset at ``A1/`` is a
second control.
"""

import boto3
import pytest
from moto import mock_aws

from backend.backend.handlers.assets import assetFiles as af  # noqa: E402
from backend.tests.handlers.assets.test_assetVersions_change_provenance import _assetVersions as av
from backend.tests.handlers.assets.test_assetExportService_authz_fail_closed import (  # noqa: E402
    _load_asset_export_service as _load_export,
)
from backend.tests.handlers.assets.test_assetExportService_file_paging import (  # noqa: E402
    _CountingQueryClient,
    _asset_item,
    _run_export,
)
from backend.tests.handlers.assets.test_assetService_selective_unarchive import _load as _load_asset_service
from tests.common.fileAttributionFakes import AttributionAssetTable, AttributionBucketsTable, registration

# The bucket name the export test patches return for every asset
BUCKET = "bucket-name"
DB = "db1"
CLAIMS = {"tokens": ["alice"], "roles": []}

# The asset's files, as uploads and the file routes write them, and the path each is listed at
FILES = {"/x.txt": "scans/x.txt", "/sub/y.txt": "scans/sub/y.txt"}
PREVIEW = "scans/x.txt.previewFile.png"
# A key spelled with the stored leading '/': written by v2.6.7 or earlier, or by another tool
LITERAL = "/scans/lit.txt"
OTHER_ASSET = ("A1/x.txt", "A1/sub/y.txt")

# The stored location of the asset: with the leading '/', and the control without it
STORED = pytest.mark.parametrize("stored", ["/scans/", "scans/"], ids=["leading-slash", "control-no-slash"])


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        for key in list(FILES.values()) + [PREVIEW, LITERAL, "scans/", *OTHER_ASSET]:
            client.put_object(Bucket=BUCKET, Key=key, Body=b"content", Metadata={"vams-changesource": "upload"})
        yield client


def _list(query=None):
    """The file list route's call, with the page parameters handle_list_files fills in."""
    return af.list_asset_files(DB, "scans", {"pageSize": 100, "maxItems": 1000, **(query or {})}, CLAIMS)


def _current_version(s3, key):
    return s3.head_object(Bucket=BUCKET, Key=key)["VersionId"]


@pytest.fixture
def file_routes(s3, monkeypatch):
    """The file list route's module, wired to the moto bucket and one asset record per stored location."""
    rows = {}

    def _asset(stored):
        rows["row"] = {"databaseId": DB, "assetId": "scans", "bucketId": "b1", "assetLocation": {"Key": stored}}
        monkeypatch.setattr(af, "asset_table", AttributionAssetTable([rows["row"]]))
        return rows["row"]

    monkeypatch.setattr(af, "buckets_table", AttributionBucketsTable([registration("b1", BUCKET, "")]))
    monkeypatch.setattr(af, "s3_client", s3)
    monkeypatch.setattr(af, "get_asset_with_permissions", lambda *args, **kwargs: rows["row"])
    monkeypatch.setattr(af, "get_default_bucket_details",
                        lambda bucket_id: {"bucketId": bucket_id, "bucketName": BUCKET, "baseAssetsPrefix": ""})
    monkeypatch.setattr(af, "MAX_PARALLEL_S3_WORKERS", 1)
    return _asset


@pytest.mark.unit
class TestTheFileList:
    @STORED
    def test_the_file_list_shows_the_files_the_routes_act_on(self, file_routes, stored):
        file_routes(stored)
        listed = _list()
        files = {item.relativePath: (item.key, item.previewFile) for item in listed.items if not item.isFolder}
        assert files == {"/x.txt": ("scans/x.txt", "/x.txt.previewFile.png"), "/sub/y.txt": ("scans/sub/y.txt", "")}

    @STORED
    def test_a_folder_filter_lists_the_files_in_that_folder(self, file_routes, stored):
        file_routes(stored)
        listed = _list({"prefix": "/sub/", "basic": "true"})
        assert [(item.relativePath, item.key) for item in listed.items] == [("/y.txt", "scans/sub/y.txt")]

    @STORED
    def test_an_archived_file_is_listed_as_archived(self, s3, file_routes, stored):
        file_routes(stored)
        s3.delete_object(Bucket=BUCKET, Key="scans/sub/y.txt")
        listed = _list({"includeArchived": "true"})
        assert {item.relativePath: item.isArchived for item in listed.items if not item.isFolder} == {
            "/x.txt": False, "/sub/y.txt": True}

    @STORED
    def test_a_key_spelled_with_the_leading_slash_is_not_listed(self, file_routes, stored):
        file_routes(stored)
        listed = _list({"includeArchived": "true"})
        assert LITERAL not in {item.key for item in listed.items}

    def test_control_a_location_without_a_leading_slash_is_unchanged(self, file_routes):
        file_routes("A1/")
        listed = _list({"basic": "true"})
        assert sorted((item.relativePath, item.key) for item in listed.items) == [
            ("/sub/y.txt", "A1/sub/y.txt"), ("/x.txt", "A1/x.txt")]


@pytest.mark.unit
class TestTheAssetVersion:
    @STORED
    def test_a_version_of_the_latest_files_holds_the_asset_files(self, s3, monkeypatch, stored):
        monkeypatch.setattr(av, "s3_client", s3)
        files = av.list_s3_files_with_versions(BUCKET, stored)
        assert sorted((f["relativeKey"], f["key"]) for f in files) == [
            ("sub/y.txt", "scans/sub/y.txt"), ("x.txt", "scans/x.txt"), ("x.txt.previewFile.png", PREVIEW)]

    @STORED
    def test_an_archived_file_is_in_the_archived_listing(self, s3, monkeypatch, stored):
        monkeypatch.setattr(av, "s3_client", s3)
        s3.delete_object(Bucket=BUCKET, Key="scans/sub/y.txt")
        files = av.list_s3_files_with_versions(BUCKET, stored, include_archived=True)
        assert [f["relativeKey"] for f in files if f["isArchived"]] == ["sub/y.txt"]
        assert LITERAL not in {f["key"] for f in files}

    @STORED
    def test_the_version_read_finds_each_file_of_the_version(self, s3, monkeypatch, stored):
        monkeypatch.setattr(av, "s3_client", s3)
        snapshot = {"files": [{"relativeKey": path.lstrip("/"), "versionId": _current_version(s3, key)}
                              for path, key in FILES.items()]}
        s3.delete_object(Bucket=BUCKET, Key="scans/sub/y.txt")
        monkeypatch.setattr(av, "get_asset_with_permissions", lambda *args, **kwargs: {"assetId": "scans"})
        monkeypatch.setattr(av, "get_asset_version_metadata", lambda *args: {"assetVersionId": "1"})
        monkeypatch.setattr(av, "get_asset_file_versions", lambda *args: snapshot)
        monkeypatch.setattr(av, "get_asset_s3_location", lambda asset: (BUCKET, stored))
        monkeypatch.setattr(av, "nested_locations_for", lambda *args, **kwargs: None)
        monkeypatch.setattr(av, "get_asset_metadata_version", lambda *args: [])
        response = av.get_asset_version_details(DB, "scans", av.GetAssetVersionRequestModel(assetVersionId="1"),
                                                CLAIMS)
        assert sorted((f.relativeKey, f.isPermanentlyDeleted, f.isLatestVersionArchived) for f in response.files) == [
            ("sub/y.txt", False, True), ("x.txt", False, False)]

    def test_control_a_location_without_a_leading_slash_is_unchanged(self, s3, monkeypatch):
        monkeypatch.setattr(av, "s3_client", s3)
        assert sorted(f["relativeKey"] for f in av.list_s3_files_with_versions(BUCKET, "A1/")) == [
            "sub/y.txt", "x.txt"]


@pytest.mark.unit
class TestTheExport:
    @STORED
    def test_the_export_listing_holds_the_asset_files(self, s3, monkeypatch, stored):
        export = _load_export()
        monkeypatch.setattr(export, "s3_client", s3)
        files = export.list_s3_files(BUCKET, stored, exclude_folders=True)
        assert sorted((f["relativePath"], f["key"]) for f in files) == [
            ("/sub/y.txt", "scans/sub/y.txt"), ("/x.txt", "scans/x.txt"), ("/x.txt.previewFile.png", PREVIEW)]

    @STORED
    def test_the_export_returns_each_file_with_its_preview(self, s3, stored):
        response = _run_export(_load_export(), s3, _CountingQueryClient(), [_asset_item("scans", prefix=stored)])
        files = {file["relativePath"]: (file["key"], file["previewFile"])
                 for asset in response["assets"] for file in asset["files"]}
        assert files == {"/x.txt": ("scans/x.txt", "/x.txt.previewFile.png"), "/sub/y.txt": ("scans/sub/y.txt", "")}

    def test_control_a_location_without_a_leading_slash_is_unchanged(self, s3, monkeypatch):
        export = _load_export()
        monkeypatch.setattr(export, "s3_client", s3)
        assert sorted(f["relativePath"] for f in export.list_s3_files(BUCKET, "A1/")) == ["/sub/y.txt", "/x.txt"]


@pytest.mark.unit
class TestTheAssetUnarchive:
    @STORED
    def test_the_unarchive_restores_the_files_the_archive_archived(self, s3, monkeypatch, stored):
        service = _load_asset_service()
        markers = {}
        for path, key in FILES.items():
            markers[path] = {s3.delete_object(Bucket=BUCKET, Key=key)["VersionId"]}
        monkeypatch.setattr(service, "s3", s3)
        monkeypatch.setattr(service, "get_asset_archive_marker_versions", lambda *args: markers)
        monkeypatch.setattr(service, "asset_file_version_history_table", None)
        monkeypatch.setattr(service, "MAX_PARALLEL_S3_WORKERS", 1)
        restored = service.unarchive_multi_assetFiles({"Key": stored}, BUCKET, DB, "scans", "alice")
        assert restored == 2
        for key in FILES.values():
            assert s3.head_object(Bucket=BUCKET, Key=key)["VersionId"]
        assert s3.head_object(Bucket=BUCKET, Key=LITERAL)["VersionId"]

    def test_a_file_archived_on_its_own_stays_archived(self, s3, monkeypatch):
        service = _load_asset_service()
        own = s3.delete_object(Bucket=BUCKET, Key="scans/sub/y.txt")["VersionId"]
        archived = s3.delete_object(Bucket=BUCKET, Key="scans/x.txt")["VersionId"]
        monkeypatch.setattr(service, "s3", s3)
        monkeypatch.setattr(service, "get_asset_archive_marker_versions", lambda *args: {"/x.txt": {archived}})
        monkeypatch.setattr(service, "asset_file_version_history_table", None)
        monkeypatch.setattr(service, "MAX_PARALLEL_S3_WORKERS", 1)
        assert service.unarchive_multi_assetFiles({"Key": "/scans/"}, BUCKET, DB, "scans", "alice") == 1
        versions = s3.list_object_versions(Bucket=BUCKET, Prefix="scans/sub/y.txt")
        assert [m["VersionId"] for m in versions.get("DeleteMarkers", []) if m["IsLatest"]] == [own]
