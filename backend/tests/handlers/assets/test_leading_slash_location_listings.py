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
second control. ``TestEachLocationShape`` runs the same listings for a nested folder (``/a/b/``), a folder
stored with two leading ``/`` (``//x/``) and a single-file asset (``/scans/model.glb``), each beside its
control without the leading ``/``.
"""

import boto3
import pytest
from moto import mock_aws

from backend.backend.common.assetLocations import object_key_for_request, relative_path_in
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

# More location shapes, each with its control without the leading '/': a nested folder, a folder stored with
# two leading '/', and a single-file asset. Their keys differ from the '/scans/' files above, so each is seeded
# with the keys the file routes write for it (object_key_for_request) and checked against them.
FOLDER_PATHS = ["/f.txt", "/sub/g.txt", "//e.txt"]
SINGLE_FILE_PATHS = ["/model.glb", "/sub/g.txt", "/model.glb.previewFile.png"]
SHAPES = pytest.mark.parametrize("stored", [
    "/scans/", "scans/", "/a/b/", "a/b/", "//x/", "x/", "/scans/model.glb", "scans/model.glb",
], ids=["leading-slash", "control-no-slash", "nested", "control-nested", "double-slash", "control-double-slash",
        "single-file", "control-single-file"])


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


def _wire_file_routes(monkeypatch, client):
    """The file list route's module, wired to a moto bucket and one asset record per stored location."""
    rows = {}

    def _asset(stored):
        rows["row"] = {"databaseId": DB, "assetId": "scans", "bucketId": "b1", "assetLocation": {"Key": stored}}
        monkeypatch.setattr(af, "asset_table", AttributionAssetTable([rows["row"]]))
        return rows["row"]

    monkeypatch.setattr(af, "buckets_table", AttributionBucketsTable([registration("b1", BUCKET, "")]))
    monkeypatch.setattr(af, "s3_client", client)
    monkeypatch.setattr(af, "get_asset_with_permissions", lambda *args, **kwargs: rows["row"])
    monkeypatch.setattr(af, "get_default_bucket_details",
                        lambda bucket_id: {"bucketId": bucket_id, "bucketName": BUCKET, "baseAssetsPrefix": ""})
    monkeypatch.setattr(af, "MAX_PARALLEL_S3_WORKERS", 1)
    return _asset


@pytest.fixture
def file_routes(s3, monkeypatch):
    return _wire_file_routes(monkeypatch, s3)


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

    @pytest.mark.parametrize("stored", ["/scans/model.glb", "scans/model.glb"],
                             ids=["leading-slash", "control-no-slash"])
    def test_a_single_file_archive_recorded_by_the_bare_key_is_restored(self, s3, monkeypatch, stored):
        """A single-file archive may record its files relative to the bare file key: '/' for the object,
        '/.previewFile.png' for its preview."""
        obj, preview = "scans/model.glb", "scans/model.glb.previewFile.png"
        for key in (obj, preview):
            s3.put_object(Bucket=BUCKET, Key=key, Body=b"content")
        markers = {"/": {s3.delete_object(Bucket=BUCKET, Key=obj)["VersionId"]},
                   "/.previewFile.png": {s3.delete_object(Bucket=BUCKET, Key=preview)["VersionId"]}}
        service = _load_asset_service()
        monkeypatch.setattr(service, "s3", s3)
        monkeypatch.setattr(service, "get_asset_archive_marker_versions", lambda *args: markers)
        monkeypatch.setattr(service, "asset_file_version_history_table", None)
        monkeypatch.setattr(service, "MAX_PARALLEL_S3_WORKERS", 1)
        assert service.unarchive_multi_assetFiles({"Key": stored}, BUCKET, DB, "scans", "alice") == 2
        for key in (obj, preview):
            assert s3.head_object(Bucket=BUCKET, Key=key)["VersionId"]


@pytest.fixture
def empty_s3():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        yield client


def _seed_shape(s3, stored):
    """The keys the file routes write for the shape's paths, by path; plus, for a stored leading '/', the
    same location spelled as stored (a marker and one file, as v2.6.7 wrote them), and other assets' keys."""
    paths = FOLDER_PATHS if stored.endswith("/") else SINGLE_FILE_PATHS
    keys = {}
    for path in paths:
        keys[path] = object_key_for_request(stored, path)
        s3.put_object(Bucket=BUCKET, Key=keys[path], Body=b"content")
    if stored.startswith("/"):
        s3.put_object(Bucket=BUCKET, Key=stored, Body=b"")
        s3.put_object(Bucket=BUCKET, Key=stored.rstrip("/") + "/lit.txt", Body=b"old")
    for key in ("Z9/a.txt", "Z9/b.txt", "/Z8/c.txt"):
        s3.put_object(Bucket=BUCKET, Key=key, Body=b"other")
    return keys


@pytest.mark.unit
class TestEachLocationShape:
    """Each listing holds exactly the keys the file routes write for the location, and each listed path
    resolves back to its key through the file routes' rule."""

    @SHAPES
    def test_the_file_list_holds_the_keys_the_routes_act_on(self, empty_s3, monkeypatch, stored):
        keys = _seed_shape(empty_s3, stored)
        _wire_file_routes(monkeypatch, empty_s3)(stored)
        listed = {item.relativePath: item.key for item in _list({"basic": "true"}).items if not item.isFolder}
        assert listed == {path: key for path, key in keys.items() if ".previewFile." not in path}
        for path, key in listed.items():
            assert object_key_for_request(stored, path) == key

    @SHAPES
    def test_a_version_of_the_latest_files_holds_the_keys_the_routes_act_on(self, empty_s3, monkeypatch, stored):
        keys = _seed_shape(empty_s3, stored)
        monkeypatch.setattr(av, "s3_client", empty_s3)
        files = av.list_s3_files_with_versions(BUCKET, stored)
        assert {f["key"] for f in files} == set(keys.values())
        for f in files:
            assert av.object_key_for_path(stored, f["relativeKey"]) == f["key"]

    @SHAPES
    def test_the_export_listing_holds_the_keys_the_routes_act_on(self, empty_s3, monkeypatch, stored):
        keys = _seed_shape(empty_s3, stored)
        export = _load_export()
        monkeypatch.setattr(export, "s3_client", empty_s3)
        files = export.list_s3_files(BUCKET, stored, exclude_folders=True)
        assert {f["key"] for f in files} == set(keys.values())
        for f in files:
            assert object_key_for_request(stored, f["relativePath"]) == f["key"]

    @SHAPES
    def test_the_unarchive_restores_every_archived_key(self, empty_s3, monkeypatch, stored):
        keys = _seed_shape(empty_s3, stored)
        service = _load_asset_service()
        markers = {}
        for key in keys.values():
            version_id = empty_s3.delete_object(Bucket=BUCKET, Key=key)["VersionId"]
            path = service.normalize_history_file_path(relative_path_in(stored, key))
            markers.setdefault(path, set()).add(version_id)
        monkeypatch.setattr(service, "s3", empty_s3)
        monkeypatch.setattr(service, "get_asset_archive_marker_versions", lambda *args: markers)
        monkeypatch.setattr(service, "asset_file_version_history_table", None)
        monkeypatch.setattr(service, "MAX_PARALLEL_S3_WORKERS", 1)
        assert service.unarchive_multi_assetFiles({"Key": stored}, BUCKET, DB, "scans", "alice") == len(keys)
